"""Run a Cloud Workspace script against its active browser tab."""
from __future__ import annotations

import asyncio
import random
import re
import time
from dataclasses import dataclass
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit

from playwright.async_api import Error as BrowserError, Page

from app.automations import WarmingScript
from app.targeting import ItemSignals, Targeter
from app.warming_runner import LoginRequired, is_login_path


@dataclass(frozen=True)
class ExecutionResult:
    status: Literal["succeeded", "failed", "needs_login", "stopped"]
    error: str
    items: int
    likes: int


class ExecutionSurface(Protocol):
    _page: Page | None

    async def _assert_logged_in(self) -> None: ...


@dataclass(frozen=True)
class Feed:
    url: str
    kind: Literal["tiktok", "home", "reels"]
    roots: str


_FEEDS = {
    "tiktok-web-warmup": Feed(
        "https://www.tiktok.com/foryou",
        "tiktok",
        '[data-e2e="recommend-list-item-container"], [data-e2e="feed-video"], article',
    ),
    "facebook-web-home-warmup": Feed("https://www.facebook.com/", "home", '[role="article"], article'),
    "facebook-web-reels-warmup": Feed(
        "https://www.facebook.com/reels/",
        "reels",
        '[data-reel-id], [data-testid="reel"], [role="article"], article',
    ),
}
_POLL_SECONDS = 0.1
_VERIFICATION = (
    'iframe[src*="captcha" i]', 'iframe[src*="verify" i]',
    '#captcha-verify-image', '.captcha_verify_container', '[class*="captcha-verify"]',
    '[class*="secsdk-captcha"]', '[data-e2e="captcha"]', 'input[autocomplete="one-time-code"]',
    '[role="dialog"][aria-label*="verification" i]',
)
_VERIFICATION_PATHS = {"checkpoint", "challenge", "captcha", "verify", "verification", "two_factor"}
_VERIFICATION_REQUIRED = "verification required. Complete verification in the workspace browser."
_LOGIN_WALL = (
    '[data-e2e="login-button"]', '[data-e2e="login-modal"]', '[data-testid="royal_login_button"]',
    'input[name="email"][type="text"]',
)


@dataclass(frozen=True)
class Item:
    key: str
    ready: bool
    media: str
    signals: ItemSignals
    reaction: Literal["liked", "unliked", "unknown"]


_FEED_DOM = r"""({kind, roots, operation, expected, verification, loginWall}) => {
    const displayed = el => !!el?.getClientRects().length &&
        getComputedStyle(el).visibility === 'visible';
    const areaInView = el => {
        if (!displayed(el)) return 0;
        const r = el.getBoundingClientRect();
        return Math.max(0, Math.min(innerWidth, r.right) - Math.max(0, r.left)) *
               Math.max(0, Math.min(innerHeight, r.bottom) - Math.max(0, r.top));
    };
    if ([...document.querySelectorAll(verification)].some(displayed)) return {verification: true};
    if ([...document.querySelectorAll(loginWall)].some(displayed)) return {login: true};

    const rootList = [...document.querySelectorAll(roots)].filter(root =>
        !root.parentElement.closest(roots) &&
        (kind !== 'home' || !document.querySelector('[role="feed"]') || root.closest('[role="feed"]')));
    const distanceToCenter = root => {
        const box = root.getBoundingClientRect();
        return Math.max(box.top - innerHeight / 2, innerHeight / 2 - box.bottom, 0);
    };
    const candidates = rootList.filter(root => areaInView(root) > 0);
    const active = candidates.sort((a, b) => kind === 'home'
        ? distanceToCenter(a) - distanceToCenter(b) || areaInView(b) - areaInView(a)
        : areaInView(b) - areaInView(a))[0];
    if (!active) return null;

    const all = selector => [...active.querySelectorAll(selector)].filter(el => el.closest(roots) === active);
    const first = selector => all(selector).find(displayed);
    const visibleText = el => (el?.innerText || '').trim();
    const links = all('a[href]');
    const video = first('video');
    const pathOf = link => new URL(link.href, location.href).pathname;
    const permalink = links.find(link => {
        const url = new URL(link.href, location.href);
        if (url.origin !== location.origin) return false;
        if (kind === 'tiktok') return /^\/@[^/]+\/video\/[^/]+/.test(url.pathname);
        return /\/(posts|reel|videos)\/[^/]+/.test(url.pathname) ||
            /^(\/permalink\.php|\/story\.php)$/.test(url.pathname) && url.searchParams.has('story_fbid');
    });
    const reel = kind === 'reels' || !!active.getAttribute('data-reel-id') ||
        !!permalink && /\/reel\//.test(pathOf(permalink));
    const permalinkUrl = permalink && new URL(permalink.href);
    const key = (['data-item-id', 'data-video-id', 'data-reel-id', 'data-post-id']
        .map(name => active.getAttribute(name)).find(Boolean)) ||
        (permalinkUrl && (permalinkUrl.searchParams.get('story_fbid') || permalinkUrl.pathname)) ||
        (video?.currentSrc && !/^(blob|data):/.test(video.currentSrc) ? video.currentSrc : '');

    const body = first(kind === 'tiktok'
        ? '[data-e2e="browse-video-desc"], [data-e2e="video-desc"]'
        : '[data-ad-preview="message"], [data-ad-comet-preview="message"], [data-testid="post_message"]');
    const text = visibleText(body);
    const author = first(kind === 'tiktok'
        ? 'a[href^="/@"], [data-e2e="browse-username"]'
        : 'h2 a, h3 a, h4 a, strong a, [data-testid="post_author"]');
    const displayName = first('[data-e2e="browse-nickname"], [data-e2e="author-nickname"]');
    const authorPath = author?.href ? pathOf(author) : '';
    const signals = {
        text,
        hashtags: [...new Set([
            ...all('a[href*="/tag/"], a[href*="/hashtag/"]').filter(displayed).map(visibleText),
            ...(text.match(/#[\p{L}\p{M}\p{N}_]+/gu) || []),
        ])],
        author_handle: kind === 'tiktok' ? (authorPath.split('/')[1] || visibleText(author)) : '',
        author_name: visibleText(displayName || author),
    };

    const photo = first('a[href*="/photo/"] img, a[href*="/photos/"] img, a[href*="photo.php"] img, [data-testid="post_photo"] img');
    const external = links.find(link => {
        const url = new URL(link.href, location.href);
        return displayed(link) && (/^https?:$/.test(url.protocol) && url.origin !== location.origin ||
            url.pathname === '/l.php' && url.searchParams.has('u'));
    });
    const media = reel ? 'reel' : video || kind === 'tiktok' ? 'video'
        : photo ? 'photo' : external ? 'link' : text ? 'text' : 'unknown';
    const rendered = media === 'video' || media === 'reel'
        ? video?.readyState >= 2 && video.videoWidth > 0
        : media === 'photo' ? photo.complete && photo.naturalWidth > 0 : media !== 'unknown';

    const likeLabels = ['like', '赞', 'me gusta'];
    const unlikeLabels = ['unlike', 'remove like', '取消赞', 'ya no me gusta', 'quitar me gusta'];
    const label = el => (el.getAttribute('aria-label') || el.getAttribute('title') || visibleText(el))
        .trim().toLowerCase();
    const controls = all('button, [role="button"]').filter(el => displayed(el) && (
        el.matches('[data-e2e="like-button"], [data-e2e="like-icon"]') || el.querySelector('[data-e2e="like-icon"]') ||
        likeLabels.includes(label(el)) || unlikeLabels.includes(label(el))));
    const button = controls.length === 1 ? controls[0] : null;
    let reaction = 'unknown';
    if (button) {
        const pressed = button.getAttribute('aria-pressed');
        if (pressed === 'true' || unlikeLabels.includes(label(button))) reaction = 'liked';
        else if (pressed === 'false' || likeLabels.includes(label(button))) reaction = 'unliked';
    }

    if (operation === 'advance') {
        if (key !== expected) return {advance: 'moved'};
        const next = rootList.slice(rootList.indexOf(active) + 1).find(displayed);
        if (next) {
            next.scrollIntoView({block: 'center', behavior: 'instant'});
            return {advance: 'moved'};
        }
        if (kind === 'home') {
            let scroller = active.parentElement;
            while (scroller && !(scroller.scrollHeight > scroller.clientHeight &&
                    /auto|scroll/.test(getComputedStyle(scroller).overflowY))) {
                scroller = scroller.parentElement;
            }
            (scroller || document.scrollingElement).scrollBy(0, innerHeight * 0.8);
            return {advance: 'moved'};
        }
        return {advance: 'keyboard'};
    }

    if (operation === 'like') {
        if (key !== expected.key || media !== expected.media || !rendered || reaction !== 'unliked' ||
                button.matches(':disabled, [aria-disabled="true"]') ||
                Object.keys(signals).some(field => JSON.stringify(signals[field]) !== JSON.stringify(expected.signals[field]))) {
            return {clicked: false};
        }
        const rect = button.getBoundingClientRect();
        const hit = document.elementFromPoint(rect.left + rect.width / 2, rect.top + rect.height / 2);
        if (!button.contains(hit)) return {clicked: false};
        button.click();
        return {clicked: true};
    }

    return {key, ready: !!key && !!rendered, media, signals, reaction};
}"""


class FeedPage:
    def __init__(self, surface: ExecutionSurface, page: Page, feed: Feed, url: str) -> None:
        self.surface = surface
        self.page = page
        self.feed = feed
        self.url = url
        self.destination = urlsplit(url)

    async def check_access(self) -> None:
        parts = urlsplit(self.page.url)
        if _VERIFICATION_PATHS.intersection(parts.path.lower().split("/")):
            raise LoginRequired(_VERIFICATION_REQUIRED)
        if await self.page.locator(", ".join(f"{selector}:visible" for selector in _VERIFICATION)).count():
            raise LoginRequired(_VERIFICATION_REQUIRED)
        if is_login_path(self.page.url) or parts.path.lower() == "/login.php":
            raise LoginRequired("redirected to login. Sign in in the workspace browser.")
        await self.surface._assert_logged_in()

    async def open(self) -> None:
        if self.same_site():
            await self.check_access()
        if self.page.url != self.url:
            await self.page.goto(self.url, wait_until="domcontentloaded")
        await self.check_access()
        if not self.in_feed():
            raise RuntimeError("browser did not open the selected feed")

    def same_site(self) -> bool:
        parts = urlsplit(self.page.url)
        return (parts.scheme, parts.netloc) == (self.destination.scheme, self.destination.netloc)

    def in_feed(self) -> bool:
        path = urlsplit(self.page.url).path.rstrip("/")
        return self.same_site() and (
            path == self.destination.path.rstrip("/") or (
                self.destination.path == "/reels/" and re.fullmatch(r"/reel/[^/]+", path) is not None
            )
        )

    async def evaluate(self, operation: str, expected: Any = None) -> dict[str, Any]:
        await self.check_access()
        if not self.in_feed():
            raise RuntimeError("browser left the selected feed")
        result = await self.page.evaluate(_FEED_DOM, {
            "kind": self.feed.kind, "roots": self.feed.roots, "operation": operation, "expected": expected,
            "verification": ", ".join(_VERIFICATION), "loginWall": ", ".join(_LOGIN_WALL),
        }) or {}
        if result.get("verification"):
            raise LoginRequired(_VERIFICATION_REQUIRED)
        if result.get("login"):
            raise LoginRequired("login prompt visible. Sign in in the workspace browser.")
        return result

    async def read(self) -> Item | None:
        raw = await self.evaluate("read")
        if not raw:
            return None
        return Item(raw["key"], raw["ready"], raw["media"], ItemSignals.from_mapping(raw["signals"]), raw["reaction"])

    async def advance(self, current: Item | None) -> None:
        if current is not None and (await self.evaluate("advance", current.key)).get("advance") == "keyboard":
            await self.page.keyboard.press("ArrowDown")

    async def like(self, item: Item) -> bool:
        result = await self.evaluate("like", {
            "key": item.key, "media": item.media, "signals": {
                "text": item.signals.text, "hashtags": item.signals.hashtags,
                "author_name": item.signals.author_name, "author_handle": item.signals.author_handle,
            },
        })
        return bool(result.get("clicked"))


async def _wait_for_item(feed: FeedPage, seen: set[str]) -> Item:
    while True:
        current = await feed.read()
        if current and current.ready and current.key not in seen:
            return current
        await asyncio.sleep(_POLL_SECONDS)


async def _dwell(feed: FeedPage, item: Item, until: float) -> Item | None:
    while True:
        current = await feed.read()
        if not current or not current.ready or current.key != item.key:
            return None
        remaining = until - time.monotonic()
        if remaining <= 0:
            return current
        await asyncio.sleep(min(_POLL_SECONDS, remaining))


async def _confirm_like(feed: FeedPage, item: Item) -> bool:
    if not await feed.like(item):
        return False
    while True:
        current = await feed.read()
        if not current or current.key != item.key:
            return False
        if current.reaction == "liked":
            return True
        await asyncio.sleep(_POLL_SECONDS)


async def drive(
    script: WarmingScript, surface: ExecutionSurface, *, deadline: float, rng: random.Random,
    home_url: str | None = None,
) -> ExecutionResult:
    """Drive an open tab until the absolute monotonic deadline or script limits."""
    page = surface._page
    if page is None:
        return ExecutionResult("failed", "workspace browser is not open", 0, 0)
    spec = _FEEDS[script.script_id]
    url = home_url or ("https://www.tiktok.com/following" if script.config.get("feed") == "following" else spec.url)
    feed = FeedPage(surface, page, spec, url)
    deadline = min(deadline, time.monotonic() + script.max_duration_seconds)
    transition = script.config["transitionTimeoutSeconds"]
    failure_limit = script.config["maxConsecutiveLoadFailures"]
    low, high = sorted(script.dwell_seconds())
    allowlist = script.config.get("likeContentTypes")
    targeter = Targeter.from_config({
        **script.config,
        "targetRules": [
            {**rule, "authorDisplayNames": rule.get("publisherNames", rule.get("authorDisplayNames", []))}
            for rule in script.config["targetRules"]
        ],
    })
    seen: set[str] = set()
    likes = 0

    async def visit() -> str:
        nonlocal likes
        opened = False
        advance_from = None
        consecutive_failures = 0

        async def load() -> Item:
            nonlocal opened
            if not opened:
                await feed.open()
                opened = True
            if consecutive_failures:
                current = await feed.read()
                if current and (not current.ready or current.key in seen):
                    await feed.advance(current)
            elif advance_from is not None:
                await feed.advance(advance_from)
            return await _wait_for_item(feed, seen)

        while len(seen) < script.max_items and time.monotonic() < deadline:
            try:
                item = await asyncio.wait_for(load(), timeout=transition)
                advance_from = None
                item = await _dwell(feed, item, time.monotonic() + rng.uniform(low, high))
                if item is None:
                    raise asyncio.TimeoutError
            except (asyncio.TimeoutError, BrowserError):
                if page.is_closed():
                    return "workspace browser closed"
                consecutive_failures += 1
                if consecutive_failures >= failure_limit:
                    return f"{consecutive_failures} consecutive item load or transition failures"
                continue

            consecutive_failures = 0
            advance_from = item
            seen.add(item.key)
            if likes >= script.max_likes or item.reaction != "unliked" or (
                allowlist is not None and item.media not in allowlist
            ):
                continue
            verdict = targeter.judge(item.signals)
            if verdict.excluded or not script.decide_like(targeted=verdict.targeted, rng=rng):
                continue
            try:
                if await asyncio.wait_for(_confirm_like(feed, item), timeout=transition):
                    likes += 1
            except asyncio.TimeoutError:
                pass
        return ""

    error = ""
    try:
        error = await asyncio.wait_for(visit(), timeout=max(0.0, deadline - time.monotonic()))
    except asyncio.CancelledError:
        return ExecutionResult("stopped", "", len(seen), likes)
    except asyncio.TimeoutError:
        pass
    except LoginRequired as exc:
        return ExecutionResult("needs_login", str(exc) or "Sign in in the workspace browser.", len(seen), likes)
    except BrowserError:
        error = "Workspace browser closed" if page.is_closed() else "Workspace browser could not complete the operation"
    except RuntimeError as exc:
        error = str(exc)
    return ExecutionResult("failed" if error else "succeeded", error, len(seen), likes)
