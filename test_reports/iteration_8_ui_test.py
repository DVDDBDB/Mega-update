"""Standalone Playwright regression flow for iteration 8 service-module UI verification."""
import asyncio

from dotenv import dotenv_values
from playwright.async_api import async_playwright

BASE_URL = (dotenv_values("/app/frontend/.env").get("REACT_APP_BACKEND_URL") or "").rstrip("/")


async def login(page, email, password):
    await page.goto(f"{BASE_URL}/login")
    await page.locator('[data-testid="login-email"]').fill(email)
    await page.locator('[data-testid="login-password"]').fill(password)
    await page.locator('[data-testid="login-submit"]').click()
    await page.wait_for_url("**/app/dashboard", timeout=15000)


async def run_test(page):
    await page.set_viewport_size({"width": 1920, "height": 1080})
    try:
        await login(page, "service@megatronixvision.com", "Staff@123")
        await page.get_by_text("Logout", exact=True).wait_for(timeout=10000)
        assert await page.locator('a[href="/app/repairs"]').count() == 1
        assert await page.locator('a[href="/app/processing"]').count() == 1
        await page.locator('[data-testid="sidebar-logout"]').click()

        await login(page, "rohan.sales@megatronixvision.com", "Staff@123")
        await page.get_by_text("Logout", exact=True).wait_for(timeout=10000)
        assert await page.locator('a[href="/app/repairs"]').count() == 1
        assert await page.locator('a[href="/app/processing"]').count() == 0
        await page.locator('[data-testid="sidebar-logout"]').click()

        await login(page, "nikhil.tele@megatronixvision.com", "Staff@123")
        await page.get_by_text("Logout", exact=True).wait_for(timeout=10000)
        assert await page.locator('a[href="/app/repairs"]').count() == 0
        assert await page.locator('a[href="/app/processing"]').count() == 0
        await page.locator('[data-testid="sidebar-logout"]').click()

        await login(page, "ai.jaineel@gmail.com", "Admin@123")
        await page.goto(f"{BASE_URL}/app/processing")
        await page.get_by_role("heading", name="Data Processing", exact=True).wait_for(timeout=10000)
        await page.locator('[data-testid="proc-tab-dashboard"]').click()
        await page.locator('[data-testid="processing-dashboard"]').wait_for(timeout=15000)
        for testid in ("pdash-engineers", "pdash-types", "pdash-projects", "pdash-trend",
                       "pdash-delayed", "pdash-benchmarks", "pdash-ai"):
            assert await page.locator(f'[data-testid="{testid}"]').count() == 1
        print("PASS: role navigation and processing dashboard UI")
    except Exception as exc:
        print(f"FAIL: iteration 8 UI regression: {exc}")
        raise


async def main():
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(headless=True)
        page = await browser.new_page()
        await run_test(page)
        await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
