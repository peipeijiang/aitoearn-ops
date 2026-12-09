import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from playwright.async_api import async_playwright

from app.auth_viewer import ViewerBrowser

CONSENT = """
<!doctype html>
<html><body>
  <main>
    <h1>aitoearn 希望访问你的 TikTok 账号</h1>
    <button id="go" onclick="window.__clicked = true">继续</button>
  </main>
</body></html>
"""


def _browser_for(page) -> ViewerBrowser:
    """A ViewerBrowser wired to one page, without launching a real profile."""
    viewer = ViewerBrowser()
    viewer.context = SimpleNamespace(pages=[page])
    return viewer


def test_consent_wording_and_continue_are_handled():
    async def scenario():
        async with async_playwright() as p:
            launch = {} if Path(p.chromium.executable_path).exists() else {'channel': 'chrome'}
            browser = await p.chromium.launch(headless=True, **launch)
            page = await (await browser.new_context(viewport={'width': 1024, 'height': 768})).new_page()
            await page.set_content(CONSENT)
            viewer = _browser_for(page)

            # "希望访问你的" is the wording TikTok's Chinese consent screen uses.
            state = await viewer.inspect_auth_state()
            assert state['state'] == 'authorize', state

            # The authorize action must find the "继续" CTA, which the label
            # lists only covered through a lower-priority selector before.
            result = await viewer.input({'type': 'authorize'})
            assert result['hit'] == '授权按钮'
            assert await page.evaluate('window.__clicked === true')

            # A manual click reports the element it landed on.
            await page.set_content(CONSENT)
            hit = await viewer.input({'type': 'click', 'x': 512, 'y': 40})
            assert 'h1' in hit['hit'] or 'main' in hit['hit'], hit
            await browser.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ('html', 'state', 'url'),
    [
        pytest.param(
            '<p>2-step verification</p><button>Authorize</button>',
            'authorize',
            'https://www.tiktok.com/v2/auth/authorize',
            id='stale-verification',
        ),
        pytest.param(
            '<p>2-step verification</p><button>Authorize</button>',
            'needs_human',
            None,
            id='verification-outside-oauth',
        ),
        pytest.param(
            '<button>Authorize AiToEarn</button>',
            'authorize',
            None,
            id='consent-button-with-app-name',
        ),
        pytest.param(
            '<h1>AiToEarn wants to access your account</h1>'
            '<input autocomplete="one-time-code" hidden>'
            '<input autocomplete="one-time-code"><button>Authorize</button>',
            'needs_human',
            None,
            id='active-verification-code-after-hidden-duplicate',
        ),
        pytest.param(
            '<h1>AiToEarn wants to access your account</h1>'
            '<div class="captcha_verify_container" hidden></div>'
            '<div class="captcha_verify_container">Challenge</div><button>Authorize</button>',
            'needs_human',
            None,
            id='active-captcha-after-hidden-duplicate',
        ),
        pytest.param(
            '<input name="username"><input type="password" style="height:25px">'
            '<div role="alert">Internal server error. Please try again later. Request ID: private-details</div>',
            'provider_error',
            None,
            id='provider-error-after-submit',
        ),
    ],
)
def test_authorization_state_from_visible_controls(html, state, url):
    async def scenario():
        async with async_playwright() as p:
            launch = {} if Path(p.chromium.executable_path).exists() else {'channel': 'chrome'}
            browser = await p.chromium.launch(headless=True, **launch)
            page = await browser.new_page()
            if url:
                await page.route(url, lambda route: route.fulfill(content_type='text/html', body=html))
                await page.goto(url)
            else:
                await page.set_content(html)
            result = await _browser_for(page).inspect_auth_state(check_code_challenge=True)
            assert result['state'] == state
            if state == 'provider_error':
                assert result['reason'] == 'TikTok 登录服务返回错误，请打开画面查看，稍后重试'
            await browser.close()

    asyncio.run(scenario())


def test_viewer_starts_while_deferred_login_assets_are_loading(monkeypatch):
    monkeypatch.setenv('OPS_BROWSER_EGRESS', 'off')

    async def scenario():
        script_requested = asyncio.Event()
        release_script = asyncio.Event()
        viewer = ViewerBrowser()

        async def launch(_profile):
            browser = await viewer.playwright.chromium.launch(
                headless=True,
                **({} if Path(viewer.playwright.chromium.executable_path).exists() else {'channel': 'chrome'}),
            )

            async def new_context(**options):
                context = await browser.new_context(**options)

                async def route_page(route):
                    if route.request.url.endswith('/deferred.js'):
                        script_requested.set()
                        await release_script.wait()
                        await route.fulfill(content_type='text/javascript', body='window.deferredLoaded = true')
                    else:
                        await route.fulfill(content_type='text/html', body='''
                            <input type="password" value="synthetic-password">
                            <script defer src="/deferred.js"></script>
                        ''')

                await context.route('https://auth.example/**', route_page)
                return context

            return SimpleNamespace(version=browser.version, close=browser.close, new_context=new_context)

        monkeypatch.setattr(viewer, '_launch_browser', launch)
        try:
            await asyncio.wait_for(viewer.start('https://auth.example/?state=synthetic-ticket'), timeout=8)
            await asyncio.wait_for(script_requested.wait(), timeout=3)
            assert await viewer.page().locator('input').is_visible()
            assert not await viewer.page().evaluate('Boolean(window.deferredLoaded)')
            assert await viewer.input({'type': 'click', 'x': 30, 'y': 14}) == {'hit': 'input'}
        finally:
            release_script.set()
            await viewer.close()

    asyncio.run(scenario())
