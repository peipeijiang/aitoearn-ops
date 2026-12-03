"""Ephemeral, in-memory browser environments for manual authorization."""
import asyncio
import logging
import os
import random
from urllib.parse import urlsplit

from .browser_profile import BrowserProfile, build_profile
from .egress import detect_egress
from .proxy_bridge import LocalProxyBridge, needs_local_bridge, parse_proxy_config

logger = logging.getLogger(__name__)

_CAPTCHA_SELECTORS = (
    'iframe[src*="captcha"]',
    'iframe[src*="verify"]',
    '#captcha-verify-image',
    '.captcha_verify_container',
    '[class*="captcha-verify"]',
    '[id*="captcha-verify"]',
    '[class*="secsdk-captcha"]',
    '[data-e2e="captcha"]',
)

_CAPTCHA_KEYWORDS = (
    'verify to continue',
    'drag the slider',
    'select 2 objects',
    '2-step verification',
    'two-step verification',
    'security verification',
    'puzzle',
    '验证码',
    '滑块',
    '安全验证',
    '双重验证',
    '请完成验证',
)

_POST_SUBMIT_CODE_KEYWORDS = (
    'enter 6-digit code',
    'verification code',
    'enter code sent to',
)

_ERROR_KEYWORDS = (
    'incorrect account or password',
    'wrong password',
    'maximum number of attempts',
    'too many attempts',
    'account suspended',
    'couldn\'t find your account',
    '账号或密码错误',
    '密码错误',
    '尝试次数过多',
    '无法找到该账号',
)


class ViewerBrowser:
    def __init__(self):
        self.playwright = self.browser = self.context = None
        self.profile: BrowserProfile | None = None
        self._proxy_bridge: LocalProxyBridge | None = None

    def _resolve_proxy(self, proxy: dict[str, str] | None) -> dict[str, str] | None:
        """Normalize a task proxy or the unified proxy into one shape.

        Task proxies come from a sheet row or the manual form; the unified
        proxy comes from the environment.  Egress detection needs the same
        host/port/credentials for all of them.
        """
        if proxy is not None:
            if proxy.get('scheme') and proxy.get('host') and proxy.get('port'):
                return dict(proxy)
            return parse_proxy_config(
                proxy.get('server', ''),
                proxy.get('username', ''),
                proxy.get('password', ''),
                proxy.get('domain_pattern', ''),
            )
        proxy_server = os.getenv('OPS_AUTH_PROXY_SERVER', '').strip()
        if not proxy_server:
            return None
        parsed = urlsplit(proxy_server)
        if (parsed.scheme not in {'http', 'https', 'socks5'} or not parsed.hostname or
            parsed.username is not None or parsed.password is not None or
            parsed.path not in {'', '/'} or parsed.query or parsed.fragment):
            raise ValueError('invalid authorization proxy configuration')
        try:
            port = parsed.port
        except ValueError as exc:
            raise ValueError('invalid authorization proxy configuration') from exc
        if port is None:
            raise ValueError('invalid authorization proxy configuration')
        username = os.getenv('OPS_AUTH_PROXY_USERNAME', '')
        password = os.getenv('OPS_AUTH_PROXY_PASSWORD', '')
        return {
            'scheme': parsed.scheme,
            'host': parsed.hostname,
            'port': str(port),
            'server': proxy_server,
            'username': username,
            'password': password,
            'domain_pattern': '',
        }

    async def start(self, url: str, proxy: dict[str, str] | None = None):
        if urlsplit(url).scheme != 'https' or not urlsplit(url).hostname:
            raise ValueError('invalid authorization destination')
        proxy_spec = self._resolve_proxy(proxy)
        # The browser's timezone and language must agree with the exit IP.
        # Detection covers the unified proxy, a sheet row, and a manually
        # entered proxy because all three are normalized above.
        egress = None
        egress_mode = os.getenv('OPS_BROWSER_EGRESS', 'auto').strip().lower()
        if egress_mode not in {'off', '0', 'false', 'manual'}:
            try:
                egress = await detect_egress(proxy_spec)
            except Exception:  # noqa: BLE001 - never block authorization on a probe
                logger.debug('egress detection failed', exc_info=True)
        from playwright.async_api import async_playwright
        self.playwright = await async_playwright().start()
        # Launch arguments do not depend on the exact Chrome build, so a
        # provisional profile is enough here; the real version is read back
        # from the browser below and used for UA / Client Hints.
        launch_profile = build_profile('', egress=egress)
        self.browser = await self._launch_browser(launch_profile)
        self.profile = build_profile(self._browser_version(), egress=egress)
        context_options = self.profile.context_options()
        if proxy_spec is not None:
            if needs_local_bridge(proxy_spec):
                self._proxy_bridge = LocalProxyBridge(proxy_spec)
                local_url = await self._proxy_bridge.start()
                context_options['proxy'] = {'server': local_url}
            else:
                pw_proxy = {'server': proxy_spec['server']}
                if proxy_spec.get('username') or proxy_spec.get('password'):
                    pw_proxy.update(
                        username=proxy_spec.get('username', ''),
                        password=proxy_spec.get('password', ''),
                    )
                context_options['proxy'] = pw_proxy
        self.context = await self.browser.new_context(**context_options)
        add_init_script = getattr(self.context, 'add_init_script', None)
        if add_init_script is not None:
            await add_init_script(self.profile.init_script)
        page = await self.context.new_page()
        await self._apply_profile(page, self.profile)
        await page.goto(url, wait_until='domcontentloaded', timeout=30000)

    async def _launch_browser(self, profile: BrowserProfile):
        options = {'headless': True, 'args': profile.launch_args()}
        executable = (os.getenv('OPS_BROWSER_EXECUTABLE_PATH') or '').strip()
        if executable:
            # Local development can point at an already installed Chrome
            # build instead of downloading Playwright's pinned revision.
            return await self.playwright.chromium.launch(executable_path=executable, **options)
        try:
            # The full Chromium build (new headless) exposes the same surface
            # as a desktop browser.  headless_shell, the default target, is
            # missing APIs and is easier to fingerprint.
            return await self.playwright.chromium.launch(channel='chromium', **options)
        except Exception:
            logger.info('full chromium channel unavailable; using the default headless build')
            return await self.playwright.chromium.launch(**options)

    def _browser_version(self) -> str:
        try:
            return str(self.browser.version or '')
        except Exception:
            return ''

    async def _apply_profile(self, page, profile: BrowserProfile) -> None:
        """Let Chromium generate UA-CH headers itself when CDP is available."""
        new_cdp_session = getattr(self.context, 'new_cdp_session', None)
        if new_cdp_session is None:
            return
        try:
            session = await new_cdp_session(page)
            await session.send('Emulation.setUserAgentOverride', profile.cdp_metadata())
        except Exception:
            logger.debug('CDP user-agent override unavailable')

    def page(self):
        return self.context.pages[-1]

    async def _find_real_password_input(self, page, timeout: int = 500):
        selectors = (
            'input[type="password"]:not([tabindex="-1"]):not([class*="PasskeyHack"])',
            'input[name="password"]:not([tabindex="-1"])',
        )
        for selector in selectors:
            try:
                loc = page.locator(selector)
                count = await loc.count()
                for idx in range(min(count, 5)):
                    cand = loc.nth(idx)
                    if not await cand.is_visible(timeout=timeout):
                        continue
                    box = await cand.bounding_box()
                    if box and box.get('width', 0) >= 40 and box.get('height', 0) >= 20:
                        return cand
            except Exception:
                continue
        return None

    async def inspect_auth_state(self, *, check_code_challenge: bool = False) -> dict[str, str]:
        page = self.page()
        url = (page.url or '').lower()
        for selector in _CAPTCHA_SELECTORS:
            try:
                if await page.locator(selector).first.is_visible(timeout=200):
                    return {'state': 'needs_human', 'reason': '检测到验证码或安全验证，请打开画面手动完成'}
            except Exception:
                continue
        try:
            body_text = (await page.inner_text('body', timeout=1500) or '')[:3000]
        except Exception:
            body_text = ''
        lowered = body_text.lower()
        if any(keyword in lowered for keyword in _CAPTCHA_KEYWORDS):
            return {'state': 'needs_human', 'reason': '检测到验证码或二次验证，请打开画面手动完成'}
        if check_code_challenge and any(keyword in lowered for keyword in _POST_SUBMIT_CODE_KEYWORDS):
            return {'state': 'needs_human', 'reason': '需要输入邮箱或短信验证码，请打开画面手动完成'}
        if any(keyword in lowered for keyword in _ERROR_KEYWORDS):
            return {'state': 'needs_human', 'reason': '登录提示异常（账号、密码或频控），请打开画面处理'}
        has_password_input = (await self._find_real_password_input(page, timeout=200)) is not None
        if not has_password_input:
            for label in ('Authorize', 'Allow', '授权', '继续授权'):
                try:
                    btn = page.get_by_role('button', name=label).first
                    if await btn.is_visible(timeout=200):
                        return {'state': 'authorize', 'reason': '已进入授权确认页'}
                except Exception:
                    continue
            if 'tiktok.com' not in url and ('relay' in url or 'callback' in url or 'aitoearn' in url):
                return {'state': 'syncing', 'reason': '授权页面已跳转，正在同步状态…'}
        return {'state': 'login_form', 'reason': ''}

    async def _click_first_visible(self, page, selectors: tuple[str, ...], timeout: int = 800) -> bool:
        for selector in selectors:
            try:
                loc = page.locator(selector).first
                if await loc.is_visible(timeout=timeout):
                    await loc.click(timeout=2500)
                    return True
            except Exception:
                continue
        return False

    async def _find_first_visible(self, page, selectors: tuple[str, ...], timeout: int = 600):
        for selector in selectors:
            try:
                loc = page.locator(selector).first
                if await loc.is_visible(timeout=timeout):
                    return loc
            except Exception:
                continue
        return None

    async def _type_like_human(self, loc, text: str) -> None:
        """Clear and type with per-key delays instead of setting .value at once."""
        await loc.click(timeout=4000)
        await loc.fill('', timeout=4000)
        await loc.press_sequentially(text, delay=random.randint(35, 95))

    async def _human_click_first_visible(self, page, selectors: tuple[str, ...], timeout: int = 800) -> bool:
        loc = await self._find_first_visible(page, selectors, timeout=timeout)
        if loc is None:
            return False
        try:
            box = await loc.bounding_box()
            if box and box.get('width') and box.get('height'):
                x = box['x'] + box['width'] * random.uniform(0.3, 0.7)
                y = box['y'] + box['height'] * random.uniform(0.35, 0.65)
                await page.mouse.move(
                    max(0.0, x - random.uniform(20, 70)),
                    max(0.0, y - random.uniform(10, 40)),
                    steps=random.randint(4, 9),
                )
                await asyncio.sleep(random.uniform(0.04, 0.12))
                await page.mouse.move(x, y, steps=random.randint(4, 9))
                await asyncio.sleep(random.uniform(0.05, 0.14))
                await page.mouse.click(x, y)
                return True
            await loc.click(timeout=2500)
            return True
        except Exception:
            return False

    async def attempt_auto_login(self, login: str, password: str) -> dict[str, str]:
        """Fill credentials on TikTok login page; never solve/bypass CAPTCHA."""
        page = self.page()
        try:
            # Wait briefly for initial redirect / SPA hydration and navigate to email/username password form.
            for _ in range(10):
                state = await self.inspect_auth_state()
                if state['state'] in {'needs_human', 'syncing'}:
                    return state
                if state['state'] == 'authorize':
                    await self._click_first_visible(page, (
                        'button:has-text("Authorize")',
                        'button:has-text("Allow")',
                        'button:has-text("授权")',
                    ))
                    await asyncio.sleep(2.0)
                    after = await self.inspect_auth_state()
                    if after['state'] == 'syncing':
                        return after
                    return {'state': 'needs_human', 'reason': '已进入授权确认页，请打开画面完成确认'}
                pwd = await self._find_real_password_input(page, timeout=250)
                if pwd is not None:
                    break
                # Navigate TikTok's multi-step login chooser if shown.
                clicked = await self._click_first_visible(page, (
                    'a[href*="login/phone-or-email/email"]',
                    'text=/Log in with email or username/i',
                    'text=/使用邮箱或用户名登录/',
                    'text=/Use phone \\/ email \\/ username/i',
                    'text=/Phone \\/ Email \\/ Username/i',
                    'text=/使用手机号.*邮箱.*用户名/',
                    'text=/Log in with password/i',
                    'text=/使用密码登录/',
                ), timeout=500)
                await asyncio.sleep(1.2 if clicked else 0.8)

            # Ensure email/username tab if password input still not visible.
            pwd_input = await self._find_real_password_input(page, timeout=500)
            if pwd_input is None:
                await self._click_first_visible(page, (
                    'a[href*="login/phone-or-email/email"]',
                    'text=/Log in with email or username/i',
                    'text=/使用邮箱或用户名登录/',
                    'text=/Log in with password/i',
                    'text=/使用密码登录/',
                ), timeout=800)
                await asyncio.sleep(1.0)
                pwd_input = await self._find_real_password_input(page, timeout=800)

            user_input = await self._find_first_visible(page, (
                'input[name="username"]',
                'input[placeholder*="Email" i]',
                'input[placeholder*="username" i]',
                'input[placeholder*="邮箱"]',
                'input[placeholder*="用户名"]',
                'input[type="email"]',
                'input[autocomplete="username"]',
                'input[type="text"]:not([name="mobile"])',
            ), timeout=800)

            if user_input is None or pwd_input is None:
                state = await self.inspect_auth_state()
                if state['state'] in {'needs_human', 'syncing'}:
                    return state
                return {'state': 'needs_human', 'reason': '未识别到常规账号密码输入框，请打开画面手动登录'}

            await self._type_like_human(user_input, login)
            await asyncio.sleep(random.uniform(0.2, 0.5))
            await self._type_like_human(pwd_input, password)
            await asyncio.sleep(random.uniform(0.3, 0.7))
        except Exception:
            return {'state': 'needs_human', 'reason': '自动填表未完成（页面元素变更或加载较慢），请打开画面手动登录'}
        finally:
            password = ''

        submitted = await self._human_click_first_visible(page, (
            'button[data-e2e="login-button"]:not([disabled])',
            'button[type="submit"]:not([disabled])',
            'button:has-text("Log in"):not([disabled])',
            'button:has-text("登录"):not([disabled])',
            'button[data-e2e="login-button"]',
            'button[type="submit"]',
        ), timeout=1500)
        if not submitted:
            try:
                await page.keyboard.press('Enter')
            except Exception:
                pass

        # Observe post-submit outcome without bypassing any verification.
        for _ in range(8):
            await asyncio.sleep(1.0)
            state = await self.inspect_auth_state(check_code_challenge=True)
            if state['state'] == 'needs_human':
                return state
            if state['state'] == 'syncing':
                return state
            if state['state'] == 'authorize':
                await self._click_first_visible(page, (
                    'button:has-text("Authorize")',
                    'button:has-text("Allow")',
                    'button:has-text("授权")',
                ), timeout=800)
                await asyncio.sleep(2.0)
                after = await self.inspect_auth_state(check_code_challenge=True)
                if after['state'] == 'syncing':
                    return after
                return {'state': 'needs_human', 'reason': '已通过登录，请打开画面点击确认授权'}
        return {'state': 'needs_human', 'reason': '已提交账号密码，请打开画面确认验证码或授权步骤'}

    async def screenshot(self):
        return await self.page().screenshot(type='jpeg', quality=65, timeout=10000)

    async def input(self, action):
        page = self.page()
        kind = action.get('type')
        if kind == 'click':
            x, y = action.get('x'), action.get('y')
            if not isinstance(x, (int, float)) or not isinstance(y, (int, float)) or not (0 <= x < 1024 and 0 <= y < 768):
                raise ValueError('invalid coordinates')
            await page.mouse.move(
                max(0.0, x - random.uniform(8, 26)),
                max(0.0, y - random.uniform(4, 14)),
                steps=random.randint(3, 6),
            )
            await asyncio.sleep(random.uniform(0.02, 0.08))
            await page.mouse.click(x, y)
        elif kind == 'drag':
            points = action.get('points')
            if not isinstance(points, list) or not 2 <= len(points) <= 200:
                raise ValueError('invalid drag')
            for point in points:
                if (not isinstance(point, list) or len(point) != 2 or
                    any(not isinstance(v, (int, float)) or isinstance(v, bool) for v in point) or
                    not (0 <= point[0] < 1024 and 0 <= point[1] < 768)):
                    raise ValueError('invalid coordinates')
            await page.mouse.move(*points[0])
            await page.mouse.down()
            try:
                for point in points[1:]:
                    await page.mouse.move(*point)
            finally:
                await page.mouse.up()
        elif kind == 'text' and isinstance(action.get('text'), str) and len(action['text']) <= 2000:
            await page.keyboard.insert_text(action['text'])
        elif kind == 'key' and action.get('key') in {'Enter', 'Tab', 'Backspace', 'Escape', 'ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight', 'Delete'}:
            await page.keyboard.press(action['key'])
        elif kind == 'scroll' and isinstance(action.get('delta'), (int, float)) and abs(action['delta']) <= 1000:
            await page.mouse.wheel(0, action['delta'])
        else:
            raise ValueError('invalid input')

    async def close(self):
        try:
            if self.context:
                await self.context.close()
        finally:
            try:
                if self.browser:
                    await self.browser.close()
            finally:
                try:
                    if self.playwright:
                        await self.playwright.stop()
                finally:
                    if self._proxy_bridge:
                        await self._proxy_bridge.close()
                        self._proxy_bridge = None


def create_viewer_browser():
    return ViewerBrowser()
