"""Iteration 6 Playwright E2E for demo calendar and automatic scheduling dates."""
import asyncio
import re
from pathlib import Path

import requests
from dotenv import dotenv_values
from playwright.async_api import async_playwright
from pymongo import MongoClient

BASE_URL = dotenv_values("/app/frontend/.env")["REACT_APP_BACKEND_URL"].rstrip("/")
BACKEND_ENV = dotenv_values("/app/backend/.env")
OUTPUT = Path("/app/test_reports/iteration_6_ui")
OUTPUT.mkdir(parents=True, exist_ok=True)
MARKER = "TEST_QA_ITERATION_6_UI"
TARGET_MONTH = "September 2026"


def credentials():
    text = Path("/app/memory/test_credentials.md").read_text(encoding="utf-8")
    result = {}
    for role, email, password in re.findall(
        r"\|\s*(Admin|Sales|Telecaller)\s*\|\s*([^|\s]+)\s*\|\s*([^|\s]+)\s*\|", text
    ):
        result.setdefault(role.lower(), (email, password))
    if not {"admin", "sales", "telecaller"}.issubset(result):
        raise RuntimeError("Required credentials are absent")
    return result


def cleanup():
    client = MongoClient(BACKEND_ENV["MONGO_URL"])
    db = client[BACKEND_ENV["DB_NAME"]]
    demos = list(db.demos.find({"agenda": {"$regex": f"^{MARKER}"}}, {"id": 1, "number": 1}))
    ids = [row["id"] for row in demos]
    numbers = [row.get("number", "") for row in demos]
    if ids:
        db.demo_bills.delete_many({"demo_id": {"$in": ids}})
        db.demo_expenses.delete_many({"demo_id": {"$in": ids}})
        db.demos.delete_many({"id": {"$in": ids}})
    if numbers:
        db.followups.delete_many({"source_demo": {"$in": numbers}})
        db.email_outbox.delete_many({"$or": [{"meta.demo_id": {"$in": ids}}, {"meta.number": {"$in": numbers}}]})
        db.notifications.delete_many({"body": {"$regex": "|".join(re.escape(n) for n in numbers)}})
        db.activity_logs.delete_many({"ref": {"$in": numbers}})
    client.close()
    if numbers:
        print(f"CLEANUP: removed UI demos {numbers}")


def create_fixture(creds):
    session = requests.Session()
    login = session.post(
        f"{BASE_URL}/api/auth/login",
        json={"email": creds["admin"][0], "password": creds["admin"][1]},
        timeout=30,
    )
    assert login.status_code == 200, login.text
    token = login.json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    staff = session.get(f"{BASE_URL}/api/staff/assignable", headers=headers, timeout=30)
    assert staff.status_code == 200, staff.text
    rohan = next(row for row in staff.json() if row["name"] == "Rohan Mehta")
    payload = {
        "kind": "Demo",
        "customer_name": f"{MARKER}_FIXTURE",
        "company_name": "QA Calendar Co",
        "contact_person": "QA Fixture",
        "contact_email": "",
        "mode": "On-site",
        "location": "QA Calendar Venue",
        "proposed_start": "2026-09-20",
        "proposed_end": "2026-09-22",
        "days": 3,
        "travel_start": "2026-09-19",
        "travel_end": "2026-09-23",
        "assigned_to_ids": [rohan["id"]],
        "agenda": f"{MARKER}_FIXTURE",
        "notify_customer": False,
    }
    created = session.post(f"{BASE_URL}/api/demos", headers=headers, json=payload, timeout=30)
    assert created.status_code == 200, created.text
    return created.json(), rohan


async def login(page, email, password):
    await page.goto(f"{BASE_URL}/login", wait_until="domcontentloaded", timeout=30000)
    await page.evaluate("localStorage.clear()")
    await page.reload(wait_until="domcontentloaded")
    await page.locator('[data-testid="login-email"]').wait_for(timeout=15000)
    await page.locator('[data-testid="login-email"]').fill(email)
    await page.locator('[data-testid="login-password"]').fill(password)
    await page.locator('[data-testid="login-submit"]').click()
    await page.wait_for_url("**/app/dashboard", timeout=20000)


async def select_option(page, trigger_id, name):
    await page.locator(f'[data-testid="{trigger_id}"]').click()
    await page.wait_for_timeout(200)
    await page.get_by_role("option", name=name, exact=True).click(force=True)


async def select_first_customer(page):
    await page.locator('[data-testid="df-customer"]').click()
    await page.wait_for_timeout(200)
    option = page.get_by_role("option").first
    await option.wait_for(timeout=10000)
    text = (await option.inner_text()).strip()
    await option.click(force=True)
    return text


async def set_date(locator, value):
    await locator.fill(value)
    await locator.dispatch_event("change")
    await asyncio.sleep(0.05)


async def go_to_month(page, target):
    for _ in range(36):
        current = (await page.locator('[data-testid="cal-month"]').inner_text()).strip()
        if current == target:
            return
        current_date = __import__("datetime").datetime.strptime(current, "%B %Y")
        target_date = __import__("datetime").datetime.strptime(target, "%B %Y")
        control = "cal-next" if current_date < target_date else "cal-prev"
        await page.locator(f'[data-testid="{control}"]').click()
        await page.wait_for_timeout(250)
    raise AssertionError(f"Could not navigate calendar to {target}")


async def run():
    cleanup()
    creds = credentials()
    fixture, rohan = create_fixture(creds)
    failures = []
    console_errors = []
    failed_api = []
    created_number = None

    def check(condition, message):
        if condition:
            print(f"PASS: {message}")
        else:
            print(f"FAIL: {message}")
            failures.append(message)

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path="/root/bin/chromium", headless=True, args=["--no-sandbox"])
        context = await browser.new_context(viewport={"width": 1920, "height": 1080})
        page = await context.new_page()
        page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
        page.on("response", lambda response: failed_api.append((response.status, response.url)) if response.status >= 500 and "/api/" in response.url else None)
        try:
            await login(page, *creds["admin"])
            print("PASS: Admin login")
            await page.goto(f"{BASE_URL}/app/demos", wait_until="domcontentloaded", timeout=30000)
            await page.locator('[data-testid="demo-tab-calendar"]').wait_for(timeout=15000)

            # Schedule form: bidirectional day/date sync and travel behavior.
            await page.locator('[data-testid="new-demo-btn"]').click()
            await page.locator('[data-testid="df-start"]').wait_for(timeout=10000)
            start = page.locator('[data-testid="df-start"]')
            end = page.locator('[data-testid="df-end"]')
            days = page.locator('[data-testid="df-days"]')
            travel_start = page.locator('[data-testid="df-travel-start"]')
            travel_end = page.locator('[data-testid="df-travel-end"]')
            check(await travel_start.input_value() == await start.input_value(), "Initial on-site travel start mirrors visit start")
            check(await travel_end.input_value() == await end.input_value(), "Initial on-site travel end mirrors visit end")

            await set_date(start, "2026-09-20")
            await set_date(end, "2026-09-23")
            check(await days.input_value() == "4", "End three days after start calculates inclusive duration 4")
            check(await travel_start.input_value() == "2026-09-20" and await travel_end.input_value() == "2026-09-23", "Travel follows changed visit range")

            await days.fill("2")
            await days.dispatch_event("change")
            check(await end.input_value() == "2026-09-21", "Typing duration 2 moves end to start plus one day")
            await set_date(start, "2026-09-25")
            check(await end.input_value() == "2026-09-25" and await days.input_value() == "1", "Start later than current end resets end and duration")

            await set_date(travel_start, "2026-09-24")
            await set_date(start, "2026-09-26")
            check(await travel_start.input_value() == "2026-09-24", "Manual travel edit stops automatic following")
            check(await page.locator('[data-testid="df-travel-reset"]').is_visible(), "Travel reset control appears after manual edit")

            # Mode must clear travel even if the user manually edited it.
            await select_option(page, "df-mode", "Online")
            check(await travel_start.input_value() == "" and await travel_end.input_value() == "", "Online mode clears manually edited travel dates")
            await select_option(page, "df-mode", "At our office")
            check(await travel_start.input_value() == "" and await travel_end.input_value() == "", "At our office mode keeps travel dates blank")
            await select_option(page, "df-mode", "On-site")
            reset = page.locator('[data-testid="df-travel-reset"]')
            if await reset.count():
                await reset.click()
            check(await travel_start.input_value() == await start.input_value() and await travel_end.input_value() == await end.input_value(), "Match visit dates restores on-site travel mirroring")

            # Prepare overlapping form and save despite warning.
            await set_date(start, "2026-09-20")
            await set_date(end, "2026-09-21")
            customer = await select_first_customer(page)
            print(f"INFO: selected customer {customer}")
            await page.locator(f'[data-testid="df-team-{rohan["id"]}"]').click()
            await page.locator('[data-testid="df-agenda"]').fill(f"{MARKER}_FORM")
            warning = page.locator('[data-testid="df-clash-warning"]')
            await warning.wait_for(timeout=10000)
            warning_text = " ".join((await warning.inner_text()).split())
            check(fixture["number"] in warning_text and "Rohan Mehta" in warning_text, "Schedule clash warning names existing reference and affected person")
            async with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/api/demos"), timeout=20000) as create_info:
                await page.locator('[data-testid="df-save"]').click()
            create_response = await create_info.value
            created = await create_response.json()
            created_number = created["number"]
            check(create_response.status == 200, "Saving an intentional clash is allowed")
            await page.get_by_text(re.compile(r"Saved anyway"), exact=False).wait_for(timeout=5000)
            print(f"PASS: warning toast appeared and {created_number} was created")

            # Calendar month grid, navigation, visual differentiation, clash ring/banner and detail opening.
            await page.locator('[data-testid="demo-tab-calendar"]').click()
            await page.locator('[data-testid="demo-calendar"]').wait_for(timeout=10000)
            weekday_text = (await page.locator('[data-testid="demo-calendar"]').inner_text()).lower()
            check(all(day in weekday_text for day in ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]), "Calendar renders Monday-Sunday weekday headers")
            initial_month = (await page.locator('[data-testid="cal-month"]').inner_text()).strip()
            await page.locator('[data-testid="cal-next"]').click()
            await page.wait_for_timeout(300)
            next_month = (await page.locator('[data-testid="cal-month"]').inner_text()).strip()
            check(next_month != initial_month, "Next navigation updates cal-month")
            await page.locator('[data-testid="cal-prev"]').click()
            await page.wait_for_timeout(300)
            check((await page.locator('[data-testid="cal-month"]').inner_text()).strip() == initial_month, "Previous navigation restores prior month")
            await page.locator('[data-testid="cal-today"]').click()
            await go_to_month(page, TARGET_MONTH)
            await page.wait_for_timeout(700)

            banner = page.locator('[data-testid="cal-clash-banner"]')
            await banner.wait_for(timeout=10000)
            banner_text = " ".join((await banner.inner_text()).split())
            check(fixture["number"] in banner_text and created_number in banner_text and "Rohan Mehta" in banner_text, "Calendar clash banner names both references and Rohan Mehta")
            fixture_session = page.locator(f'[data-testid="cal-entry-{fixture["number"]}-2026-09-20"]')
            created_session = page.locator(f'[data-testid="cal-entry-{created_number}-2026-09-20"]')
            fixture_travel = page.locator(f'[data-testid="cal-entry-{fixture["number"]}-2026-09-19"]')
            await fixture_session.wait_for(timeout=10000)
            check("ring-warning" in (await fixture_session.get_attribute("class") or "") and "ring-warning" in (await created_session.get_attribute("class") or ""), "Both clashing entries carry warning rings")
            travel_text = " ".join((await fixture_travel.inner_text()).split())
            check("travel" in travel_text and "border-dashed" in (await fixture_travel.get_attribute("class") or ""), "Travel day is dashed and labelled travel")
            session_text = " ".join((await fixture_session.inner_text()).split())
            check("travel" not in session_text and "RM" in session_text, "Session entry shows team initials without travel label")
            await fixture_travel.click()
            await page.locator('[data-testid="dd-tab-overview"]').wait_for(timeout=10000)
            check(await page.get_by_text(fixture["number"], exact=False).first.is_visible(), "Clicking a travel calendar entry opens its demo detail")
            await page.locator('[data-testid="sheet-close"]').click()

            # Confirm and reschedule dialogs should have the same auto-date and travel behavior.
            await created_session.click()
            await page.locator('[data-testid="dd-confirm"]').click()
            dd_start = page.locator('[data-testid="dd-start"]')
            dd_end = page.locator('[data-testid="dd-end"]')
            dd_days = page.locator('[data-testid="dd-days"]')
            dd_ts = page.locator('[data-testid="dd-travel-start"]')
            dd_te = page.locator('[data-testid="dd-travel-end"]')
            await set_date(dd_end, "2026-09-23")
            check(await dd_days.input_value() == "4", "Confirm dialog recalculates days from dates")
            check(await dd_ts.input_value() == "2026-09-20" and await dd_te.input_value() == "2026-09-23", "Confirm dialog travel mirrors edited visit dates")
            await dd_days.fill("2")
            await dd_days.dispatch_event("change")
            check(await dd_end.input_value() == "2026-09-21", "Confirm dialog day edit moves end date")
            await page.locator('[data-testid="dd-action-back"]').click()

            await page.locator('[data-testid="dd-reschedule"]').click()
            dd_end = page.locator('[data-testid="dd-end"]')
            dd_days = page.locator('[data-testid="dd-days"]')
            dd_te = page.locator('[data-testid="dd-travel-end"]')
            await set_date(dd_end, "2026-09-24")
            check(await dd_days.input_value() == "5", "Reschedule dialog recalculates days from dates")
            check(await dd_te.input_value() == "2026-09-24", "Reschedule dialog travel mirrors edited visit end")
            await dd_days.fill("3")
            await dd_days.dispatch_event("change")
            check(await dd_end.input_value() == "2026-09-22", "Reschedule dialog day edit moves end date")
            await page.locator('[data-testid="dd-action-back"]').click()
            await page.locator('[data-testid="sheet-close"]').click()

            # Sales calendar is scoped to own sessions.
            await login(page, *creds["sales"])
            await page.goto(f"{BASE_URL}/app/demos", wait_until="domcontentloaded", timeout=30000)
            await page.locator('[data-testid="demo-tab-calendar"]').click()
            await page.locator('[data-testid="demo-calendar"]').wait_for(timeout=10000)
            await go_to_month(page, TARGET_MONTH)
            await page.wait_for_timeout(600)
            check(await page.locator(f'[data-testid="cal-entry-{fixture["number"]}-2026-09-20"]').count() == 1, "Sales calendar shows Rohan's assigned session")

            # Telecaller has full calendar visibility but read-only detail.
            await login(page, *creds["telecaller"])
            await page.goto(f"{BASE_URL}/app/demos", wait_until="domcontentloaded", timeout=30000)
            check(await page.locator('[data-testid="new-demo-btn"]').count() == 0, "Telecaller cannot schedule from page header")
            await page.locator('[data-testid="demo-tab-calendar"]').click()
            await page.locator('[data-testid="demo-calendar"]').wait_for(timeout=10000)
            await go_to_month(page, TARGET_MONTH)
            await page.wait_for_timeout(600)
            tele_entry = page.locator(f'[data-testid="cal-entry-{fixture["number"]}-2026-09-20"]')
            await tele_entry.click()
            await page.locator('[data-testid="dd-tab-overview"]').wait_for(timeout=10000)
            check(
                await page.locator('[data-testid="dd-confirm"], [data-testid="dd-reschedule"], [data-testid="dd-complete"]').count() == 0,
                "Telecaller calendar entry opens read-only detail without action buttons",
            )

            error_elements = page.locator('.error, [class*="error"], [id*="error"]')
            print(f"INFO: specific error selector count={await error_elements.count()}")
            await page.screenshot(path=str(OUTPUT / "calendar_telecaller.jpeg"), quality=40, full_page=False)
        except Exception as exc:
            print(f"FAIL: Unhandled UI test error: {exc}")
            failures.append(f"Unhandled UI test error: {exc}")
        finally:
            await browser.close()
            cleanup()

    print(f"CONSOLE_ERRORS={console_errors}")
    print(f"FAILED_5XX_API={failed_api}")
    if console_errors:
        failures.append(f"Console errors: {console_errors}")
    if failed_api:
        failures.append(f"5xx API responses: {failed_api}")
    if failures:
        raise AssertionError("UI failures: " + " | ".join(failures))
    print("PASS: All iteration 6 UI checks passed")


if __name__ == "__main__":
    asyncio.run(run())
