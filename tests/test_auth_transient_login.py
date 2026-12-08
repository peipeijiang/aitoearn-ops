import asyncio
from pathlib import Path
from types import SimpleNamespace

from playwright.async_api import async_playwright

from app.auth_viewer import ViewerBrowser

# What TikTok actually renders after rejecting a login POST: the filled form,
# a Continue-less page, and this banner under the password field.
REJECTED = """
<!doctype html>
<html><body>
  <main>
    <h1>Log in</h1>
    <form>
      <input name="username" value="klhtcdxdyxgh" readonly>
      <input name="password" type="password" value="secret" readonly>
      <p class="error">Internal server error. Please try again later.</p>
      <a href="/forgot">Forgot password?</a>
      <button type="button">Log in</button>
    </form>
  </main>
</body></html>
"""

CLEAN_FORM = """
<!doctype html>
<html><body>
  <main>
    <h1>Log in</h1>
    <form>
      <input name="username">
      <input name="password" type="password">
      <a href="/forgot">Forgot password?</a>
      <button type="button">Log in</button>
    </form>
  </main>
</body></html>
"""


def _browser_for(page) -> ViewerBrowser:
    viewer = ViewerBrowser()
    viewer.context = SimpleNamespace(pages=[page])
    return viewer


def test_risk_engine_rejection_is_transient_not_a_human_task():
    async def scenario():
        async with async_playwright() as p:
            launch = {} if Path(p.chromium.executable_path).exists() else {'channel': 'chrome'}
            browser = await p.chromium.launch(headless=True, **launch)
            page = await (await browser.new_context(viewport={'width': 1024, 'height': 768})).new_page()

            await page.set_content(REJECTED)
            state = await _browser_for(page).inspect_auth_state()
            assert state['state'] == 'transient', state
            assert '风控' in state['reason']

            # A pristine form with the same anchors must still read as the
            # login form, so the retry path cannot swallow every login page.
            await page.set_content(CLEAN_FORM)
            state = await _browser_for(page).inspect_auth_state()
            assert state['state'] == 'login_form', state
            await browser.close()

    asyncio.run(scenario())
