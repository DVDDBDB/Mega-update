"""Iteration 7 focused Playwright re-verification for calendar/date fixes."""
import asyncio
import re
from pathlib import Path

import requests
from dotenv import dotenv_values
from playwright.async_api import async_playwright
from pymongo import MongoClient

BASE_URL = dotenv_values("/app/frontend/.env")["REACT_APP_BACKEND_URL"].rstrip("/")
BACKEND_ENV = dotenv_values("/app/backend/.env")
OUTPUT = Path("/app/test_reports/iteration_7_ui")
OUTPUT.mkdir(parents=True, exist_ok=True)
MARKER = "TEST_QA_ITERATION_7"
TARGET_MONTH = "October 2026"


def credentials():
    text = Path("/app/memory/test_credentials.md").read_text(encoding="utf-8")
    result = {}
    for role, email, password in re.findall(
        r"\|\s*(Admin|Sales)\s*\|\s*([^|\s]+)\s*\|\s*([^|\s]+)\s*\|", text
    ):
        result.setdefault(role.lower(), (email, password))
    if not {"admin", "sales"}.issubset(result):
        raise RuntimeError("Required credentials are absent")
    return result


def db_handle():
    client = MongoClient(BACKEND_ENV["MONGO_URL"])
    return client, client[BACKEND_ENV["DB_NAME"]]


def cleanup():
    client, db = db_handle()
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
        print(f"PASS: Cleanup removed {numbers}")


def api_context(creds):
    session = requests.Session()
    login = session.post(
        f"{BASE_URL}/api/auth/login",
        json={"email": creds["admin"][0], "password": creds["admin"][1]},
        timeout=30,
    )
    assert login.status_code == 200, login.text
    token = login.json()["token"]
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    staff = session.get(f"{BASE_URL}/api/staff/assignable", headers=headers, timeout=30)
    assert staff.status_code == 200, staff.text
    rohan = next(row for row in staff.json() if row["name"] == "Rohan Mehta")
    return session, headers, rohan


def create_fixture(session, headers, rohan, suffix, start, end):
    payload = {
        "kind": "Demo",
        "customer_name": f"{MARKER}_{suffix}",
        "company_name": "QA Date Sync Co",
        "contact_person": "QA Fixture",
        "contact_email": "",
        "mode": "On-site",
        "location": "QA Venue",
        "proposed_start": start,
        "proposed_end": end,
        "days": 3,
        "travel_start": start,
        "travel_end": end,
        "assigned_to_ids": [rohan["id"]],
        "agenda": f"{MARKER}_{suffix}",
        "notify_customer": False,
    }
    response = session.post(f"{BASE_URL}/api/demos", headers=headers, json=payload, timeout=30)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["travel_start"] == start and body["travel_end"] == end
    return body


async def login(page, email, password):
    try:
        await page.goto(f"{BASE_URL}/login", wait_until="domcontentloaded", timeout=30000)
        await page.evaluate("localStorage.clear()")
        await page.reload(wait_until="domcontentloaded")
        await page.locator('[data-testid="login-email"]').fill(email)
        await page.locator('[data-testid="login-password"]').fill(password)
        await page.locator('[data-testid="login-submit"]').click()
        await page.wait_for_url("**/app/dashboard", timeout=20000)
        print("PASS: Admin login")
    except Exception as exc:
        print(f"FAIL: Admin login: {exc}")
        raise


async def set_date(locator, value):
    await locator.fill(value)
    await locator.dispatch_event("change")
    await page_wait(locator)


async def page_wait(locator):
    await locator.page.wait_for_timeout(80)


async def select_option(page, trigger_id, name):
    await page.locator(f'[data-testid="{trigger_id}"]').click()
    await page.wait_for_timeout(200)
    await page.get_by_role("option", name=name, exact=True).click(force=True)
    await page.wait_for_timeout(100)


async def select_first_customer(page):
    await page.locator('[data-testid="df-customer"]').click()
    await page.wait_for_timeout(200)
    option = page.get_by_role("option").first
    await option.wait_for(timeout=10000)
    await option.click(force=True)


async def go_to_month(page, target):
    import datetime
    for _ in range(36):
        current = (await page.locator('[data-testid="cal-month"]').inner_text()).strip()
        if current == target:
            return
        current_date = datetime.datetime.strptime(current, "%B %Y")
        target_date = datetime.datetime.strptime(target, "%B %Y")
        control = "cal-next" if current_date < target_date else "cal-prev"
        await page.locator(f'[data-testid="{control}"]').click()
        await page.wait_for_timeout(250)
    raise AssertionError(f"Could not navigate calendar to {target}")


async def run():
    cleanup()
    creds = credentials()
    session, headers, rohan = api_context(creds)
    first = create_fixture(session, headers, rohan, "PRIMARY", "2026-10-10", "2026-10-12")
    second = create_fixture(session, headers, rohan, "CLASH", "2026-10-11", "2026-10-13")
    failures = []
    console_errors = []
    failed_api = []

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
            await page.goto(f"{BASE_URL}/app/demos", wait_until="domcontentloaded", timeout=30000)
            await page.locator('[data-testid="new-demo-btn"]').wait_for(timeout=15000)

            # FIX 3: non-travel modes clear manually edited travel and submit empty values.
            await page.locator('[data-testid="new-demo-btn"]').click()
            start = page.locator('[data-testid="df-start"]')
            end = page.locator('[data-testid="df-end"]')
            days = page.locator('[data-testid="df-days"]')
            travel_start = page.locator('[data-testid="df-travel-start"]')
            travel_end = page.locator('[data-testid="df-travel-end"]')
            await start.wait_for(timeout=10000)
            await set_date(start, "2026-11-10")
            await set_date(end, "2026-11-13")
            check(await days.input_value() == "4", "Schedule dates calculate inclusive four-day duration")
            await days.fill("2")
            await days.dispatch_event("change")
            await page.wait_for_timeout(80)
            check(await end.input_value() == "2026-11-11", "Schedule duration change updates end date")
            await set_date(travel_start, "2026-11-09")
            await set_date(travel_end, "2026-11-14")
            await select_option(page, "df-mode", "Online")
            check(await travel_start.input_value() == "" and await travel_end.input_value() == "", "Online clears both manually edited travel dates")
            await select_first_customer(page)
            await page.locator('[data-testid="df-agenda"]').fill(f"{MARKER}_ONLINE_UI")
            async with page.expect_request(lambda r: r.method == "POST" and r.url.endswith("/api/demos"), timeout=20000) as request_info:
                async with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/api/demos"), timeout=20000) as response_info:
                    await page.locator('[data-testid="df-save"]').click()
            submitted_request = await request_info.value
            submitted_payload = submitted_request.post_data_json
            created_response = await response_info.value
            created_online = await created_response.json()
            check(created_response.status == 200, "Online schedule saves successfully")
            check(submitted_payload.get("travel_start") == "" and submitted_payload.get("travel_end") == "", "Online submitted payload has empty travel dates")
            saved_online = session.get(f"{BASE_URL}/api/demos/{created_online['id']}", headers=headers, timeout=30).json()
            check(saved_online["mode"] == "Online" and saved_online["travel_start"] == "" and saved_online["travel_end"] == "", "Saved Online record keeps travel dates empty")

            # Reopen to verify At our office clears and submits empty travel.
            await page.locator('[data-testid="new-demo-btn"]').click()
            start = page.locator('[data-testid="df-start"]')
            end = page.locator('[data-testid="df-end"]')
            travel_start = page.locator('[data-testid="df-travel-start"]')
            travel_end = page.locator('[data-testid="df-travel-end"]')
            await start.wait_for(timeout=10000)
            await set_date(start, "2026-11-20")
            await set_date(end, "2026-11-22")
            await set_date(travel_start, "2026-11-19")
            await set_date(travel_end, "2026-11-23")
            await select_option(page, "df-mode", "At our office")
            check(await travel_start.input_value() == "" and await travel_end.input_value() == "", "At our office clears both manually edited travel dates")
            await select_first_customer(page)
            await page.locator('[data-testid="df-agenda"]').fill(f"{MARKER}_OFFICE_UI")
            async with page.expect_request(lambda r: r.method == "POST" and r.url.endswith("/api/demos"), timeout=20000) as office_request_info:
                async with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith("/api/demos"), timeout=20000) as office_response_info:
                    await page.locator('[data-testid="df-save"]').click()
            office_payload = (await office_request_info.value).post_data_json
            office_response = await office_response_info.value
            created_office = await office_response.json()
            check(office_response.status == 200 and office_payload.get("travel_start") == "" and office_payload.get("travel_end") == "", "At our office submitted payload has empty travel dates")
            saved_office = session.get(f"{BASE_URL}/api/demos/{created_office['id']}", headers=headers, timeout=30).json()
            check(saved_office["mode"] == "At our office" and saved_office["travel_start"] == "" and saved_office["travel_end"] == "", "Saved At our office record keeps travel dates empty")

            # A later switch back to On-site must restore automatic mirroring without a reset click.
            await page.locator('[data-testid="new-demo-btn"]').click()
            start = page.locator('[data-testid="df-start"]')
            end = page.locator('[data-testid="df-end"]')
            travel_start = page.locator('[data-testid="df-travel-start"]')
            travel_end = page.locator('[data-testid="df-travel-end"]')
            await start.wait_for(timeout=10000)
            await set_date(start, "2026-11-25")
            await set_date(end, "2026-11-27")
            await set_date(travel_start, "2026-11-24")
            await set_date(travel_end, "2026-11-28")
            await select_option(page, "df-mode", "Online")
            await select_option(page, "df-mode", "On-site")
            check(await travel_start.input_value() == "2026-11-25" and await travel_end.input_value() == "2026-11-27", "Switching back to On-site automatically mirrors the visit dates")
            await page.locator('[data-testid="df-cancel"]').click()

            # Calendar light regression: render, navigation, and same-person clash banner.
            await page.locator('[data-testid="demo-tab-calendar"]').click()
            await page.locator('[data-testid="demo-calendar"]').wait_for(timeout=10000)
            initial_month = (await page.locator('[data-testid="cal-month"]').inner_text()).strip()
            await page.locator('[data-testid="cal-next"]').click()
            await page.wait_for_timeout(300)
            check((await page.locator('[data-testid="cal-month"]').inner_text()).strip() != initial_month, "Calendar next navigation changes month")
            await page.locator('[data-testid="cal-prev"]').click()
            await go_to_month(page, TARGET_MONTH)
            banner = page.locator('[data-testid="cal-clash-banner"]')
            await banner.wait_for(timeout=10000)
            banner_text = " ".join((await banner.inner_text()).split())
            check(first["number"] in banner_text and second["number"] in banner_text and "Rohan Mehta" in banner_text, "Calendar clash banner names both overlapping bookings and Rohan")

            # FIX 4 confirm: auto travel follows, manual travel stops, reopened dialog saves mirrored range.
            await page.locator('[data-testid="demo-tab-list"]').click()
            await page.locator(f'[data-testid="demo-row-{first["number"]}"]').click()
            await page.locator('[data-testid="dd-confirm"]').wait_for(timeout=10000)
            await page.locator('[data-testid="dd-confirm"]').click()
            dd_start = page.locator('[data-testid="dd-start"]')
            dd_end = page.locator('[data-testid="dd-end"]')
            dd_days = page.locator('[data-testid="dd-days"]')
            dd_ts = page.locator('[data-testid="dd-travel-start"]')
            dd_te = page.locator('[data-testid="dd-travel-end"]')
            await set_date(dd_end, "2026-10-14")
            check(await dd_days.input_value() == "5" and await dd_te.input_value() == "2026-10-14", "Confirm end-date change updates days and auto travel end")
            await set_date(dd_te, "2026-10-16")
            await dd_days.fill("2")
            await dd_days.dispatch_event("change")
            await page.wait_for_timeout(80)
            check(await dd_end.input_value() == "2026-10-11" and await dd_te.input_value() == "2026-10-16", "Hand-typed Confirm travel date stops travel mirroring for that dialog")
            await page.locator('[data-testid="dd-action-back"]').click()

            await page.locator('[data-testid="dd-confirm"]').click()
            dd_start = page.locator('[data-testid="dd-start"]')
            dd_end = page.locator('[data-testid="dd-end"]')
            dd_days = page.locator('[data-testid="dd-days"]')
            dd_ts = page.locator('[data-testid="dd-travel-start"]')
            dd_te = page.locator('[data-testid="dd-travel-end"]')
            await set_date(dd_start, "2026-10-18")
            await dd_days.fill("3")
            await dd_days.dispatch_event("change")
            await page.wait_for_timeout(80)
            check(await dd_end.input_value() == "2026-10-20" and await dd_ts.input_value() == "2026-10-18" and await dd_te.input_value() == "2026-10-20", "Reopened Confirm dialog mirrors start/end/days into travel")
            async with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith(f"/api/demos/{first['id']}/confirm"), timeout=20000) as confirm_info:
                await page.locator('[data-testid="dd-action-save"]').click()
            confirm_response = await confirm_info.value
            check(confirm_response.status == 200, "Confirm save succeeds")
            await page.wait_for_timeout(500)
            saved_confirm = session.get(f"{BASE_URL}/api/demos/{first['id']}", headers=headers, timeout=30).json()
            check(saved_confirm["start_date"] == "2026-10-18" and saved_confirm["end_date"] == "2026-10-20" and saved_confirm["travel_start"] == "2026-10-18" and saved_confirm["travel_end"] == "2026-10-20", "Confirmed record persists mirrored visit and travel range")

            # FIX 4 reschedule: same auto/manual behavior and persisted mirrored range.
            await page.locator('[data-testid="dd-reschedule"]').click()
            dd_end = page.locator('[data-testid="dd-end"]')
            dd_days = page.locator('[data-testid="dd-days"]')
            dd_te = page.locator('[data-testid="dd-travel-end"]')
            await set_date(dd_end, "2026-10-23")
            check(await dd_days.input_value() == "6" and await dd_te.input_value() == "2026-10-23", "Reschedule end-date change updates days and auto travel end")
            await set_date(dd_te, "2026-10-25")
            await dd_days.fill("2")
            await dd_days.dispatch_event("change")
            await page.wait_for_timeout(80)
            check(await dd_end.input_value() == "2026-10-19" and await dd_te.input_value() == "2026-10-25", "Hand-typed Reschedule travel date stops travel mirroring for that dialog")
            await page.locator('[data-testid="dd-action-back"]').click()

            await page.locator('[data-testid="dd-reschedule"]').click()
            dd_start = page.locator('[data-testid="dd-start"]')
            dd_end = page.locator('[data-testid="dd-end"]')
            dd_days = page.locator('[data-testid="dd-days"]')
            dd_ts = page.locator('[data-testid="dd-travel-start"]')
            dd_te = page.locator('[data-testid="dd-travel-end"]')
            await set_date(dd_start, "2026-10-25")
            await dd_days.fill("2")
            await dd_days.dispatch_event("change")
            await page.wait_for_timeout(80)
            check(await dd_end.input_value() == "2026-10-26" and await dd_ts.input_value() == "2026-10-25" and await dd_te.input_value() == "2026-10-26", "Reopened Reschedule dialog mirrors start/end/days into travel")
            await page.locator('[data-testid="dd-reason"]').fill(f"{MARKER} date sync verification")
            async with page.expect_response(lambda r: r.request.method == "POST" and r.url.endswith(f"/api/demos/{first['id']}/reschedule"), timeout=20000) as reschedule_info:
                await page.locator('[data-testid="dd-action-save"]').click()
            reschedule_response = await reschedule_info.value
            check(reschedule_response.status == 200, "Reschedule save succeeds")
            await page.wait_for_timeout(500)
            saved_reschedule = session.get(f"{BASE_URL}/api/demos/{first['id']}", headers=headers, timeout=30).json()
            check(saved_reschedule["status"] == "Rescheduled" and saved_reschedule["start_date"] == "2026-10-25" and saved_reschedule["end_date"] == "2026-10-26" and saved_reschedule["travel_start"] == "2026-10-25" and saved_reschedule["travel_end"] == "2026-10-26", "Rescheduled record persists mirrored visit and travel range")

            error_elements = page.locator('.error, [class*="error"], [id*="error"]')
            print(f"INFO: specific error selector count={await error_elements.count()}")
        except Exception as exc:
            print(f"FAIL: Unhandled UI test error: {exc}")
            failures.append(f"Unhandled UI test error: {exc}")
            await page.screenshot(path=str(OUTPUT / "failure.jpeg"), quality=40, full_page=False)
        finally:
            await browser.close()
            cleanup()

    console_errors = [msg for msg in console_errors if "width(-1)" not in msg]
    print(f"CONSOLE_ERRORS={console_errors}")
    print(f"FAILED_5XX_API={failed_api}")
    if console_errors:
        failures.append(f"Console errors: {console_errors}")
    if failed_api:
        failures.append(f"5xx API responses: {failed_api}")
    if failures:
        raise AssertionError("UI failures: " + " | ".join(failures))
    print("PASS: All iteration 7 focused UI checks passed")


if __name__ == "__main__":
    asyncio.run(run())
