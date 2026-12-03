from datetime import timedelta
from decimal import Decimal

import pytest

from herd import clock
from herd.feed import today
from herd.models import PIC, Allocation, Animal, Audit, Event, Inventory, Property, Restriction, StockPosting

from .test_business_rules import T, setup_mob
from .test_feed_inventory import preview, save
from .test_feed_workflows import add, client_for, issue
from .test_foundations import run

pytestmark = pytest.mark.django_db


def chemical(actor, **kwargs):
    fields = dict(kind="chemical", name="Synthetic product", packages=2, package_size=5,
                  stock_unit="L", dose_unit="mL", package_price=100, batch="Batch A",
                  date_kind="expiry", date_value="2025-01-01", dose_per_head=10,
                  whp_days=7, esi_days=14)
    return run(actor, "receipt", {**fields, **kwargs})["item"]


def test_chemical_add_selection_details_and_precise_units(farm):
    _, _, actor, _ = farm
    with clock.at(T):
        client, context = client_for(actor)
        added = client.post("/inventory/chemical/add/", {
            "farm_context": context, "task": "preview", "name": "Reviewed chemical",
            "receipt_date": today(actor).isoformat(),
            "packages": "2", "package_size": "5", "package_price": "100",
            "stock_unit": "L", "dose_unit": "mL", "batch": "B2",
            "date_kind": "expiry", "date_value": "2025-01-01",
            "restriction_days": "14", "dose_per_head": "10",
        })
        assert added.context["confirmation"]
        assert not Inventory.objects.exists()
        assert b"<th>Received quantity</th>" in added.content
        assert save(client, context, added, path="/inventory/chemical/add/").url == "/inventory/chemical/"
        item = Inventory.objects.get()
        assert item.restriction_days == 14 and item.whp_days is None and item.esi_days is None
        assert item.dose_per_head == 10
        second = chemical(actor, name="Second")
        feed = add(actor)["item"]
        base = "/inventory/chemical/"
        table = client.get(base + "?sort=price")
        assert [row["identity"] for row in table.context["rows"]] == [str(item.pk), str(second)]
        assert b"Remove Chemical" in table.content and b"Add Chemical" in table.content
        bulk = base + "stocktake/"
        for ids in ([], [feed]):
            assert client.post(bulk, {"farm_context": context, "task": "select", "selected_ids": ids}).status_code == 400
        selected = client.post(bulk, {
            "farm_context": context, "task": "select", "selected_ids": [item.pk, second],
        })
        review = preview(client, context, selected, {
            item.pk: dict(units="1.5", reason="Counted"),
            second: dict(units="0.75", reason="Counted"),
        }, path=bulk)
        assert b"Proposed Units Remaining" in review.content and b"7.5 L" in review.content
        assert len(review.context["changes"]) == 2
        assert Inventory.objects.get(pk=item.pk).balance == 10000
        assert save(client, context, review, path=bulk).status_code == 302
        item.refresh_from_db()
        assert item.balance == 7500
        assert Audit.objects.filter(action="feed_adjust").count() == 1
        with clock.at(T + 1):
            run(actor, "stocktake", {"item": item.pk, "actual": "7500.000000000001", "reason": "Fine count"})
        with clock.at(T + 2):
            detail_path = f"{base}product/{item.pk}/"
            detail = client.get(detail_path)
            assert b"Chemical and Stock" in detail.content
            assert b"No recorded treatment activity" in detail.content
            initial = detail.context["form"][f"{item.pk}_units"].value()
            invalid = preview(client, context, detail, {item.pk: dict(units="-0.01", reason="Invalid")}, path=detail_path)
            assert invalid.context["form"].errors and not invalid.context.get("confirmation")
            reviewed = preview(client, context, detail, {
                item.pk: dict(units=initial, reason="Retire only", retired="on"),
            }, path=detail_path)
            assert save(client, context, reviewed, path=detail_path).url == detail_path
            item.refresh_from_db()
            assert item.balance == Decimal("7500.000000000001") and item.retired
            retirement = Event.objects.filter(kind="feed_adjust").last()
            assert not StockPosting.objects.filter(event=retirement).exists()
            remove = base + "retire/"
            selected = client.post(remove, {"farm_context": context, "task": "select", "selected_ids": [second]})
            reviewed = preview(client, context, selected, {
                second: dict(units=".5", reason="Dispose of excess", retired="on"),
            }, path=remove)
            assert b"Quantity removed" in reviewed.content and b"2.5 L" in reviewed.content
            assert save(client, context, reviewed, path=remove).url == base


def test_treatment_uses_batch_defaults_refreshes_preview_and_keeps_history(farm):
    prop, _, actor, _ = farm
    with clock.at(T):
        mob = setup_mob(actor, 2)
        item_id = chemical(actor)
        manual_id = chemical(actor, batch="Batch B", dose_per_head=None,
                             whp_days=None, esi_days=None, restriction_days=28)
        client, context = client_for(actor)
        path = "/action/treat/"
        first = client.get(path)
        day = today(actor)
        assert first.context["form"].fields["treatment_date"].initial == day
        assert b"Batch A" in first.content and b"Batch B" in first.content
        payload = {"farm_context": context, "treatment_date": day.isoformat(), "mob": mob, "item": item_id,
                   "notes": "Recorded in the yard"}
        reviewed = client.post(path, payload)
        effects = reviewed.context["effects"]
        assert Decimal(effects["consumed"]) == 20 and Decimal(effects["balance"]) == 9980
        assert effects["count"] == 2 and Decimal(effects["cost"]) == Decimal(".4")
        assert Decimal(effects["cost_per_head"]) == Decimal(".2")
        assert effects["whp_date"] == (day + timedelta(days=7)).isoformat()
        assert effects["esi_date"] == (day + timedelta(days=14)).isoformat()
        assert not Event.objects.filter(kind="treat").exists()
        run(actor, "stocktake", {"item": item_id, "actual": 5000, "reason": "Concurrent count"})
        refreshed = save(client, context, reviewed, path=path)
        assert refreshed.context["confirmation"]
        assert Decimal(refreshed.context["effects"]["balance"]) == 4980
        assert not Event.objects.filter(kind="treat").exists()
        assert save(client, context, refreshed, path=path).status_code == 200
        assert save(client, context, refreshed, path=path).status_code == 200
        event = Event.objects.get(kind="treat")
        assert Inventory.objects.get(pk=item_id).balance == 4980
        assert Restriction.objects.filter(event=event, days=14).count() == 2
        assert Allocation.objects.filter(event=event, category="chemical", amount=Decimal("-.2")).count() == 2
        assert Audit.objects.filter(event=event, action="treat").count() == 1
        detail = client.get(f"/inventory/chemical/product/{item_id}/")
        assert b"Recorded Treatment Activity" in detail.content
        assert b"Recorded in the yard" in detail.content and len(detail.context["activity"]) == 1
        required = client.post(path, {**payload, "item": manual_id})
        assert "dose" in required.context["form"].errors
        legacy = client.post(path, {**payload, "item": manual_id, "dose": "12.5"})
        assert Decimal(legacy.context["effects"]["consumed"]) == 25
        assert legacy.context["effects"]["whp_date"] is None
        assert legacy.context["effects"]["combined_date"] == (day + timedelta(days=28)).isoformat()
        future = client.post(path, {**payload, "treatment_date": (day + timedelta(days=1)).isoformat()})
        assert "treatment_date" in future.context["form"].errors
        other = Property.objects.create(name="Other", address="Other", owner="Other")
        foreign = Inventory.objects.create(property=other, kind="chemical", name="Foreign", signature="foreign",
                                           unit_cost=1, balance=100)
        assert client.get(f"/inventory/chemical/product/{foreign.pk}/").status_code == 404
        assert "item" in client.post(path, {**payload, "item": foreign.pk}).context["form"].errors
        actor.pic = PIC.objects.create(property=prop, number="0TEST002")
        actor.save(update_fields=["pic"])
        other_pic_client, other_context = client_for(actor)
        assert not other_pic_client.get(f"/inventory/chemical/product/{item_id}/").context["activity"]
        wrong_mob = other_pic_client.post(path, {**payload, "farm_context": other_context})
        assert "mob" in wrong_mob.context["form"].errors


def test_feed_product_activity_and_unchanged_units(farm):
    _, _, actor, _ = farm
    with clock.at(T):
        mob = setup_mob(actor, 1)
        item = Inventory.objects.get(pk=add(actor)["item"])
        client, context = client_for(actor)
        path = f"/inventory/feed/product/{item.pk}/"
        assert b"No recorded feeding activity" in client.get(path).content
        run(actor, "feed", issue(actor, mob, item, quantity="0.123456789012", mode="measure"))
        item.refresh_from_db()
        detail = client.get(path)
        assert b"Feed and Stock" in detail.content and b"Recorded Feeding Activity" in detail.content
        assert len(detail.context["activity"]) == 1
        review = preview(client, context, detail, {item.pk: dict(
            units=detail.context["form"][f"{item.pk}_units"].value(), retired="on", reason="Retire record",
        )}, path=path)
        assert save(client, context, review, path=path).status_code == 302
        assert Inventory.objects.get(pk=item.pk).balance == item.balance


def test_backdated_individual_treatment_uses_event_time_pic(farm):
    prop, _, actor, _ = farm
    with clock.at(T):
        setup_mob(actor, 1)
        animal = Animal.objects.get()
        old_day = today(actor).isoformat()
        item = chemical(actor)
        other_pic = PIC.objects.create(property=prop, number="0TEST002")
    with clock.at(T + 86400 * 2):
        run(actor, "transfer", {"animal": animal.label, "destination_pic": other_pic.number, "nvd": "00000001"})
        actor.pic = other_pic
        actor.save(update_fields=["pic"])
        client, context = client_for(actor)
        payload = {"farm_context": context, "animal": animal.label, "item": item}
        old = client.post("/action/treat/", {**payload, "treatment_date": old_day})
        assert b"present on this PIC on the treatment date" in old.content
        assert not old.context.get("confirmation")
        assert client.post("/action/treat/", {
            **payload, "treatment_date": today(actor).isoformat(),
        }).context.get("confirmation")
