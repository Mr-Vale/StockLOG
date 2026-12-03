"""Chromium checks for shared stock editing and treatment batch selection."""

from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright

from herd.feed import today
from herd.models import Audit, Event, Inventory
from .test_browser import browser, db_query, sign_in
from .test_business_rules import setup_mob
from .test_chemical_workflow import chemical

OUT = Path(__file__).resolve().parents[1] / "docs/testing/generated/chemical-workflow"


@pytest.mark.django_db(transaction=True)
def test_chemical_table_selection_and_treatment_preview(farm, live_server):
    _, _, actor, _ = farm
    mob = setup_mob(actor, 2)
    first = str(chemical(actor, date_value="2099-01-01"))
    second = str(chemical(actor, batch="Batch B", dose_per_head=None, date_value="2099-02-01"))
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        engine = browser(playwright)
        page = engine.new_page(viewport={"width": 1440, "height": 1000})
        sign_in(page, live_server.url)
        page.goto(live_server.url + "/inventory/chemical/")
        expect(page.get_by_role("link", name="Add Chemical", exact=True)).to_be_visible()
        expect(page.get_by_role("link", name="Product ▲")).to_be_visible()
        page.get_by_role("link", name="Bulk Edit", exact=True).click()
        expect(page.get_by_role("button", name="Next")).to_be_disabled()
        expect(page.get_by_role("link", name="Remove Chemical")).to_have_attribute("aria-disabled", "true")
        page.locator(f'[name=selected_ids][value="{first}"]').check()
        page.get_by_role("link", name="Batch/Date", exact=True).click()
        expect(page.locator(f'[name=selected_ids][value="{first}"]')).to_be_checked()
        page.get_by_role("button", name="Next").click()
        page.locator(f'[name="{first}_units"]').fill("1.5")
        expect(page.locator("[data-stock-total]")).to_have_text("7.5")
        page.locator(f'[name="{first}_reason"]').fill("Counted")
        page.get_by_role("button", name="Preview", exact=True).click()
        expect(page.get_by_role("columnheader", name="Proposed Remaining Stock")).to_be_visible()
        expect(page.get_by_role("cell", name="7.5 L", exact=True)).to_be_visible()
        page.get_by_role("button", name="Save", exact=True).click()
        expect(page).to_have_url(live_server.url + "/inventory/chemical/")
        assert db_query(lambda: Inventory.objects.get(pk=first).balance) == 7500
        page.get_by_role("link", name="Cattle Treatment", exact=True).click()
        expect(page.get_by_label("Treatment Date")).to_have_value(today(actor).isoformat())
        page.locator("[name=mob]").select_option(str(mob))
        product = page.get_by_label("Chemical product / batch")
        dose = page.get_by_label("Actual dose per head")
        product.select_option(second)
        expect(dose).to_be_visible()
        expect(dose).to_have_attribute("required", "")
        dose.fill("9")
        product.select_option(first)
        expect(dose).to_be_hidden()
        expect(page.locator('[data-treatment-value="batch"]')).to_have_text("Batch A")
        expect(page.locator('[data-treatment-value="dose"]')).to_have_text("10")
        for width in (1440, 390):
            page.set_viewport_size({"width": width, "height": 1000})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.screenshot(path=str(OUT / f"form-{width}.png"), full_page=True)
        page.get_by_role("button", name="Preview Effect").click()
        expect(page.get_by_role("columnheader", name="WHP end")).to_be_visible()
        expect(page.get_by_role("cell", name="7480 mL", exact=True)).to_be_visible()
        assert not db_query(lambda: Event.objects.filter(kind="treat").exists())
        for width in (1440, 390):
            page.set_viewport_size({"width": width, "height": 1000})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.screenshot(path=str(OUT / f"preview-{width}.png"), full_page=True)
        page.get_by_role("button", name="Confirm Save").click()
        expect(page.get_by_role("heading", name="Saved and confirmed")).to_be_visible()
        assert db_query(lambda: Audit.objects.filter(action="treat").count()) == 1
        page.goto(live_server.url + "/inventory/chemical/product/" + first + "/")
        expect(page.get_by_role("heading", name="Recorded Treatment Activity")).to_be_visible()
        expect(page.get_by_role("cell", name="20 mL", exact=True)).to_be_visible()
        engine.close()


@pytest.mark.django_db(transaction=True)
def test_add_chemical_date_and_simplified_preview(farm, live_server):
    _, _, actor, _ = farm
    OUT.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        engine = browser(playwright)
        page = engine.new_page(viewport={"width": 1440, "height": 1000})
        sign_in(page, live_server.url)
        page.goto(live_server.url + "/inventory/chemical/")
        page.get_by_role("link", name="Add Chemical", exact=True).click()
        day = today(actor).isoformat()
        expect(page.locator("[name=receipt_date]")).to_have_value(day)
        expect(page.locator("[name=receipt_date]")).to_have_attribute("type", "date")
        vet = page.get_by_role("checkbox", name="Veterinary Drug")
        expect(vet).not_to_be_checked()
        vet.check()
        expect(page.locator("[data-feed-field=package_size] label + .helptext + input")).to_have_count(1)
        expect(page.get_by_text("(tablets per box, ml per bottle, L per drum etc)", exact=True)).to_be_visible()
        for field in ("reason", "time_offset", "whp_days", "esi_days", "storage", "signed_by_name"):
            expect(page.locator(f"[name={field}]")).to_have_count(0)
        for field, value in {
            "name": "Browser receipt", "packages": "2", "package_size": "5", "package_price": "25",
            "restriction_days": "21", "supplier_name": "Browser supplier", "source_address": "1 Synthetic Road",
        }.items():
            page.locator(f"[name={field}]").fill(value)
        page.locator("[name=stock_unit]").select_option("L")
        page.locator("[name=dose_unit]").select_option("mL")
        for width in (1440, 390):
            page.set_viewport_size({"width": width, "height": 1000})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.screenshot(path=str(OUT / f"add-chemical-{width}.png"), full_page=True)
        page.get_by_role("button", name="Preview", exact=True).click()
        expect(page.get_by_role("rowheader", name="Product Name", exact=True)).to_be_visible()
        expect(page.get_by_role("rowheader", name="Combined WHP / ESI (days)", exact=True)).to_be_visible()
        expect(page.get_by_role("cell", name="Browser supplier", exact=True)).to_be_visible()
        expect(page.get_by_role("cell", name="1 Synthetic Road", exact=True)).to_be_visible()
        expect(page.get_by_role("rowheader", name="Date", exact=True)).to_be_visible()
        page.screenshot(path=str(OUT / "add-chemical-preview.png"), full_page=True)
        page.get_by_role("button", name="Save", exact=True).click()
        expect(page.get_by_role("link", name="Browser receipt", exact=True)).to_be_visible()
        assert db_query(lambda: Inventory.objects.get(name="Browser receipt").category) == "veterinary"
        engine.close()
