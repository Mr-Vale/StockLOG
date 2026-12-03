"""Date-only chemical receipts retain stock, audit and treatment behaviour."""

from datetime import UTC, datetime, timedelta

import pytest
from django.core.exceptions import ValidationError

from herd import clock
from herd.cattle_services import calendar_date
from herd.feed import today
from herd.models import PIC, Audit, Event, Inventory, Restriction

from .test_business_rules import T, setup_mob
from .test_chemical_workflow import chemical
from .test_feed_inventory import save
from .test_feed_workflows import client_for
from .test_foundations import run

PATH = "/inventory/chemical/add/"
pytestmark = pytest.mark.django_db


def receipt_fields(context, day, **overrides):
    return {
        "farm_context": context, "task": "preview", "receipt_date": day,
        "name": "Synthetic stock", "packages": "2", "package_size": "5",
        "stock_unit": "L", "dose_unit": "mL", "package_price": "25",
        "restriction_days": "21", "supplier_name": "Synthetic supplier",
        "source_address": "1 Synthetic Road", **overrides,
    }


@pytest.mark.parametrize(("utc_instant", "selected", "checked", "category", "name"), [
    (datetime(2025, 10, 4, 14, 30, tzinfo=UTC), "2025-10-05", True, "veterinary", "Veterinary product"),
    (datetime(2025, 4, 5, 14, 30, tzinfo=UTC), "2025-04-05", False, "agricultural", "Ordinary chemical"),
])
def test_local_date_and_selected_date_survive_preview_and_save(farm, utc_instant, selected, checked, category, name):
    _, _, actor, _ = farm
    with clock.at(int(utc_instant.timestamp())):
        client, context = client_for(actor)
        page = client.get(PATH)
        form = page.context["form"]
        assert today(actor) != utc_instant.date()
        assert form["receipt_date"].value() == today(actor)
        assert form.fields["receipt_date"].widget.input_type == "date"
        assert not form["veterinary_drug"].value()
        assert set(form.fields) == {
            "receipt_date", "name", "veterinary_drug", "packages", "package_size", "stock_unit",
            "package_price", "dose_unit", "dose_per_head", "batch", "date_kind", "date_value",
            "restriction_days", "supplier_name", "source_address",
        }
        payload = receipt_fields(context, selected, name=name)
        if checked:
            payload["veterinary_drug"] = "on"
        # Hidden or retired inputs from an old client do not get into the receipt.
        payload.update(reason="ignore me", whp_days=77, esi_days=88, category="supplement", signed_by_name="Other actor")
        reviewed = client.post(PATH, payload)
        assert reviewed.context["confirmation"]
        rows = dict(reviewed.context["preview_rows"])
        assert rows["Date"].isoformat() == selected
        assert rows["Product Name"] == name
        assert rows["Veterinary Drug"] == ("Yes" if checked else "No")
        assert rows["Quantity per Container"] == "5 L"
        assert rows["Source Name"] == "Synthetic supplier"
        assert rows["Source Address"] == "1 Synthetic Road"
        assert rows["Combined WHP / ESI (days)"] == "21"
        assert set(rows) == {field.label for field in form.fields.values()}
        assert not Inventory.objects.exists()
        assert not Event.objects.filter(kind="receipt").exists()

    with clock.at(int(utc_instant.timestamp()) + 2 * 3600):
        assert save(client, context, reviewed, path=PATH).url == "/inventory/chemical/"
        assert save(client, context, reviewed, path=PATH).status_code == 302
        item = Inventory.objects.get()
        event = Event.objects.get(kind="receipt")
        log = Audit.objects.get(event=event, action="receipt")
        assert str(calendar_date(actor, event.effective_at)) == event.details["receipt_date"] == selected
        assert item.name == name and item.category == category and item.balance == 10000
        assert item.whp_days is None and item.esi_days is None and item.restriction_days == 21
        assert event.details["supplier_name"] == log.details["input"]["supplier_name"] == "Synthetic supplier"
        assert event.details["source_address"] == log.details["input"]["source_address"] == "1 Synthetic Road"
        assert not {"whp_days", "esi_days", "reason", "signed_by_name"} & event.details.keys()
        assert event.actor_id == log.actor_id == actor.pk
        assert item.postings.count() == 1


def test_receipt_validates_date_and_name_and_binds_confirmation_to_pic(farm):
    prop, _, actor, _ = farm
    with clock.at(T):
        client, context = client_for(actor)
        day = today(actor)
        future = client.post(PATH, receipt_fields(context, day + timedelta(days=1)))
        assert "receipt_date" in future.context["form"].errors
        missing_name = client.post(PATH, receipt_fields(context, day, name=""))
        assert "name" in missing_name.context["form"].errors
        bad_days = client.post(PATH, receipt_fields(context, day, restriction_days="-1"))
        assert b"Restriction days cannot be negative" in bad_days.content
        reviewed = client.post(PATH, receipt_fields(context, day))
        assert reviewed.context["confirmation"]
        session = client.session
        other = PIC.objects.create(property=prop, number="0TEST002")
        session["farm_selection"] = [prop.pk, other.pk]
        session.save()
        new_context = client.get(PATH).wsgi_request.farm_context
        assert save(client, new_context, reviewed, path=PATH).status_code == 403
        assert not Inventory.objects.exists()
        actor.properties.clear()
        assert client.get(PATH).status_code == 302


def test_combined_period_reaches_treatment_safe_sale_and_retains_old_fields(farm):
    _, _, actor, _ = farm
    with clock.at(T):
        old_id = chemical(actor, name="Older batch", supplier_name="Original supplier")
        old_receipt = Event.objects.get(kind="receipt")
        mob = setup_mob(actor, 1)
        client, context = client_for(actor)
        reviewed = client.post(PATH, receipt_fields(context, today(actor), dose_per_head="10"))
        assert save(client, context, reviewed, path=PATH).status_code == 302
        item = Inventory.objects.get(name="Synthetic stock")
        treatment_form = client.post("/action/treat/", {
            "farm_context": context, "treatment_date": today(actor), "mob": mob, "item": item.pk,
        })
        assert treatment_form.context["effects"]["combined_restriction_days"] == 21
        assert save(client, context, treatment_form, path="/action/treat/").status_code == 200
        restriction = Restriction.objects.get()
        safe_date = today(actor) + timedelta(days=21)
        assert restriction.days == 21 and calendar_date(actor, restriction.ends_at) == safe_date
        assert [row["safe"] for row in client.get("/animals/").context["rows"]] == [safe_date]
        with pytest.raises(ValidationError, match="Departure is within a restriction"):
            run(actor, "sale", {"mob": mob, "destination_pic": "0DEST001", "nvd": "00000001", "price": "100"})
        old = Inventory.objects.get(pk=old_id)
        assert (old.whp_days, old.esi_days, old.restriction_days) == (7, 14, 14)
        old_receipt.refresh_from_db()
        assert old_receipt.details["supplier_name"] == "Original supplier"
