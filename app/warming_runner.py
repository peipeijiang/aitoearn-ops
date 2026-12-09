"""Run one warming session against a live platform surface.

The loop is deliberately separate from the browser: :func:`run_session` decides
what happens and records it, a ``WarmingSurface`` does it.  That split is what
lets the cadence and failure rules be tested without a session, and it keeps
every platform-specific selector inside :class:`PlaywrightWarmingSurface`.

Hard rules baked into this module:

* only the action kinds registered in :mod:`app.warming` can run, so follow,
  comment, direct message and publish are not expressible;
* every attempt is written to ``warming_actions`` before the next one starts;
* a login wall ends the session as ``needs_login`` instead of retrying blindly;
* three consecutive action failures end the session as ``failed``.
"""
from __future__ import annotations

import asyncio
import random
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Protocol
from urllib.parse import urlsplit

from app.browser_channel import channel_args, preferred_channel
from app.warming import WarmingPlan, choose_action
from app.warming_store import record_action

MAX_ACTIONS_PER_SESSION = 60
MAX_CONSECUTIVE_FAILURES = 3
ACTION_TIMEOUT_SECONDS = 90


def is_login_path(url: str) -> bool:
    """True when the URL path is a login route.

    Segment equality, not substring: ``/login.html`` and ``/logged-in`` are not
    a login wall, and a false positive silently ends a session.
    """
    path = urlsplit(url or "").path
    return any(segment == "login" for segment in path.split("/"))


class LoginRequired(Exception):
    """The surface found a login wall; the account needs re-authorization."""


class WarmingSurface(Protocol):
    async def open_session(self) -> None: ...

    async def perform(self, kind: str, params: dict[str, Any]) -> str: ...

    async def _goto_home(self) -> None:
        """Load the home page, retrying once with a longer, weaker wait.

        TikTok regularly needs more than 20 s on a cold profile; the first
        attempt asks for DOM-ready, the retry settles for "navigation committed"
        because a page that is already painting is worth driving even if a
        tracker never finishes.
        """
        page = self._require_page()
        try:
            await page.goto(self.home_url, wait_until="domcontentloaded", timeout=20_000)
        except Exception:  # noqa: BLE001 - the retry is the policy
            await page.goto(self.home_url, wait_until="commit", timeout=45_000)

    def _clear_stale_profile_lock(self) -> None:
        """Remove Chromium's Singleton lock left behind by a killed run.

        ``launch_persistent_context`` does not fail on a stale lock — it waits,
        so a crashed workspace would hang the next start forever.  The lock is a
        symlink ``<host>-<pid>``; if that pid is gone, the lock is garbage.  If
        the pid is alive, another browser owns the profile and we say so.
        """
        import os

        lock = self.profile_dir / "SingletonLock"
        try:
            target = os.readlink(lock)
        except (FileNotFoundError, OSError):
            return
        pid_text = str(target).rsplit("-", 1)[-1]
        if self._pid_alive(pid_text):
            raise RuntimeError(f"profile is in use by pid {pid_text}: {self.profile_dir}")
        for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
            try:
                (self.profile_dir / name).unlink()
            except OSError:
                pass

    @staticmethod
    def _pid_alive(pid_text: str) -> bool:
        import os
        import signal

        if not pid_text.isdigit():
            return False
        try:
            os.kill(int(pid_text), 0)
        except (OSError, ProcessLookupError):
            return False
        except PermissionError:
            return True
        return True

    async def close(self) -> None: ...


@dataclass(frozen=True)
class SessionOutcome:
    status: str  # succeeded | failed | needs_login
    actions_done: int
    actions_failed: int
    error: str | None = None


async def run_session(
    *,
    store_path: Path,
    run_id: str,
    plan: WarmingPlan,
    surface: WarmingSurface,
    rng: random.Random | None = None,
    params_by_kind: dict[str, dict[str, Any]] | None = None,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    clock: Callable[[], float] = time.monotonic,
    action_timeout: float = ACTION_TIMEOUT_SECONDS,
    max_actions: int = MAX_ACTIONS_PER_SESSION,
) -> SessionOutcome:
    """Drive one session until the time budget runs out or the surface fails."""
    rng = rng or random.Random()
    deadline = clock() + plan.session_seconds(rng)
    done = failed = 0
    consecutive = 0
    seq = 0

    try:
        await surface.open_session()
    except LoginRequired as exc:
        return SessionOutcome("needs_login", 0, 0, str(exc) or "login wall")
    except Exception as exc:  # noqa: BLE001 - the reason is recorded verbatim
        return SessionOutcome("failed", 0, 0, f"open_session: {exc}")

    try:
        while seq < max_actions and clock() < deadline:
            try:
                kind, params = choose_action(plan.weights, rng, params_by_kind)
            except ValueError as exc:
                return SessionOutcome("failed", done, failed, str(exc))

            seq += 1
            started = clock()
            try:
                detail = await asyncio.wait_for(
                    surface.perform(kind, params), timeout=action_timeout
                )
            except LoginRequired as exc:
                record_action(
                    store_path, run_id=run_id, seq=seq, kind=kind, params=params,
                    outcome="failed", duration_ms=int((clock() - started) * 1000),
                    detail=f"login required: {exc}",
                )
                return SessionOutcome("needs_login", done, failed + 1, str(exc) or "login wall")
            except Exception as exc:  # noqa: BLE001
                failed += 1
                consecutive += 1
                record_action(
                    store_path, run_id=run_id, seq=seq, kind=kind, params=params,
                    outcome="failed", duration_ms=int((clock() - started) * 1000),
                    detail=f"{type(exc).__name__}: {exc}",
                )
                if consecutive >= MAX_CONSECUTIVE_FAILURES:
                    return SessionOutcome(
                        "failed", done, failed,
                        f"{consecutive} consecutive action failures, last: {exc}",
                    )
                await sleep(rng.uniform(2, 5))
                continue

            done += 1
            consecutive = 0
            record_action(
                store_path, run_id=run_id, seq=seq, kind=kind, params=params,
                outcome="done", duration_ms=int((clock() - started) * 1000),
                detail=str(detail or "")[:500],
            )
    finally:
        try:
            await surface.close()
        except Exception:  # noqa: BLE001 - closing must never mask the outcome
            pass

    return SessionOutcome("succeeded", done, failed, None)


class PlaywrightWarmingSurface:
    """A logged-in TikTok session driven like a person would use it.

    Everything platform-specific lives here.  The profile directory is the
    account's identity: cookies, localStorage and IndexedDB persist there, so a
    warmed account keeps its session between runs without re-entering a password.
    """

    def __init__(
        self,
        *,
        profile_dir: Path,
        context_options: dict[str, Any],
        launch_args: list[str],
        init_script: str | None = None,
        cdp_metadata: dict[str, Any] | None = None,
        proxy: dict[str, Any] | None = None,
        headless: bool = True,
        home_url: str = "https://www.tiktok.com/foryou",
        rng: random.Random | None = None,
        interactive: bool = False,
    ) -> None:
        self.profile_dir = profile_dir
        self.context_options = dict(context_options)
        self.launch_args = list(launch_args)
        self.init_script = init_script
        self.cdp_metadata = cdp_metadata
        self.proxy = proxy
        self.headless = headless
        self.home_url = home_url
        self.rng = rng or random.Random()
        self.interactive = interactive
        self._playwright = None
        self._context = None
        self._page = None

    # -- lifecycle --------------------------------------------------------
    async def open_session(self) -> None:
        from playwright.async_api import async_playwright  # imported lazily on purpose

        self.profile_dir.mkdir(parents=True, exist_ok=True)
        self._clear_stale_profile_lock()
        self._playwright = await async_playwright().start()
        # Context options are launch options for a persistent context; anything
        # Playwright does not accept there (window geometry) is injected by the
        # profile's init script instead.
        allowed = {
            "viewport", "screen", "device_scale_factor", "is_mobile", "has_touch",
            "locale", "timezone_id", "color_scheme", "reduced_motion",
            "forced_colors", "user_agent", "extra_http_headers",
            "http_credentials", "geolocation", "permissions",
        }
        launch: dict[str, Any] = {
            **{k: v for k, v in self.context_options.items() if k in allowed},
            "user_data_dir": str(self.profile_dir),
            "headless": self.headless,
            "args": self.launch_args,
        }
        if self.proxy:
            launch["proxy"] = self.proxy
        channel = preferred_channel()
        if channel:
            launch["channel"] = channel
            launch["args"] = [*self.launch_args, *channel_args(channel)]
        self._context = await self._playwright.chromium.launch_persistent_context(**launch)
        self._context.set_default_timeout(20_000)
        if self.init_script:
            await self._context.add_init_script(self.init_script)
        pages = self._context.pages
        self._page = pages[0] if pages else await self._context.new_page()
        for page in pages or [self._page]:
            await self._apply_profile(page)
        self._context.on("page", lambda page: asyncio.create_task(self._apply_profile(page)))
        await self._goto_home()
        if not self.interactive:
            await self._settle(1.5, 3.5)
            await self._assert_logged_in()

    async def _goto_home(self) -> None:
        """Load the home page, retrying once with a longer, weaker wait.

        TikTok regularly needs more than 20 s on a cold profile; the first
        attempt asks for DOM-ready, the retry settles for "navigation committed"
        because a page that is already painting is worth driving even if a
        tracker never finishes.
        """
        page = self._require_page()
        try:
            await page.goto(self.home_url, wait_until="domcontentloaded", timeout=20_000)
        except Exception:  # noqa: BLE001 - the retry is the policy
            await page.goto(self.home_url, wait_until="commit", timeout=45_000)

    async def _apply_profile(self, page: Any) -> None:
        """Apply Client Hints through Chromium when the profile supplies them."""
        if not self.cdp_metadata or self._context is None:
            return
        new_cdp_session = getattr(self._context, "new_cdp_session", None)
        if new_cdp_session is None:
            return
        try:
            session = await new_cdp_session(page)
            await session.send("Emulation.setUserAgentOverride", self.cdp_metadata)
        except Exception:  # noqa: BLE001 - CDP is an enhancement, not a startup dependency
            pass

    def _clear_stale_profile_lock(self) -> None:
        """Remove Chromium's Singleton lock left behind by a killed run.

        ``launch_persistent_context`` does not fail on a stale lock — it waits,
        so a crashed workspace would hang the next start forever.  The lock is a
        symlink ``<host>-<pid>``; if that pid is gone, the lock is garbage.  If
        the pid is alive, another browser owns the profile and we say so.
        """
        import os

        lock = self.profile_dir / "SingletonLock"
        try:
            target = os.readlink(lock)
        except (FileNotFoundError, OSError):
            return
        pid_text = str(target).rsplit("-", 1)[-1]
        if self._pid_alive(pid_text):
            raise RuntimeError(f"profile is in use by pid {pid_text}: {self.profile_dir}")
        for name in ("SingletonLock", "SingletonCookie", "SingletonSocket"):
            try:
                (self.profile_dir / name).unlink()
            except OSError:
                pass

    @staticmethod
    def _pid_alive(pid_text: str) -> bool:
        import os
        import signal

        if not pid_text.isdigit():
            return False
        try:
            os.kill(int(pid_text), 0)
        except (OSError, ProcessLookupError):
            return False
        except PermissionError:
            return True
        return True

    async def close(self) -> None:
        for closer in (
            getattr(self._context, "close", None),
            getattr(self._playwright, "stop", None),
        ):
            if closer is None:
                continue
            try:
                await closer()
            except Exception:  # noqa: BLE001
                pass
        self._context = self._page = self._playwright = None

    # -- login detection --------------------------------------------------
    async def _assert_logged_in(self) -> None:
        page = self._page
        if page is None:
            raise LoginRequired("no page")
        if is_login_path(page.url or ""):
            raise LoginRequired("redirected to /login")
        wall = page.locator('[data-e2e="login-button"], [data-e2e="login-modal"]')
        if await wall.count() and await wall.first.is_visible():
            raise LoginRequired("login prompt visible")

    # -- actions ----------------------------------------------------------
    async def perform(self, kind: str, params: dict[str, Any]) -> str:
        handler = {
            "browse_feed": self._browse_feed,
            "watch": self._watch,
            "like": self._like,
            "search": self._search,
            "pause": self._pause,
        }.get(kind)
        if handler is None:
            raise ValueError(f"no handler for action {kind!r}")
        return await handler(params)

    async def _browse_feed(self, params: dict[str, Any]) -> str:
        page = self._require_page()
        low = int(params.get("dwell_min_ms", 1200))
        high = int(params.get("dwell_max_ms", 6000))
        scrolls = int(params.get("scrolls", 3))
        moved = 0
        for _ in range(max(1, scrolls)):
            await self._human_move()
            delta = self.rng.randint(420, 900)
            await page.mouse.wheel(0, delta)
            moved += 1
            await self._settle(min(low, high) / 1000, max(low, high) / 1000)
        return f"scrolled {moved}x"

    async def _watch(self, params: dict[str, Any]) -> str:
        seconds = float(params.get("seconds", 8))
        jitter = seconds * self.rng.uniform(-0.15, 0.25)
        await self._settle(max(1.0, seconds + jitter), max(1.5, seconds + jitter + 0.5))
        await self._human_move()
        return f"watched {seconds:.0f}s"

    async def _like(self, params: dict[str, Any]) -> str:
        chance = float(params.get("chance", 0.6))
        if self.rng.random() > chance:
            return "skipped like"
        page = self._require_page()
        icon = page.locator('[data-e2e="like-icon"]')
        if not await icon.count():
            return "no like control on page"
        box = await icon.first.bounding_box()
        if not box:
            return "like control not visible"
        await self._human_move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        await icon.first.click()
        await self._settle(0.4, 1.2)
        return "liked"

    async def item_signals(self) -> dict[str, Any]:
        """What the item on screen says about itself.

        Selectors come from the live DOM (``data-e2e`` markers TikTok ships);
        every one of them is optional, because a layout change must degrade to
        "no signals" rather than abort the session.
        """
        page = self._require_page()
        try:
            return await page.evaluate(
                """() => {
                  const pick = (sel) => document.querySelector(sel);
                  const text = (el) => (el && el.innerText || '').trim();
                  const author = pick('[data-e2e="browse-username"]') || pick('a[href^="/@"]');
                  return {
                    text: text(pick('[data-e2e="browse-video-desc"]') || pick('[data-e2e="video-desc"]')),
                    hashtags: [...document.querySelectorAll('a[href*="/tag/"]')].map(a => a.innerText.trim()).filter(Boolean),
                    author_handle: text(author),
                    author_name: text(pick('[data-e2e="browse-user-avatar"] + *') || null),
                  };
                }"""
            ) or {}
        except Exception:  # noqa: BLE001 - a missing signal is not a failure
            return {}

    async def _search(self, params: dict[str, Any]) -> str:
        page = self._require_page()
        query = str(params["query"])
        await page.goto(
            f"https://www.tiktok.com/search?q={query}",
            wait_until="domcontentloaded",
        )
        await self._settle(1.5, 3.0)
        await self._assert_logged_in()
        await self._human_move()
        await page.mouse.wheel(0, self.rng.randint(300, 700))
        await self._settle(1.0, 2.5)
        return f"searched {query!r}"

    async def _pause(self, params: dict[str, Any]) -> str:
        seconds = float(params.get("seconds", 20))
        await self._settle(seconds, seconds + 2)
        return f"paused {seconds:.0f}s"

    # -- helpers ----------------------------------------------------------
    @property
    def page(self):
        """The live page, for callers that only need to look at it (screenshots)."""
        return self._require_page()

    def _require_page(self):
        if self._page is None:
            raise RuntimeError("session is not open")
        return self._page

    async def _settle(self, low: float, high: float) -> None:
        if high < low:
            low, high = high, low
        await asyncio.sleep(self.rng.uniform(low, high))

    async def _human_move(self, x: float | None = None, y: float | None = None) -> None:
        page = self._page
        if page is None:
            return
        viewport = page.viewport_size or {"width": 1024, "height": 768}
        target_x = x if x is not None else self.rng.uniform(120, viewport["width"] - 120)
        target_y = y if y is not None else self.rng.uniform(120, viewport["height"] - 120)
        try:
            await page.mouse.move(target_x, target_y, steps=self.rng.randint(6, 18))
        except Exception:  # noqa: BLE001 - a failed hover is not a session failure
            pass


class RemoteWarmingSurface(PlaywrightWarmingSurface):
    """A workspace whose browser already runs in its own warming container.

    The cloudspace start path picks this class instead of the local one when
    ``cloud_container.enabled()`` is true; that hook is added separately, so this
    class only owns the attach half.  Nothing here launches or kills a browser:
    the container keeps the profile, the proxy and the exit address, and an ops
    process that loses its CDP connection must not take the container down.
    """

    def __init__(
        self,
        *,
        url: str,
        profile_dir: Path | None = None,
        context_options: dict[str, Any] | None = None,
        launch_args: list[str] | None = None,
        **kwargs: Any,
    ) -> None:
        if not url:
            raise ValueError("RemoteWarmingSurface needs a CDP url")
        super().__init__(
            # The base class needs these three; this surface never launches, so
            # only the URL carries meaning and the profile stays in the container.
            profile_dir=Path(profile_dir) if profile_dir is not None else Path("."),
            context_options=context_options or {},
            launch_args=launch_args or [],
            **kwargs,
        )
        self.url = url
        self._browser: Any = None

    async def _start_playwright(self) -> Any:
        from playwright.async_api import async_playwright  # imported lazily on purpose

        return await async_playwright().start()

    async def open_session(self) -> None:
        self._playwright = await self._start_playwright()
        self._browser = await self._playwright.chromium.connect_over_cdp(self.url)
        contexts = list(getattr(self._browser, "contexts", None) or [])
        if contexts:
            self._context = contexts[0]
        else:
            # A freshly started container has one default context with one
            # about:blank page; a bare Chromium may have neither.
            self._context = await self._browser.new_context()
        self._context.set_default_timeout(20_000)
        if self.init_script:
            await self._context.add_init_script(self.init_script)
        pages = list(getattr(self._context, "pages", None) or [])
        self._page = pages[0] if pages else await self._context.new_page()
        for page in pages:
            await self._apply_profile(page)
        self._context.on("page", lambda page: asyncio.create_task(self._apply_profile(page)))
        await self._goto_home()
        if not self.interactive:
            await self._settle(1.5, 3.5)
            await self._assert_logged_in()

    async def close(self) -> None:
        """Drop the CDP connection; leave the container exactly as it was.

        ``Browser.close`` on a connected browser closes only the transport, but
        ``context.close`` would close the container's real context — its pages
        and its cookies.  So the context is never closed from here.
        """
        browser, self._browser = self._browser, None
        playwright, self._playwright = self._playwright, None
        self._context = self._page = None
        for closer in (
            getattr(browser, "close", None),
            getattr(playwright, "stop", None),
        ):
            if closer is None:
                continue
            try:
                await closer()
            except Exception:  # noqa: BLE001 - closing must never mask the outcome
                pass


class FacebookWarmingSurface(PlaywrightWarmingSurface):
    """Facebook Home / Reels: same lifecycle, its own selectors.

    Facebook has no ``data-e2e`` markers, so the selectors are ARIA roles.  Every
    lookup is optional: a logged-out profile that lands on the login wall raises
    ``LoginRequired`` at open — that is the honest outcome, not a silent session
    that watches a login form for three minutes.
    """

    def __init__(self, **kwargs: Any) -> None:
        kwargs.setdefault("home_url", "https://www.facebook.com/")
        super().__init__(**kwargs)

    async def _assert_logged_in(self) -> None:
        page = self._require_page()
        if "/login" in (page.url or "").split("?")[0]:
            raise LoginRequired("redirected to /login")
        wall = page.locator('[data-testid="royal_login_button"], input[name="email"][type="text"]')
        if await wall.count() and await wall.first.is_visible():
            raise LoginRequired("login form visible")

    async def _browse_feed(self, params: dict[str, Any]) -> str:
        page = self._require_page()
        low = int(params.get("dwell_min_ms", 1200))
        high = int(params.get("dwell_max_ms", 6000))
        scrolls = int(params.get("scrolls", 3))
        for _ in range(max(1, scrolls)):
            await self._human_move()
            await page.mouse.wheel(0, self.rng.randint(380, 820))
            await self._settle(min(low, high) / 1000, max(low, high) / 1000)
        return f"scrolled {max(1, scrolls)}x"

    async def _like(self, params: dict[str, Any]) -> str:
        page = self._require_page()
        button = page.locator(
            '[role="button"][aria-label="Like"], [role="button"][aria-label="赞"], '
            '[role="button"][aria-label*="Like" i]'
        )
        if not await button.count():
            return "no like control on page"
        target = button.first
        box = await target.bounding_box()
        if not box:
            return "like control not visible"
        await self._human_move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        await target.click()
        await self._settle(0.4, 1.2)
        return "liked"

    async def item_signals(self) -> dict[str, Any]:
        page = self._require_page()
        try:
            return await page.evaluate(
                """() => {
                  const text = (el) => (el && el.innerText || '').trim();
                  const post = document.querySelector('[role="article"]');
                  const author = post && post.querySelector('h3 a, h4 a, strong a');
                  return {
                    text: post ? text(post).slice(0, 400) : '',
                    hashtags: [...document.querySelectorAll('a[href*="/hashtag/"]')].map(a => a.innerText.trim()).filter(Boolean),
                    author_handle: text(author),
                    author_name: text(author),
                  };
                }"""
            ) or {}
        except Exception:  # noqa: BLE001
            return {}
