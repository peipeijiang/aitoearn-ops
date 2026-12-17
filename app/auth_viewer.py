"""Ephemeral, in-memory browser environments for manual authorization."""
import asyncio
import logging
import os
import random
import re
import time
from typing import Any, Awaitable, Callable
from urllib.parse import urlsplit

from .browser_channel import channel_args, default_headless, preferred_channel
from .browser_profile import BrowserProfile, build_profile
from .egress import detect_egress
from .proxy_bridge import LocalProxyBridge, needs_local_bridge, parse_proxy_config
from .totp import generate_totp

logger = logging.getLogger(__name__)


class AuthorizationNavigationError(RuntimeError):
    pass


def navigation_cause(exc: Exception) -> str:
    """Report Chromium's error code without exposing URLs or exception text."""
    match = re.match(r"(?:Page[.]goto: )?(net::ERR_[A-Z0-9_]{1,64})(?= |$)", str(exc))
    return match.group(1) if match else type(exc).__name__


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

_PROVIDER_ERROR_KEYWORDS = ('internal server error', '服务器错误', '服务端错误')


class ViewerBrowser:
    def __init__(self):
        self.playwright = self.browser = self.context = None
        self.profile: BrowserProfile | None = None
        self._proxy_bridge: LocalProxyBridge | None = None
        self.identity = ''
        # When set, the browser writes its cookies and storage into this
        # directory instead of a throwaway profile, so a batch login can hand
        # a signed-in session to the cloud workspace that owns it.
        self.profile_dir = ''
        self._persistent = False
        # Headed whenever a display is available (Xvfb in the container): login
        # pages treat a headless shell differently, and the image already runs
        # an X server for the manual viewers.
        self.headless = default_headless()

    def _resolve_proxy(self, proxy: dict[str, str] | None) -> dict[str, str] | None:
        """Normalize a task proxy or the unified proxy into one shape.

        Task proxies come from a sheet row or the manual form; the unified
        proxy comes from the environment.  Egress detection needs the same
        host/port/credentials for all of them.
        """
        if proxy is not None:
            if proxy.get('scheme') and proxy.get('host') and proxy.get('port'):
                return dict(proxy)
            parsed = parse_proxy_config(
                proxy.get('server', ''),
                proxy.get('username', ''),
                proxy.get('password', ''),
                proxy.get('domain_pattern', ''),
            )
            relay = proxy.get('relay')
            if parsed is not None and isinstance(relay, dict):
                # Keep the relay hop so a login uses the same egress chain
                # as the workspace it signs into.
                parsed['relay'] = dict(relay)
            return parsed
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
        from playwright.async_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeoutError, async_playwright
        self.playwright = await async_playwright().start()
        # Launch arguments do not depend on the exact Chrome build, so a
        # provisional profile is enough here; the real version is read back
        # from the browser below and used for UA / Client Hints.
        identity = self.identity
        launch_profile = build_profile('', egress=egress, identity=identity)
        proxy_options: dict[str, Any] = {}
        if proxy_spec is not None:
            if needs_local_bridge(proxy_spec):
                self._proxy_bridge = LocalProxyBridge(proxy_spec)
                local_url = await self._proxy_bridge.start()
                proxy_options['proxy'] = {'server': local_url}
            else:
                pw_proxy = {'server': proxy_spec['server']}
                if proxy_spec.get('username') or proxy_spec.get('password'):
                    pw_proxy.update(
                        username=proxy_spec.get('username', ''),
                        password=proxy_spec.get('password', ''),
                    )
                proxy_options['proxy'] = pw_proxy
        if self.profile_dir:
            # A persistent profile can only be configured at launch time, so
            # it starts from the provisional profile and gets the exact UA
            # from CDP once the browser reports its version.
            context_options = launch_profile.context_options()
            context_options.pop('user_agent', None)
            context_options.update(proxy_options)
            self.context = await self._launch_persistent(launch_profile, context_options)
            self.browser = self.context.browser
            self.profile = build_profile(self._browser_version(), egress=egress, identity=identity)
        else:
            self.browser = await self._launch_browser(launch_profile)
            self.profile = build_profile(self._browser_version(), egress=egress, identity=identity)
            context_options = self.profile.context_options()
            context_options.update(proxy_options)
            self.context = await self.browser.new_context(**context_options)
        add_init_script = getattr(self.context, 'add_init_script', None)
        if add_init_script is not None:
            await add_init_script(self.profile.init_script)
        page = await self.context.new_page()
        await self._apply_profile(page, self.profile)
        try:
            await page.goto(url, wait_until='commit', timeout=45_000)
        except PlaywrightError as exc:
            cause = navigation_cause(exc)
            logger.warning('Authorization navigation failed: %s', cause)
            message = '连接授权页面超时' if isinstance(exc, PlaywrightTimeoutError) else '无法打开授权页面'
            raise AuthorizationNavigationError(f'{message}（{cause}），请检查本任务的代理') from None

    async def _launch_browser(self, profile: BrowserProfile):
        options = {'headless': self.headless, 'args': profile.launch_args()}
        executable = (os.getenv('OPS_BROWSER_EXECUTABLE_PATH') or '').strip()
        if executable:
            # Local development can point at an already installed Chrome
            # build instead of downloading Playwright's pinned revision.
            return await self.playwright.chromium.launch(executable_path=executable, **options)
        for channel in (preferred_channel(), 'chromium'):
            if not channel:
                continue
            try:
                # A real Chrome build decodes H.264/AAC, which the bundled
                # Chromium cannot; the full Chromium build at least exposes the
                # desktop surface that headless_shell lacks.
                return await self.playwright.chromium.launch(
                    channel=channel, **{**options, 'args': [*options['args'], *channel_args(channel)]})
            except Exception:
                logger.info('channel %s unavailable; trying the next build', channel)
        return await self.playwright.chromium.launch(**options)

    async def _launch_persistent(self, profile: BrowserProfile, context_options: dict[str, Any]):
        options = dict(context_options)
        options.update({'headless': self.headless, 'args': profile.launch_args()})
        executable = (os.getenv('OPS_BROWSER_EXECUTABLE_PATH') or '').strip()
        if executable:
            return await self.playwright.chromium.launch_persistent_context(
                self.profile_dir, executable_path=executable, **options)
        for channel in (preferred_channel(), 'chromium'):
            if not channel:
                continue
            try:
                return await self.playwright.chromium.launch_persistent_context(
                    self.profile_dir, channel=channel,
                    **{**options, 'args': [*options['args'], *channel_args(channel)]})
            except Exception:
                logger.info('channel %s unavailable; trying the next build', channel)
        return await self.playwright.chromium.launch_persistent_context(self.profile_dir, **options)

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
        try:
            body_text = (await page.inner_text('body', timeout=1500) or '')[:3000]
        except Exception:
            body_text = ''
        lowered = body_text.lower()
        visible_captcha = tuple(f'{selector}:visible' for selector in _CAPTCHA_SELECTORS)
        if await self._find_first_visible(page, visible_captcha, timeout=200) is not None:
            return {'state': 'needs_human', 'reason': '检测到验证码或安全验证，请打开画面手动完成'}

        consent = any(keyword in lowered for keyword in (
            'wants to access your', 'would like to access', 'would like to:',
            'access your tiktok account', '授权访问', '想要访问你的', '希望访问你的',
            '希望访问您', '请求访问',
        ))
        verification_text = any(keyword in lowered for keyword in _CAPTCHA_KEYWORDS)
        code_text = check_code_challenge and any(keyword in lowered for keyword in _POST_SUBMIT_CODE_KEYWORDS)
        verification_prompt = verification_text or code_text
        has_password_input = (await self._find_real_password_input(page, timeout=200)) is not None
        location = urlsplit(url)
        tiktok_oauth = (
            location.scheme == 'https'
            and location.hostname in {'tiktok.com', 'www.tiktok.com'}
            and location.path.rstrip('/') in {'/v2/auth/authorize', '/auth/authorize'}
        )
        if not consent and not has_password_input and (not verification_prompt or tiktok_oauth):
            labels = ('Authorize', '授权', '继续授权') if verification_prompt else ('Authorize', 'Allow', '授权', '继续授权')
            for label in labels:
                try:
                    btn = page.get_by_role('button', name=label, exact=verification_prompt).filter(visible=True).first
                    if await btn.is_visible(timeout=200) and await btn.is_enabled(timeout=200):
                        consent = True
                        break
                except Exception:
                    continue
        if consent:
            if await self._find_otp_input(page) is not None:
                return {'state': 'needs_human', 'reason': '检测到验证码或二次验证，请打开画面手动完成'}
            return {'state': 'authorize', 'reason': '已进入授权确认页'}
        if verification_text:
            return {'state': 'needs_human', 'reason': '检测到验证码或二次验证，请打开画面手动完成'}
        if code_text:
            return {'state': 'needs_human', 'reason': '需要输入邮箱或短信验证码，请打开画面手动完成'}
        if any(keyword in lowered for keyword in _ERROR_KEYWORDS):
            return {'state': 'needs_human', 'reason': '登录提示异常（账号、密码或频控），请打开画面处理'}
        if check_code_challenge and has_password_input and any(keyword in lowered for keyword in _PROVIDER_ERROR_KEYWORDS):
            return {'state': 'provider_error', 'reason': 'TikTok 登录服务返回错误，请打开画面查看，稍后重试'}
        if not has_password_input and 'tiktok.com' not in url and ('relay' in url or 'callback' in url or 'aitoearn' in url):
            return {'state': 'syncing', 'reason': '授权页面已跳转，正在同步状态…'}
        return {'state': 'login_form', 'reason': ''}

    async def _click_locator(self, loc) -> bool:
        try:
            await loc.click(timeout=2500)
            return True
        except Exception:
            try:
                await loc.evaluate('el => el.click()')
                return True
            except Exception:
                return False

    async def _click_first_visible(self, page, selectors: tuple[str, ...], timeout: int = 800) -> bool:
        for selector in selectors:
            try:
                loc = page.locator(selector).first
                if await loc.is_visible(timeout=timeout):
                    if await self._click_locator(loc):
                        return True
            except Exception:
                continue
        return False

    async def _click_login_method(self, page) -> bool:
        """Open TikTok's email/username form from its login-method chooser."""
        selectors = (
            'a[href*="login/phone-or-email/email"]',
            'a[href*="phone-or-email"]',
            '[role="link"]:has-text("Use phone / email / username")',
            '[role="link"]:has-text("Phone / Email / Username")',
            '[role="link"]:has-text("Use phone")',
            'button:has-text("Use phone / email / username")',
            'button:has-text("Use phone")',
            'button:has-text("Phone / Email / Username")',
            '[role="button"]:has-text("Use phone / email / username")',
            '[role="button"]:has-text("Phone / Email / Username")',
            'text=/Use phone.*email.*username/i',
            r'text=/Phone \/ Email \/ Username/i',
            'text=/Log in with email or username/i',
            'text=/使用手机号.*邮箱.*用户名/',
            'text=/使用邮箱或用户名登录/',
        )
        if await self._click_first_visible(page, selectors, timeout=600):
            return True
        for pattern in (
            re.compile(r'use phone.*email.*username', re.I),
            re.compile(r'phone.*email.*username', re.I),
            re.compile(r'邮箱.*用户名', re.I),
        ):
            for role in ('link', 'button'):
                try:
                    loc = page.get_by_role(role, name=pattern).first
                    if await loc.is_visible(timeout=400) and await self._click_locator(loc):
                        return True
                except Exception:
                    continue
        # Last resort: click the smallest visible element whose text matches
        # the chooser label.  This also handles markup whose click handler is
        # on a wrapper rather than the text node.
        try:
            return bool(await page.evaluate(r"""() => {
                const groups = [
                    ['use phone', 'email', 'username'],
                    ['phone', 'email', 'username'],
                    ['邮箱', '用户名'],
                ];
                const nodes = Array.from(document.querySelectorAll('button,[role="button"],a,div'));
                let best = null;
                let bestLen = Infinity;
                for (const el of nodes) {
                    const text = (el.innerText || '').replace(/\s+/g, ' ').trim().toLowerCase();
                    if (!text || text.length > 120) continue;
                    if (groups.some(group => group.every(word => text.includes(word))) && text.length < bestLen) {
                        best = el;
                        bestLen = text.length;
                    }
                }
                if (!best) return false;
                best.click();
                return true;
            }"""))
        except Exception:
            return False

    async def _open_password_form(self, page) -> bool:
        """From TikTok's phone tab, switch to the email/username password form."""
        found = await self._click_first_visible(page, (
            'text=/Log in with email or username/i',
            'text=/使用邮箱或用户名登录/',
            '[role="link"]:has-text("Log in with email or username")',
            'text=/Log in with password/i',
            'text=/使用密码登录/',
        ), timeout=700)
        if found:
            return True
        # The QR-first variant labels the same switch "Use phone / email /
        # username"; without it the page never exposes a password field.
        return await self._click_first_visible(page, (
            'text=/Use phone.*email.*username/i',
            '[role="link"]:has-text("Use phone / email / username")',
            'button:has-text("Use phone / email / username")',
            '[role="button"]:has-text("Use phone / email / username")',
            'text=/使用手机.*邮箱.*用户名/',
        ), timeout=700)

    async def _click_authorize(self, page) -> bool:
        """Click the OAuth consent button (Continue/Authorize/Allow).

        TikTok renders this as a normal button, but hidden duplicates and
        role=button variants exist.  Prefer an exact accessible name, then
        selector matching, then a trusted mouse click on the visible box.
        """
        # Consent buttons can sit below the fold.  Scroll the exact button
        # into view first; a trusted mouse click outside the viewport is a
        # no-op and was the reason the page stayed on the consent screen.
        try:
            await page.evaluate("""() => {
                const wanted = new Set(['continue', 'next', 'authorize', 'allow', 'agree',
                    'accept', '授权', '同意', '确认', '继续', '允许']);
                const nodes = Array.from(document.querySelectorAll('button, [role="button"]'));
                for (const node of nodes) {
                    if (!wanted.has((node.innerText || '').trim().toLowerCase())) continue;
                    node.scrollIntoView({block: 'center', inline: 'center'});
                    return;
                }
            }""")
            await asyncio.sleep(0.35)
        except Exception:
            pass
        # The final OAuth button is "Continue"; try it first, then the older
        # Authorize/Allow labels some TikTok variants use.
        for label in ('Continue', '继续', 'Authorize', 'Allow', 'Agree', '授权', '同意', '确认', 'Next', 'Accept', '允许'):
            try:
                buttons = page.get_by_role('button', name=label, exact=True)
                count = await buttons.count()
                for index in range(min(count, 8)):
                    button = buttons.nth(index)
                    if not await button.is_visible(timeout=150):
                        continue
                    try:
                        await button.click(timeout=2500)
                    except Exception:
                        await button.click(timeout=2000, force=True)
                    return True
            except Exception:
                continue
        if await self._human_click_first_visible(page, (
            'button:text-is("Continue")',
            'button:text-is("Authorize and continue")',
            'button:text-is("Authorize")',
            'button:text-is("Allow")',
            'button:text-is("Agree")',
            'button:text-is("授权并继续")',
            'button:text-is("授权")',
            'button:text-is("同意")',
            'button:text-is("确认")',
            'button:text-is("继续")',
            '[role="button"]:text-is("Authorize")',
            '[role="button"]:text-is("Allow")',
            '[role="button"]:text-is("Continue")',
            '[role="button"]:text-is("允许")',
        ), timeout=700):
            return True
        try:
            box = await page.evaluate("""() => {
                const wanted = new Set(['continue', 'next', 'authorize', 'allow', 'agree',
                    'accept', '授权', '同意', '确认', '继续', '允许']);
                const nodes = Array.from(document.querySelectorAll('button, [role="button"], input[type="button"], input[type="submit"]'));
                for (const node of nodes) {
                    const text = (node.innerText || node.value || '').trim().toLowerCase();
                    if (!wanted.has(text)) continue;
                    node.scrollIntoView({block: 'center', inline: 'center'});
                    const rect = node.getBoundingClientRect();
                    if (rect.width < 20 || rect.height < 12) continue;
                    return {x: rect.left + rect.width / 2, y: rect.top + rect.height / 2};
                }
                return null;
            }""")
            if box:
                await page.mouse.click(box['x'], box['y'])
                return True
        except Exception:
            pass
        return False

    async def _find_otp_input(self, page):
        """Find a visible one-time-code input, ignoring the login password."""
        selectors = (
            'input[autocomplete="one-time-code"]',
            'input[name*="otp" i]',
            'input[name*="code" i]',
            'input[id*="otp" i]',
            'input[id*="code" i]',
            'input[placeholder*="6-digit" i]',
            'input[placeholder*="code" i]',
            'input[placeholder*="验证码"]',
            'input[inputmode="numeric"]',
            'input[maxlength="6"]',
        )
        for selector in selectors:
            try:
                loc = page.locator(f'{selector}:visible:not([type="password" i]):not([type="hidden" i])').first
                if await loc.is_visible(timeout=180):
                    return loc
            except Exception:
                continue
        return None

    async def _page_supports_totp(self, page) -> bool:
        """Only fill a 6-digit field when the page says it is authenticator-based.

        Email/SMS code pages also use six digits; filling a TOTP there would
        waste the code and confuse the user, so those stay manual.
        """
        try:
            body = (await page.inner_text('body', timeout=1200) or '')[:4000].lower()
        except Exception:
            return False
        return any(keyword in body for keyword in (
            'authenticator', 'authentication app', '2-step verification',
            'two-step verification', '2fa', '验证器', '身份验证器', '双重验证', '两步验证',
        ))

    async def _select_totp_method(self, page) -> bool:
        """Pick the authenticator-app option when TikTok asks for a method."""
        return await self._human_click_first_visible(page, (
            'text=/Authenticator app/i',
            'text=/Authentication app/i',
            'text=/Use authenticator/i',
            '[role="button"]:has-text("Authenticator")',
            'button:has-text("Authenticator")',
            'text=/身份验证器/',
            'text=/验证器应用/',
        ), timeout=700)

    async def _fill_otp(self, page, loc, secret: str) -> str:
        code = generate_totp(secret)
        await loc.click(timeout=3000)
        await loc.fill('', timeout=3000)
        await loc.press_sequentially(code, delay=random.randint(55, 130))
        await asyncio.sleep(random.uniform(0.25, 0.55))
        clicked = await self._human_click_first_visible(page, (
            'button:has-text("Next")',
            'button:has-text("Verify")',
            'button:has-text("Continue")',
            'button:has-text("Submit")',
            'button:has-text("下一步")',
            'button:has-text("验证")',
            'button:has-text("确认")',
            'button:has-text("继续")',
            'button[type="submit"]',
        ), timeout=1000)
        if not clicked:
            try:
                await page.keyboard.press('Enter')
            except Exception:
                pass
        return code

    async def _scroll_by(self, page, delta: float) -> None:
        """Scroll the page under the viewport centre, with a DOM fallback.

        Playwright's wheel is dispatched at the current mouse position; after a
        click in a toolbar the pointer can sit outside the page, so move it to
        the centre first.  Some TikTok consent pages use a nested scroll box,
        hence the element-level fallback.
        """
        snapshot = """() => {
            const el = document.elementFromPoint(innerWidth / 2, innerHeight / 2);
            let node = el;
            while (node && node !== document.body) {
                if (node.scrollHeight > node.clientHeight + 20) return node.scrollTop;
                node = node.parentElement;
            }
            return window.scrollY;
        }"""
        fallback = """(delta) => {
            const el = document.elementFromPoint(innerWidth / 2, innerHeight / 2);
            let node = el;
            while (node && node !== document.body) {
                if (node.scrollHeight > node.clientHeight + 20) {
                    const before = node.scrollTop;
                    node.scrollBy(0, delta);
                    if (Math.abs(node.scrollTop - before) > 1) return;
                }
                node = node.parentElement;
            }
            window.scrollBy(0, delta);
        }"""
        await page.mouse.move(512, 384)
        try:
            before = await page.evaluate(snapshot)
            await page.mouse.wheel(0, delta)
            await asyncio.sleep(0.12)
            after = await page.evaluate(snapshot)
            if abs(float(after) - float(before)) > 1:
                return
        except Exception:
            pass
        try:
            await page.evaluate(fallback, delta)
        except Exception:
            pass

    async def _wait_for_password_input(self, page, timeout: float = 8.0):
        deadline = asyncio.get_running_loop().time() + timeout
        while asyncio.get_running_loop().time() < deadline:
            pwd = await self._find_real_password_input(page, timeout=150)
            if pwd is not None:
                return pwd
            await asyncio.sleep(0.35)
        return None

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
            # A bounding box below the fold is still returned in page
            # coordinates; clicking those coordinates would miss the element.
            try:
                await loc.scroll_into_view_if_needed(timeout=2500)
            except Exception:
                pass
            box = await loc.bounding_box()
            if (
                box
                and box.get('width')
                and box.get('height')
                and 0 <= box['y'] < 768
                and 0 <= box['x'] < 1024
            ):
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

    async def _complete_authorize(self, page) -> dict[str, str]:
        """Click the consent button and wait for the OAuth redirect."""
        clicked = await self._click_authorize(page)
        js_clicked = False
        for _ in range(10):
            await asyncio.sleep(1.0)
            after = await self.inspect_auth_state(check_code_challenge=True)
            if after['state'] in {'syncing', 'needs_human', 'provider_error'}:
                return after
            if after['state'] != 'authorize':
                break
            # The first click can land before the button is wired; retry once
            # while the consent screen is still visible.
            if clicked:
                clicked = False
                await self._click_authorize(page)
                continue
            # Mouse clicks can be swallowed by a transparent consent overlay
            # and by TikTok's own click handler.  A DOM click on the exact
            # Continue button still goes through the React handler.
            if not js_clicked:
                js_clicked = True
                try:
                    await page.evaluate("""() => {
                        const nodes = Array.from(document.querySelectorAll('button, [role="button"]'));
                        const btn = nodes.find((n) => (n.innerText || '').trim().toLowerCase() === 'continue' && !n.disabled);
                        if (!btn) return false;
                        btn.scrollIntoView({block: 'center', inline: 'center'});
                        btn.click();
                        return true;
                    }""")
                except Exception:
                    pass
        return {'state': 'needs_human', 'reason': '已进入授权确认页，请打开画面完成确认'}

    async def attempt_auto_login(
        self,
        login: str,
        password: str,
        *,
        fill_credentials: bool = True,
        two_factor_secret: str = "",
        on_stage: Callable[[str, str], Awaitable[None]] | None = None,
    ) -> dict[str, str]:
        """Fill credentials on TikTok login page; never solve/bypass CAPTCHA."""
        page = self.page()

        async def report(stage: str, message: str) -> None:
            if on_stage is None:
                return
            try:
                await on_stage(stage, message)
            except Exception:
                logger.debug("Could not report auto-login stage", exc_info=True)

        try:
            await report("opening_login_form", "正在打开账号密码登录表单…")
            # TikTok binds the login chooser's click handlers only after the
            # SPA hydrates; clicking sooner silently does nothing.
            await asyncio.sleep(2.5)
            # Wait briefly for initial redirect / SPA hydration and navigate to email/username password form.
            for _ in range(10):
                state = await self.inspect_auth_state()
                if state['state'] in {'needs_human', 'syncing'}:
                    return state
                if state['state'] == 'authorize':
                    await report("authorize", "已进入授权页面，正在确认授权…")
                    return await self._complete_authorize(page)
                pwd = await self._find_real_password_input(page, timeout=250)
                if pwd is not None:
                    break
                # Navigate TikTok's multi-step login chooser if shown.  The
                # first screen only offers QR/phone/log-in methods, so clicking
                # the chooser is required before any password input exists.
                clicked = await self._click_login_method(page)
                if clicked:
                    if await self._wait_for_password_input(page, timeout=2.0) is not None:
                        break
                # The chooser lands on TikTok's phone tab.  Switch to the
                # email/username form, which is the only form that accepts the
                # account identifiers used by this workbench.
                if await self._open_password_form(page):
                    if await self._wait_for_password_input(page, timeout=6.0) is not None:
                        break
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

            if not fill_credentials:
                return {'state': 'login_form', 'reason': '已切换到账号密码表单；该任务没有保存的密码，请输入后点登录'}
            await report("filling_credentials", "正在填入账号和密码…")
            await self._type_like_human(user_input, login)
            await asyncio.sleep(random.uniform(0.2, 0.5))
            await self._type_like_human(pwd_input, password)
            await asyncio.sleep(random.uniform(0.3, 0.7))
        except Exception:
            return {'state': 'needs_human', 'reason': '自动填表未完成（页面元素变更或加载较慢），请打开画面手动登录'}
        finally:
            password = ''

        await report("submitting", "正在提交登录…")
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
        await report("waiting_verification", "已提交登录，正在等待验证码或授权页面…")
        otp_attempts = 0
        last_otp_code = ''
        for _ in range(12):
            await asyncio.sleep(1.0)
            state = await self.inspect_auth_state(check_code_challenge=True)
            if state['state'] == 'provider_error':
                return state
            if state['state'] == 'needs_human':
                otp_input = await self._find_otp_input(page)
                if otp_input is None and two_factor_secret and await self._page_supports_totp(page):
                    if await self._select_totp_method(page):
                        await asyncio.sleep(1.5)
                        continue
                if (
                    otp_input is not None
                    and two_factor_secret
                    and otp_attempts < 2
                    and await self._page_supports_totp(page)
                ):
                    await report("two_factor", "正在填写 2FA 验证码…")
                    # A rejected code is usually a code from the previous
                    # 30-second window (or one TikTok has already consumed).
                    # Wait for the next window and fill a genuinely new code;
                    # retrying the same six digits only burns attempts.
                    if last_otp_code:
                        await asyncio.sleep(min(max(1.0, 30.0 - (time.time() % 30.0) + 1.2), 32.0))
                    try:
                        last_otp_code = await self._fill_otp(page, otp_input, two_factor_secret)
                    except Exception:
                        # A click/timeout here often happens after TikTok has
                        # already accepted the code and started navigating.
                        # Keep observing instead of pinning the task; the next
                        # iteration sees the consent screen if it advanced.
                        await asyncio.sleep(2.0)
                        continue
                    otp_attempts += 1
                    await asyncio.sleep(2.5)
                    continue
                return state
            if state['state'] == 'syncing':
                await report("syncing", "已提交授权，正在同步账号…")
                return state
            if state['state'] == 'authorize':
                await report("authorize", "已进入授权页面，正在确认授权…")
                return await self._complete_authorize(page)
        return {'state': 'needs_human', 'reason': '已提交账号密码，请打开画面确认验证码或授权步骤'}

    async def screenshot(self):
        return await self.page().screenshot(type='jpeg', quality=65, timeout=10000)

    async def _describe_point(self, page, x: float, y: float) -> str:
        """Name the element under a click so the viewer can show what was hit.

        Without this the viewer only says "已发送", and a click that lands on a
        transparent overlay is indistinguishable from one that missed.
        """
        try:
            return await page.evaluate(
                "([x, y]) => document.elementFromPoint(x, y)?.tagName.toLowerCase() ?? ''", [x, y]
            )
        except Exception:
            return ''

    async def input(self, action):
        page = self.page()
        kind = action.get('type')
        if kind == 'click':
            x, y = action.get('x'), action.get('y')
            if not isinstance(x, (int, float)) or not isinstance(y, (int, float)) or not (0 <= x < 1024 and 0 <= y < 768):
                raise ValueError('invalid coordinates')
            hit = await self._describe_point(page, x, y)
            await page.mouse.move(
                max(0.0, x - random.uniform(8, 26)),
                max(0.0, y - random.uniform(4, 14)),
                steps=random.randint(3, 6),
            )
            await asyncio.sleep(random.uniform(0.02, 0.08))
            await page.mouse.click(x, y)
            return {'hit': hit}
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
        elif kind == 'authorize':
            if not await self._click_authorize(page):
                raise ValueError('未找到可点击的授权按钮（继续 / 授权 / 允许）')
            return {'hit': '授权按钮'}
        elif kind == 'scroll' and isinstance(action.get('delta'), (int, float)) and abs(action['delta']) <= 1200:
            await self._scroll_by(page, action['delta'])
        elif kind == 'reload':
            await page.reload(wait_until='domcontentloaded', timeout=30000)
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
