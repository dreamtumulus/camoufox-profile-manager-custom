"""The Copy code listener on a page laid out like the real callback page.

The real button has an aria-hidden icon glyph before its label, so its
textContent is not exactly "Copy code". That is the page shape the first real
onboarding run missed.

uv run pytest -m browser tests/browser/test_rpa_copy_button.py
"""

import pytest
from camoufox.pkgman import launch_path
from playwright.async_api import async_playwright

from camoufox_pm.core.rpa_onboarding import watch

PAGE = """<!doctype html><html><body>
<button type="button"><span aria-hidden="true">&#xe056;</span><span>Copy code</span></button>
</body></html>"""


@pytest.mark.browser
@pytest.mark.asyncio
async def test_a_press_beside_the_icon_is_counted():
    async with async_playwright() as playwright:
        browser = await playwright.firefox.launch(executable_path=launch_path(), headless=True)
        try:
            page = await browser.new_page()
            await page.set_content(PAGE)
            await page.evaluate(watch.LISTEN)
            await page.click("button span[aria-hidden=true]")
            assert await page.evaluate(watch.COPIED) is True
            await page.evaluate(watch.TAKEN)
            await page.click("button span:last-child")
            assert await page.evaluate(watch.COPIED) is True
        finally:
            await browser.close()
