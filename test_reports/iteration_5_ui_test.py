"""Iteration 5 frontend E2E verification for the Demos module and DataTable regressions."""
import asyncio
import json
import os
import re
from pathlib import Path

from dotenv import dotenv_values
from playwright.async_api import async_playwright
from pymongo import MongoClient

BASE_URL = dotenv_values("/app/frontend/.env")["REACT_APP_BACKEND_URL"].rstrip("/")
BACKEND_ENV = dotenv_values("/app/backend/.env")
OUTPUT = Path("/app/test_reports/iteration_5_ui")
OUTPUT.mkdir(parents=True, exist_ok=True)
MARKER = "ITERATION_5_QA_DEMO"


def credentials():
    text = Path("/app/memory/test_credentials.md").read_text(encoding="utf-8")
    match = re.search(r"\|\s*Admin\s*\|\s*([^|\s]+)\s*\|\s*([^|\s]+)\s*\|", text)
    if not match:
        raise RuntimeError("Admin credentials missing")
    return match.group(1), match.group(2)


def cleanup():
    """Delete only records carrying the unique UI-test marker and generated artifacts."""
    client = MongoClient(BACKEND_ENV["MONGO_URL"])
    db = client[BACKEND_ENV["DB_NAME"]]
    demos = list(db.demos.find({"agenda": MARKER}))
    for demo in demos:
        demo_id = demo["id"]
        number = demo.get("number", "")
        lead_id = demo.get("lead_id")
        bill_ids = [row.get("bill_id") for row in db.demo_expenses.find({"demo_id": demo_id}) if row.get("bill_id")]
        if bill_ids:
            db.demo_bills.delete_many({"id": {"$in": bill_ids}})
        db.demo_bills.delete_many({"demo_id": demo_id})
        db.demo_expenses.delete_many({"demo_id": demo_id})
        db.followups.delete_many({"source_demo": number})
        db.email_outbox.delete_many({"$or": [{"meta.demo_id": demo_id}, {"meta.number": number}]})
        db.notifications.delete_many({"body": {"$regex": re.escape(number)}})
        db.activity_logs.delete_many({"ref": number})
        db.demos.delete_one({"id": demo_id})
        if lead_id:
            newest = db.followups.find_one({"lead_id": lead_id}, sort=[("date", -1), ("created_at", -1)])
            operation = {"$unset": {"last_demo_at": "", "last_demo_note": "", "last_demo_number": ""}}
            if newest and newest.get("date"):
                operation["$set"] = {"last_contact": newest["date"]}
            else:
                operation["$unset"]["last_contact"] = ""
            db.leads.update_one({"id": lead_id, "last_demo_number": number}, operation)
        print(f"CLEANUP: removed {number}")
    client.close()


async def check_ids(page, ids, context):
    for test_id in ids:
        count = await page.locator(f'[data-testid="{test_id}"]').count()
        assert count == 1, f"{context}: {test_id} count={count}"
    print(f"PASS: {context} expected test IDs present ({len(ids)})")


async def visible_missing_testids(page, scope_selector):
    return await page.locator(scope_selector).last.evaluate("""root => {
      const selector = 'button,input,textarea,select,a[href],[role="combobox"],[role="tab"],[role="option"]';
      return Array.from(root.querySelectorAll(selector)).filter(el => {
        const s = getComputedStyle(el); const r = el.getBoundingClientRect();
        return s.display !== 'none' && s.visibility !== 'hidden' && s.opacity !== '0' && s.pointerEvents !== 'none' && r.width > 0 && r.height > 0 && !el.dataset.testid && !el.closest('[data-testid]');
      }).map(el => ({tag: el.tagName, role: el.getAttribute('role'), text: (el.innerText || el.getAttribute('placeholder') || el.getAttribute('aria-label') || '').trim().slice(0,80)}));
    }""")


async def choose_first_option(page, trigger_testid, group_index=None):
    await page.locator(f'[data-testid="{trigger_testid}"]').click()
    await page.wait_for_timeout(250)
    if group_index is None:
        option = page.get_by_role("option").first
    else:
        option = page.locator('[role="group"]').nth(group_index).get_by_role("option").first
    await option.wait_for(timeout=5000)
    text = (await option.inner_text()).strip()
    await option.click()
    return text


async def run():
    cleanup()
    email, password = credentials()
    console_errors = []
    failed_responses = []
    missing_option_ids = []
    created_number = None
    planned_product = None
    actual_product = None

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path="/root/bin/chromium", headless=True, args=["--no-sandbox"])
        context = await browser.new_context(viewport={"width": 1920, "height": 800}, accept_downloads=True)
        page = await context.new_page()
        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
        page.on("response", lambda response: failed_responses.append((response.status, response.url)) if response.status >= 400 and "/api/" in response.url else None)
        try:
            await page.goto(f"{BASE_URL}/login", wait_until="domcontentloaded", timeout=30000)
            await page.locator('[data-testid="login-email"]').wait_for(timeout=15000)
            await page.locator('[data-testid="login-email"]').fill(email)
            await page.locator('[data-testid="login-password"]').fill(password)
            await page.locator('[data-testid="login-submit"]').click()
            await page.wait_for_url("**/app/dashboard", timeout=20000)
            print("PASS: Admin login")

            await page.goto(f"{BASE_URL}/app/demos", wait_until="domcontentloaded", timeout=30000)
            await page.get_by_role("heading", name="Demos & Training", exact=True).wait_for(timeout=15000)
            await page.wait_for_timeout(1200)
            await check_ids(page, [
                "kpi-upcoming", "kpi-upcoming-value", "kpi-completed", "kpi-completed-value",
                "kpi-avg-rating", "kpi-avg-rating-value", "kpi-visit-expenses", "kpi-visit-expenses-value",
                "demo-search", "demo-status-filter", "demo-kind-filter", "new-demo-btn", "demo-export-btn",
                "demo-tab-list", "demo-tab-expenses"
            ], "Demos list/KPIs/filters")

            await page.locator('[data-testid="new-demo-btn"]').click()
            dialog = page.locator('[role="dialog"]:visible')
            await dialog.wait_for(timeout=5000)
            await check_ids(page, [
                "df-kind", "df-customer", "df-contact", "df-email", "df-phone", "df-mode", "df-location",
                "df-start", "df-end", "df-days", "df-travel-start", "df-travel-end", "df-products",
                "df-agenda", "df-notify", "df-cancel", "df-save", "dialog-close"
            ], "Schedule dialog")
            customer_text = await choose_first_option(page, "df-customer", group_index=1)
            print(f"INFO: selected CRM lead option: {customer_text}")
            planned_product = await choose_first_option(page, "df-products")
            print(f"INFO: planned product: {planned_product}")
            remove_planned = page.locator(f'[data-testid="df-product-remove-{planned_product}"]')
            assert await remove_planned.count() == 1, "Planned-product remove test ID missing"
            await page.locator('[data-testid="df-agenda"]').fill(MARKER)
            schedule_missing = await visible_missing_testids(page, '[role="dialog"]:visible')
            print(f"SWEEP schedule uninstrumented visible controls: {json.dumps(schedule_missing)}")
            await page.locator('[data-testid="df-products"]').click()
            await page.wait_for_timeout(200)
            option_missing = await page.locator('[role="option"]:visible:not([data-testid])').count()
            if option_missing:
                missing_option_ids.append(f"schedule product options={option_missing}")
            await page.keyboard.press("Escape")
            async with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/api/demos"), timeout=20000) as create_info:
                await page.locator('[data-testid="df-save"]').click()
            create_response = await create_info.value
            assert create_response.status in (200, 201), f"Create demo status {create_response.status}"
            created = await create_response.json()
            created_number = created["number"]
            print(f"PASS: scheduled {created_number} from CRM lead")
            await dialog.wait_for(state="hidden", timeout=10000)
            await page.wait_for_timeout(1200)

            desktop_row = page.locator(f'[data-testid="demo-row-{created_number}"]')
            mobile_row = page.locator(f'[data-testid="demo-row-{created_number}-mobile"]')
            assert await desktop_row.count() == 1, f"Desktop row ID count={await desktop_row.count()}"
            assert await mobile_row.count() == 1, f"Mobile row ID count={await mobile_row.count()}"
            assert await desktop_row.evaluate("el => el.tagName") == "TR"
            print("PASS: exact desktop demo row ID resolves once and is on TR")
            await desktop_row.click()
            await page.locator('[data-testid="dd-tab-overview"]').wait_for(timeout=10000)
            assert await page.locator('[data-testid="sheet-close"]').count() == 1
            print("PASS: row click opened demo detail sheet")

            # Confirm dialog instrumentation and action.
            await page.locator('[data-testid="dd-confirm"]').click()
            await check_ids(page, ["dd-start", "dd-end", "dd-days", "dd-travel-start", "dd-travel-end", "dd-note", "dd-action-back", "dd-action-save", "dialog-close"], "Confirm dialog")
            confirm_missing = await visible_missing_testids(page, '[role="dialog"]:visible')
            print(f"SWEEP confirm uninstrumented visible controls: {json.dumps(confirm_missing)}")
            async with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/confirm"), timeout=20000):
                await page.locator('[data-testid="dd-action-save"]').click()
            await page.get_by_role("dialog", name="Confirm the dates").wait_for(state="hidden", timeout=10000)
            print("PASS: demo confirmed")

            # Reschedule and cancel dialogs: sweep, then back out without changing record.
            await page.locator('[data-testid="dd-reschedule"]').click()
            await check_ids(page, ["dd-start", "dd-end", "dd-days", "dd-travel-start", "dd-travel-end", "dd-reason", "dd-action-back", "dd-action-save", "dialog-close"], "Reschedule dialog")
            await page.locator('[data-testid="dd-action-back"]').click()
            await page.locator('[data-testid="dd-cancel"]').click()
            await check_ids(page, ["dd-cancel-reason", "dd-action-back", "dd-action-save", "dialog-close"], "Cancel dialog")
            await page.locator('[data-testid="dd-action-back"]').click()

            # Completion: add an unplanned catalog product, remove the planned chip, and save exactly one product.
            await page.locator('[data-testid="dd-complete"]').click()
            await check_ids(page, [
                "att-name-0", "att-desig-0", "att-email-0", "att-add", "comp-days", "comp-travel-start",
                "comp-travel-end", "comp-performance", "comp-outcome", "comp-products", "comp-add-product",
                "comp-summary", "comp-back", "comp-save", "dialog-close"
            ], "Completion dialog")
            assert await page.locator(f'[data-testid="comp-product-remove-{planned_product}"]').count() == 1
            actual_product = await choose_first_option(page, "comp-add-product")
            assert actual_product != planned_product
            await page.locator(f'[data-testid="comp-product-remove-{planned_product}"]').click()
            product_area = page.locator('[data-testid="comp-products"]')
            product_text = (await product_area.inner_text()).strip()
            assert actual_product in product_text and planned_product not in product_text
            await page.locator('[data-testid="att-name-0"]').fill("QA Attendee")
            await page.locator('[data-testid="att-desig-0"]').fill("QA Engineer")
            await page.locator('[data-testid="att-email-0"]').fill("qa@example.test")
            await page.locator('[data-testid="comp-summary"]').fill("Iteration 5 completion verification")
            complete_missing = await visible_missing_testids(page, '[role="dialog"]:visible')
            print(f"SWEEP completion uninstrumented visible controls: {json.dumps(complete_missing)}")
            await page.locator('[data-testid="comp-add-product"]').click()
            await page.wait_for_timeout(200)
            option_missing = await page.locator('[role="option"]:visible:not([data-testid])').count()
            if option_missing:
                missing_option_ids.append(f"completion product options={option_missing}")
            await page.keyboard.press("Escape")
            async with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/complete"), timeout=20000) as complete_info:
                await page.locator('[data-testid="comp-save"]').click()
            assert (await complete_info.value).status == 200
            await page.get_by_role("dialog", name="Close the session").wait_for(state="hidden", timeout=10000)
            await page.locator('[data-testid="dd-tab-session"]').click()
            demonstrated = page.locator('[data-testid="dd-products-demonstrated"]')
            await demonstrated.wait_for(timeout=5000)
            demonstrated_text = " ".join((await demonstrated.inner_text()).split())
            assert actual_product in demonstrated_text, demonstrated_text
            assert planned_product not in demonstrated_text, demonstrated_text
            chips = demonstrated.locator("span")
            assert await chips.count() == 1, f"Expected exactly one demonstrated-product chip, got {await chips.count()}"
            print(f"PASS: Session shows exactly saved product: {actual_product}")
            await page.screenshot(path=str(OUTPUT / "completed_session.jpeg"), quality=40, full_page=False)

            # Administrator override sweep.
            await page.locator('[data-testid="dd-admin-edit"]').click()
            await check_ids(page, [
                "ae-kind", "ae-status", "ae-customer", "ae-company", "ae-contact-person", "ae-contact-email",
                "ae-contact-phone", "ae-location", "ae-mode", "ae-start_date", "ae-end_date", "ae-travel_start",
                "ae-travel_end", "ae-proposed_start", "ae-proposed_end", "ae-days", "ae-actual-days",
                "ae-performance", "ae-outcome", "ae-att-0", "ae-att-desig-0", "ae-att-email-0", "ae-att-add",
                "ae-summary", "ae-products", "ae-products-add", "ae-products-demonstrated",
                "ae-products-demonstrated-add", "ae-team", "ae-agenda", "ae-reason", "ae-cancel", "ae-save", "dialog-close"
            ], "Admin override dialog")
            assert await page.locator('[data-testid^="ae-team-"]').count() > 0
            assert await page.locator(f'[data-testid="ae-products-demonstrated-remove-{actual_product}"]').count() == 1
            admin_missing = await visible_missing_testids(page, '[role="dialog"]:visible')
            print(f"SWEEP admin uninstrumented visible controls: {json.dumps(admin_missing)}")
            await page.locator('[data-testid="ae-products-add"]').click()
            await page.wait_for_timeout(200)
            option_missing = await page.locator('[role="option"]:visible:not([data-testid])').count()
            if option_missing:
                missing_option_ids.append(f"admin product options={option_missing}")
            await page.keyboard.press("Escape")
            await page.locator('[data-testid="ae-cancel"]').click()

            # Expense add, pending actions, bill viewer, approve, and delete.
            await page.locator('[data-testid="dd-tab-expenses"]').click()
            await page.locator('[data-testid="add-expense-btn"]').click()
            await check_ids(page, [
                "scan-bill-input", "attach-bill-input", "exp-category", "exp-vendor", "exp-date", "exp-reference",
                "exp-amount", "exp-tax", "exp-desc", "exp-cancel", "exp-save", "dialog-close"
            ], "Add expense dialog")
            expense_missing = await visible_missing_testids(page, '[role="dialog"]:visible')
            print(f"SWEEP expense-add uninstrumented visible controls: {json.dumps(expense_missing)}")
            pdf_path = OUTPUT / "qa-bill.pdf"
            pdf_path.write_bytes(b"%PDF-1.4\n1 0 obj<</Type/Catalog>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF")
            await page.locator('[data-testid="attach-bill-input"]').set_input_files(str(pdf_path))
            await page.locator('[data-testid="exp-vendor"]').fill("TEST Iteration 5 Vendor")
            await page.locator('[data-testid="exp-reference"]').fill("TEST-I5-REF")
            await page.locator('[data-testid="exp-amount"]').fill("125.50")
            await page.locator('[data-testid="exp-tax"]').fill("12.50")
            await page.locator('[data-testid="exp-desc"]').fill("Iteration 5 expense")
            async with page.expect_response(lambda r: r.request.method == "POST" and "/expenses" in r.url and not r.url.endswith("summary"), timeout=20000):
                await page.locator('[data-testid="exp-save"]').click()
            await page.get_by_role("dialog", name="Add an expense").wait_for(state="hidden", timeout=10000)
            await page.wait_for_timeout(1200)
            expense_row = page.locator('[data-testid^="expense-"]').first
            await expense_row.wait_for(timeout=10000)
            expense_tid = await expense_row.get_attribute("data-testid")
            expense_number = expense_tid.removeprefix("expense-")
            await check_ids(page, [f"view-bill-{expense_number}", f"approve-exp-{expense_number}", f"reject-exp-{expense_number}", f"delete-exp-{expense_number}"], "Pending expense actions")
            await page.locator(f'[data-testid="view-bill-{expense_number}"]').click()
            await page.locator('[data-testid="bill-open-pdf"]').wait_for(timeout=10000)
            await check_ids(page, ["bill-open-pdf", "dialog-close"], "PDF bill viewer")
            await page.locator('[data-testid="dialog-close"]').click()
            async with page.expect_response(lambda r: r.request.method == "POST" and "/decide" in r.url, timeout=15000):
                await page.locator(f'[data-testid="approve-exp-{expense_number}"]').click()
            await page.wait_for_timeout(1000)
            page.once("dialog", lambda d: asyncio.create_task(d.accept()))
            async with page.expect_response(lambda r: r.request.method == "DELETE" and "/expenses/" in r.url, timeout=15000):
                await page.locator(f'[data-testid="delete-exp-{expense_number}"]').click()
            await page.wait_for_timeout(1000)
            assert await page.locator(f'[data-testid="expense-{expense_number}"]').count() == 0
            print("PASS: expense add/bill-view/approve/delete flow")

            # Expense report instrumentation and tab switching.
            await page.locator('[data-testid="sheet-close"]').click()
            await page.locator('[data-testid="demo-tab-expenses"]').click()
            await page.locator('[data-testid="exp-period"]').wait_for(timeout=10000)
            await page.locator('[data-testid="exp-kpis"]').wait_for(timeout=10000)
            await check_ids(page, ["exp-period", "exp-kpis", "exp-by-category", "exp-by-person", "exp-by-customer", "exp-bills"], "Expense report")
            for tab_id in ["exp-by-person", "exp-by-customer", "exp-bills", "exp-by-category"]:
                await page.locator(f'[data-testid="{tab_id}"]').click()
            await page.locator('[data-testid="exp-period"]').click()
            await page.wait_for_timeout(200)
            option_missing = await page.locator('[role="option"]:visible:not([data-testid])').count()
            if option_missing:
                missing_option_ids.append(f"expense-period options={option_missing}")
            await page.get_by_role("option", name="Custom dates", exact=True).click()
            await check_ids(page, ["exp-from", "exp-to"], "Expense report custom dates")
            print("PASS: expense report tabs/custom period")

            # CRM DataTable regression: renders and clickable row still opens lead detail.
            await page.goto(f"{BASE_URL}/app/crm", wait_until="domcontentloaded", timeout=30000)
            await page.get_by_text("CRM", exact=True).first.wait_for(timeout=15000)
            await page.wait_for_timeout(1000)
            crm_rows = page.locator("tbody tr")
            assert await crm_rows.count() > 0
            await crm_rows.first.locator("td").nth(1).click()
            await page.locator('[data-testid="sheet-close"]').wait_for(timeout=10000)
            print("PASS: CRM DataTable renders and row click opens lead detail")
            await page.locator('[data-testid="sheet-close"]').click()

            # Inventory DataTable regression requested: render rows and test whether a plain row opens detail.
            await page.goto(f"{BASE_URL}/app/inventory", wait_until="domcontentloaded", timeout=30000)
            await page.get_by_text("Inventory", exact=True).first.wait_for(timeout=15000)
            await page.wait_for_timeout(1200)
            inv_rows = page.locator("tbody tr")
            assert await inv_rows.count() > 0
            before_sheets = await page.locator('[role="dialog"]:visible').count()
            await inv_rows.first.locator("td").first.click()
            await page.wait_for_timeout(600)
            after_sheets = await page.locator('[role="dialog"]:visible').count()
            if after_sheets <= before_sheets:
                print("FAIL: Inventory stock row click did not open a detail")
            else:
                print("PASS: Inventory stock row click opened detail")
            print("PASS: Inventory DataTable rows render")

            print(f"SWEEP remaining uninstrumented Radix options: {json.dumps(missing_option_ids)}")
            print(f"CONSOLE_ERRORS={json.dumps(console_errors)}")
            print(f"FAILED_API_RESPONSES={json.dumps(failed_responses)}")
            assert not console_errors, f"Console errors: {console_errors}"
            assert not failed_responses, f"Failed API responses: {failed_responses}"
            print("PASS: no console errors or failed API responses")
        finally:
            await browser.close()
            cleanup()


if __name__ == "__main__":
    asyncio.run(run())
