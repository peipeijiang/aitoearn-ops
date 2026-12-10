"""Run a Cloud Workspace script against its active browser tab."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import random
import re
import time
from dataclasses import dataclass
from typing import Any, Callable, Literal, Protocol, Sequence
from urllib.parse import urlsplit

from playwright.async_api import Error as BrowserError, Page

from app.automations import WarmingScript
from app.targeting import ItemSignals, Targeter

logger = logging.getLogger(__name__)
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
    likeable: bool = True


# Why one watched item was not liked.  ``None`` always means the like landed, so
# every stored row with ``liked=0`` carries exactly one of these values.
SKIP_REASONS = (
    "not_likeable",      # no like rail mounted (skeleton, ad, LIVE card, no overlay)
    "max_likes_reached", # the run's own cap, including maxLikes=0 (browse only)
    "already_liked",     # the control already reads as liked, or has no readable state
    "not_allowlisted",   # likeContentTypes does not cover this media type
    "excluded",          # an excluded keyword vetoed the item
    "dice_miss",         # the like-probability roll said no
    "not_confirmed",     # the click never became a confirmed like
)


def skip_reason(
    *, item_likeable: bool, reaction: str, likes: int, max_likes: int,
    allowlist: Sequence[str] | None = None, media: str = "",
    excluded: bool = False, dice: bool = True, confirmed: bool = True,
) -> str | None:
    """The gate that stopped a like, in the order the driver checks them.

    Pure on purpose: the reason table is the part worth testing, and it can be
    tested without a browser.  A gate the driver has not reached yet keeps its
    permissive default (``excluded=False``, ``dice=True``, ``confirmed=True``),
    so asking about an earlier gate never pretends the later ones passed.
    """
    if not item_likeable:
        return "not_likeable"
    if likes >= max_likes:
        return "max_likes_reached"
    if reaction != "unliked":
        return "already_liked"
    if allowlist is not None and media not in allowlist:
        return "not_allowlisted"
    if excluded:
        return "excluded"
    if not dice:
        return "dice_miss"
    if not confirmed:
        return "not_confirmed"
    return None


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

    // A root can wrap other roots (TikTok nests [data-e2e="feed-video"] inside
    // the item container), so accept any owner that lives inside the active
    // item and only exclude elements belonging to a sibling item.
    const all = selector => [...active.querySelectorAll(selector)].filter(el => {
        const owner = el.closest(roots);
        return owner === active || (owner !== null && active.contains(owner));
    });
    const first = selector => all(selector).find(displayed);
    const visibleText = el => (el?.innerText || '').trim();
    const links = all('a[href]');
    // New TikTok feeds mount one shared player in the anchoring column and
    // reuse it for every item, so fall back to that player when the item
    // container itself holds no <video>.
    const local = first('video');
    const shared = document.querySelector('[data-e2e="anchoring-player-column"] video') ||
        [...document.querySelectorAll('video')].find(displayed);
    const video = local || (shared && displayed(shared) ? shared : null);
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
    // TikTok's 2026 feed no longer renders per-item permalink anchors, so the
    // blob src the player mints for each video is the last stable identity.
    const key = (['data-item-id', 'data-video-id', 'data-reel-id', 'data-post-id']
        .map(name => active.getAttribute(name)).find(Boolean)) ||
        (permalinkUrl && (permalinkUrl.searchParams.get('story_fbid') || permalinkUrl.pathname)) ||
        (video?.currentSrc && !/^data:/.test(video.currentSrc) ? video.currentSrc.split('#')[0] : '');

    const descSelector = kind === 'tiktok'
        ? '[data-e2e="browse-video-desc"], [data-e2e="video-desc"]'
        : '[data-ad-preview="message"], [data-ad-comet-preview="message"], [data-testid="post_message"]';
    const body = first(descSelector) ||
        (kind === 'tiktok' ? [...document.querySelectorAll(descSelector)].find(displayed) : null);
    const text = visibleText(body) ||
        (active.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 300);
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
    // A shared player mints one blob URL reused by every item, so prefer the
    // item's own author + caption over the video source as its identity.
    const itemKey = (permalinkUrl && (permalinkUrl.searchParams.get('story_fbid') || permalinkUrl.pathname)) ||
        (signals.author_handle || signals.author_name
            ? `${signals.author_handle || signals.author_name}|${text.slice(0, 80)}`
            : key);

    const photo = first('a[href*="/photo/"] img, a[href*="/photos/"] img, a[href*="photo.php"] img, [data-testid="post_photo"] img');
    const external = links.find(link => {
        const url = new URL(link.href, location.href);
        return displayed(link) && (/^https?:$/.test(url.protocol) && url.origin !== location.origin ||
            url.pathname === '/l.php' && url.searchParams.has('u'));
    });
    const media = reel ? 'reel' : video || kind === 'tiktok' ? 'video'
        : photo ? 'photo' : external ? 'link' : text ? 'text' : 'unknown';
    // TikTok mounts the shared player long before the item overlay (author,
    // caption, action bar) hydrates; a skeleton item is playable but cannot be
    // liked, so readiness for TikTok also requires the action bar.
    const railNodes = [...document.querySelectorAll('[data-e2e="like-icon"], [data-key-interaction="action_like"]')];
    // Some layouts keep the rail mounted but collapsed until hover, so presence
    // is enough to allow a like attempt; the click itself still hit-tests.
    const railFallback = all('[data-e2e="like-icon"], [data-key-interaction="action_like"]').find(displayed) ||
        railNodes.find(displayed) || railNodes[0];
    const playable = media === 'video' || media === 'reel'
        ? video?.readyState >= 2 && video.videoWidth > 0
        : media === 'photo' ? photo.complete && photo.naturalWidth > 0 : media !== 'unknown';
    // Ads, LIVE cards and the first skeleton frame render no like rail. Waiting
    // for one stalled entire runs, so readiness needs a playable item with an
    // identity; a missing rail only means this item cannot be liked.
    const rendered = playable && !!itemKey;

    const likeLabels = ['like', '赞', 'me gusta'];
    const unlikeLabels = ['unlike', 'remove like', '取消赞', 'ya no me gusta', 'quitar me gusta'];
    const label = el => (el.getAttribute('aria-label') || el.getAttribute('title') || visibleText(el))
        .trim().toLowerCase();
    const controls = all('button, [role="button"]').filter(el => displayed(el) && (
        el.matches('[data-e2e="like-button"], [data-e2e="like-icon"]') || el.querySelector('[data-e2e="like-icon"]') ||
        likeLabels.includes(label(el)) || unlikeLabels.includes(label(el))));
    // The action rail can live outside the item root (TikTok reuses one player
    // column), so fall back to the single visible like control on the page.
    const railLikes = [...document.querySelectorAll('[data-e2e="like-icon"], [data-key-interaction="action_like"]')]
        .filter(displayed);
    // The like icon is a child of the pressable button; aria-pressed lives on
    // an ancestor, so walk up before reading the reaction.
    const pressable = el => {
        let node = el;
        for (let i = 0; i < 4 && node; i += 1, node = node.parentElement) {
            if (node.matches('button, [role="button"], [aria-pressed]')) return node;
        }
        return el;
    };
    // Older layouts (and the smoke fixture) mark the button with an aria-label
    // instead of a data-e2e hook; a single visible Like button is the rail.
    const railControl = railFallback || controls[0] || null;
    const railButton = railControl ? pressable(railControl) : null;
    const button = controls.length === 1 ? controls[0]
        : controls.length === 0 && railLikes.length === 1 ? pressable(railLikes[0])
        : controls.length === 0 ? railButton : null;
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
        const x = rect.left + rect.width / 2, y = rect.top + rect.height / 2;
        const hit = document.elementFromPoint(x, y);
        if (!button.contains(hit)) return {clicked: false};
        return {clicked: true, x, y, pressed: button.getAttribute('aria-pressed')};
    }

    return {key: itemKey, ready: !!itemKey && !!rendered, likeable: !!itemKey && !!rendered && (kind !== 'tiktok' || !!railControl), media, signals, reaction};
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
        return Item(raw["key"], raw["ready"], raw["media"], ItemSignals.from_mapping(raw["signals"]),
                    raw["reaction"], bool(raw.get("likeable", raw["ready"])))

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
        if not result.get("clicked"):
            return False
        x, y = result.get("x"), result.get("y")
        # Exactly one click: a real pointer click.  Calling button.click() as
        # well toggles the like twice (the request fires twice) and lands back
        # on unliked.
        await self.page.mouse.move(x, y, steps=6)
        await self.page.mouse.click(x, y)
        return True


async def _describe_stall(feed: FeedPage) -> str:
    """Say what the feed was showing when a load or dwell timed out."""
    try:
        current = await asyncio.wait_for(feed.read(), timeout=2)
    except Exception:  # noqa: BLE001 - diagnostics must never mask the failure
        return ""
    if current is None:
        return " (no feed item visible)"
    return f" (last item media={current.media}, ready={current.ready}, likeable={current.likeable})"


async def _wait_for_item(feed: FeedPage, seen: set[str], *, repeat_after: float = 3.0) -> Item:
    """Wait for an unseen ready item, but never wedge on a repeat.

    Ads and LIVE cards can come back with the same key and a feed that keeps
    them on screen would otherwise burn the transition budget twice and fail
    the run; after `repeat_after` seconds the same ready item is handed back so
    the caller can scroll past it.
    """
    started = time.monotonic()
    last_key = ""
    while True:
        current = await feed.read()
        if current and current.ready:
            if current.key not in seen:
                return current
            if current.key != last_key:
                last_key, started = current.key, time.monotonic()
            elif time.monotonic() - started >= repeat_after:
                return current
        await asyncio.sleep(_POLL_SECONDS)


async def _dwell(feed: FeedPage, item: Item, until: float) -> tuple[Item | None, bool]:
    """Watch one item for the dwell window.

    A video that buffers for a moment is not the feed advancing, so readiness
    is allowed to drop and come back; only a different key ends the dwell.
    TikTok also autoplays into the next video when one ends, which is the feed
    moving on rather than a dead page, so the caller is told which happened.
    """
    latest = item
    while True:
        current = await feed.read()
        if not current or current.key != item.key:
            return latest, True
        if current.ready:
            latest = current
        remaining = until - time.monotonic()
        if remaining <= 0:
            # A buffer stall at the end of a watch is not a dead feed: the item
            # was read, so hand it back and let the next load advance.
            return latest, False
        await asyncio.sleep(min(_POLL_SECONDS, remaining))


async def _prime_actions(feed: FeedPage, budget: float) -> float | None:
    """Linger on the first video until the action rail hydrates.

    On a cold start through a residential exit the like control mounts about a
    minute in. A session whose every dwell is 8-28s would never reach it, so
    every like decision would be "this item cannot be liked". Waiting once, on
    the first video, is what makes a human-paced session able to like at all.
    Matching what the rail needs is cheaper than stretching every watch.
    """
    started = time.monotonic()
    while time.monotonic() - started < budget:
        try:
            current = await feed.read()
        except BrowserError:
            return None
        if current and current.likeable:
            return time.monotonic() - started
        await asyncio.sleep(_POLL_SECONDS)
    return None


def _sample_dwell(rng: random.Random, low: float, high: float) -> float:
    """Pick a watch time the way a person scrolls: mostly short, rarely long."""
    span = max(0.0, high - low)
    roll = rng.random()
    if roll < 0.65:
        share = rng.uniform(0.0, 0.3)
    elif roll < 0.92:
        share = rng.uniform(0.3, 0.7)
    else:
        share = rng.uniform(0.7, 1.0)
    return low + span * share


async def _confirm_like(feed: FeedPage, item: Item, budget: float = 8.0) -> bool:
    digg: list[str] = []

    def on_response(response: Any) -> None:
        if "/digg" in response.url:
            digg.append(f"{response.status} {response.url.split('?')[0]}")

    feed.page.on("response", on_response)
    try:
        return await _confirm_like_inner(feed, item, digg, budget)
    finally:
        feed.page.remove_listener("response", on_response)


async def _confirm_like_inner(feed: FeedPage, item: Item, digg: list[str], budget: float) -> bool:
    clicked = await feed.like(item)
    logger.info("like attempt key=%s media=%s clicked=%s reaction=%s",
                item.key[-40:], item.media, clicked, item.reaction)
    if not clicked:
        return False
    ends = time.monotonic() + budget
    while time.monotonic() < ends:
        current = await feed.read()
        if not current or current.key != item.key:
            return False
        logger.info("like poll key=%s reaction=%s digg=%s", current.key[-40:], current.reaction, digg[-2:])
        if current.reaction == "liked":
            return True
        await asyncio.sleep(_POLL_SECONDS)
    return False


async def drive(
    script: WarmingScript, surface: ExecutionSurface, *, deadline: float, rng: random.Random,
    home_url: str | None = None, record: Callable[[dict[str, Any]], None] | None = None,
) -> ExecutionResult:
    """Drive an open tab until the absolute monotonic deadline or script limits.

    ``record`` is handed one row per watched item the moment that item's outcome
    is known, so a run that is stopped or fails mid-way still keeps everything it
    already looked at.  The caller stores the rows; ``items_done``/``likes_done``
    are then counted from them instead of from this function's return value.
    """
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
    rows = 0
    # Cold start on a residential exit takes ~1 min before the overlay mounts.
    first_budget = max(transition, 120.0)

    def reason_of(item: Item, **gates: Any) -> str | None:
        return skip_reason(
            item_likeable=item.likeable, reaction=item.reaction, likes=likes,
            max_likes=script.max_likes, allowlist=allowlist, media=item.media, **gates,
        )

    def remember(item: Item, dwell_ms: int, reason: str | None) -> None:
        """Hand one finished item to the caller's store, as it finishes."""
        nonlocal rows
        if record is None:
            return
        rows += 1
        try:
            record({
                "seq": rows,
                "item_key": item.key,
                "author": item.signals.author_handle or item.signals.author_name,
                "text": item.signals.text,
                "dwell_ms": dwell_ms,
                "likeable": item.likeable,
                "liked": reason is None,
                "skipped_reason": reason,
            })
        except Exception:  # noqa: BLE001 - a lost row must not end the run
            logger.warning("could not record watched item %s", item.key[-40:], exc_info=True)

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
                # Only worth priming when the session is long enough to spend a
                # minute on the first video; short proofs would starve instead.
                remaining = deadline - time.monotonic()
                if script.max_likes and remaining > 120:
                    primed = await _prime_actions(feed, min(70.0, first_budget, remaining - 60))
                    logger.info("action rail ready after %s",
                                "never" if primed is None else f"{primed:.1f}s")
            if consecutive_failures:
                current = await feed.read()
                if current and (not current.ready or current.key in seen):
                    await feed.advance(current)
            elif advance_from is not None:
                await feed.advance(advance_from)
            return await _wait_for_item(feed, seen)

        while len(seen) < script.max_items and time.monotonic() < deadline:
            try:
                item = await asyncio.wait_for(load(), timeout=first_budget if not seen else transition)
                advance_from = None
                dwell = _sample_dwell(rng, low, high)
                watching = time.monotonic()
                item, autoplayed = await _dwell(feed, item, watching + dwell)
                watched_ms = int((time.monotonic() - watching) * 1000)
                if item is None:
                    raise asyncio.TimeoutError
                if autoplayed:
                    # The feed advanced by itself: count what was watched and
                    # pick up the item already on screen instead of scrolling.
                    # No like was attempted, so the row says that plainly.
                    seen.add(item.key)
                    advance_from = None
                    logger.info("autoplay key=%s media=%s", item.key[-40:], item.media)
                    remember(item, watched_ms, "not_confirmed" if item.likeable else "not_likeable")
                    continue
            except (asyncio.TimeoutError, BrowserError) as exc:
                if page.is_closed():
                    return "workspace browser closed"
                if not seen:
                    return ("feed never rendered an actionable item"
                            + await _describe_stall(feed))
                consecutive_failures += 1
                if consecutive_failures >= failure_limit:
                    reason = f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__
                    return (
                        f"{consecutive_failures} consecutive item load or transition failures"
                        f" ({reason.strip()[:120]}){await _describe_stall(feed)}"
                    )
                continue

            consecutive_failures = 0
            if item.key in seen:
                await feed.advance(item)
                advance_from = None
                logger.info("repeat key=%s media=%s advanced", item.key[-40:], item.media)
                continue
            advance_from = item
            seen.add(item.key)
            logger.info("watched key=%s media=%s likeable=%s dwell=%.1fs",
                        item.key[-40:], item.media, item.likeable, dwell)
            # Each gate is asked in the order it is checked, and only the gates
            # actually reached are evaluated: judge() and decide_like() stay
            # behind the cheap checks so the RNG sees the same calls it always did.
            reason = reason_of(item)
            if reason is None:
                verdict = targeter.judge(item.signals)
                decided = not verdict.excluded and script.decide_like(targeted=verdict.targeted, rng=rng)
                reason = reason_of(item, excluded=verdict.excluded, dice=decided)
                if reason is None:
                    confirmed = False
                    try:
                        confirmed = await asyncio.wait_for(_confirm_like(feed, item), timeout=transition)
                    except asyncio.TimeoutError:
                        confirmed = False
                    if confirmed:
                        likes += 1
                    # Every earlier gate already passed, so the outcome is all that
                    # is left to explain. The chain must not be re-asked here: the
                    # confirmed like just consumed the last slot of the cap.
                    reason = None if confirmed else "not_confirmed"
            remember(item, watched_ms, reason)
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


_DOM_SNAPSHOT = """() => {
  const out = [];
  const seen = new Set();
  const LIKE = /like|贊|赞|いいね|좋아요|me gusta|j'aime|gef\u00e4llt|mi piace/i;
  const walk = (root, depth) => {
    if (depth > 6) return;
    for (const el of root.querySelectorAll('*')) {
      if (seen.has(el)) continue;
      seen.add(el);
      const aria = el.getAttribute && (el.getAttribute('aria-label') || '');
      const e2e = el.getAttribute && (el.getAttribute('data-e2e') || '');
      const cls = (el.className || '').toString();
      const r = el.getBoundingClientRect();
      const hit = (aria && LIKE.test(aria)) || (e2e && /like/i.test(e2e)) || /(^|[^a-z])like/i.test(cls);
      if (hit && r.width > 0 && r.height > 0) {
        const svg = el.querySelector('svg path');
        out.push({
          tag: el.tagName, cls: cls.slice(0, 60), aria: aria.slice(0, 60), e2e,
          text: (el.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 20),
          left: Math.round(r.left), top: Math.round(r.top),
          w: Math.round(r.width), h: Math.round(r.height),
          path: svg ? (svg.getAttribute('d') || '').slice(0, 120) : '',
        });
      }
      if (el.shadowRoot) walk(el.shadowRoot, depth + 1);
    }
  };
  walk(document, 0);
  const rail = [...document.querySelectorAll('div, span, a')]
    .map(el => ({el, r: el.getBoundingClientRect()}))
    .filter(({r}) => r.width > 20 && r.height > 20 && r.left > innerWidth * 0.78 &&
        r.top > innerHeight * 0.1 && r.bottom < innerHeight * 0.95)
    .sort((a, b) => a.r.top - b.r.top)
    .slice(0, 24)
    .map(({el, r}) => [el.tagName, (el.className || '').toString().slice(0, 40),
        el.getAttribute('aria-label'), el.getAttribute('data-e2e'),
        Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height),
        (el.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 14)]);
  return {
    candidates: out.slice(0, 40),
    rail,
    bodyBytes: (document.body.outerHTML || '').length,
    html: (document.body.outerHTML || ''),
  };
}"""


async def dom_diag(surface: Any, seconds: float = 8.0) -> dict[str, Any]:
    """Reload and report why the feed stayed empty: console, failed requests, WebGL."""
    page = surface._page
    events: list[dict[str, Any]] = []
    page.on("pageerror", lambda exc: events.append({"t": "error", "m": str(exc)[:200]}))
    page.on("console", lambda msg: events.append({"t": "console", "m": f"{msg.type}: {msg.text[:200]}"}))
    page.on("requestfailed", lambda req: events.append(
        {"t": "failed", "m": f"{req.url[:120]} :: {req.failure or ''}"[:220]}))
    calls: list[dict[str, Any]] = []

    async def _on_response(resp: Any) -> None:
        url = resp.url
        if "/api/" not in url and "/node/" not in url:
            return
        size = 0
        with contextlib.suppress(Exception):
            size = len(await resp.body())
        calls.append({"status": resp.status, "bytes": size,
                      "url": url.replace("https://www.tiktok.com", "")[:110]})

    page.on("response", _on_response)
    await page.reload(wait_until="domcontentloaded", timeout=45000)
    timeline: list[dict[str, Any]] = []
    for _ in range(int(seconds // 3)):
        await asyncio.sleep(3)
        timeline.append(await page.evaluate("""() => ({
          roots: document.querySelectorAll('[data-e2e="recommend-list-item-container"]').length,
          videos: document.querySelectorAll('video').length,
          rail: document.querySelectorAll('[data-e2e="like-icon"]').length,
          text: (document.body.innerText || '').replace(/\\s+/g, ' ').length,
        })"""))
    env = await page.evaluate("""() => {
      const c = document.createElement('canvas');
      const gl = c.getContext('webgl') || c.getContext('experimental-webgl');
      return {
        ua: navigator.userAgent,
        webdriver: navigator.webdriver,
        webgl: !!gl,
        renderer: gl ? (gl.getParameter(gl.getExtension('WEBGL_debug_renderer_info')?.UNMASKED_RENDERER_WEBGL || gl.RENDERER) || '') : '',
        roots: document.querySelectorAll('[data-e2e="recommend-list-item-container"], [data-e2e="feed-video"]').length,
        videos: document.querySelectorAll('video').length,
        canvases: document.querySelectorAll('canvas').length,
        body: (document.body.innerText || '').replace(/\s+/g, ' ').trim().slice(0, 200),
      };
    }""")
    probe: dict[str, Any] = {}
    urls = [c["url"] for c in calls if "eligibility" in c["url"]][:1]
    if urls:
        with contextlib.suppress(Exception):
            probe = await page.evaluate("""async (u) => {
              const r = await fetch(u, {credentials: 'include'});
              const t = await r.text();
              return {status: r.status, body: t.slice(0, 600)};
            }""", "https://www.tiktok.com" + urls[0])
    return {"url": page.url, "env": env, "timeline": timeline,
            "events": events[-8:], "calls": calls[:20], "probe": probe}


async def dom_snapshot(surface: Any, dest: Path) -> dict[str, Any]:
    """Save the tab's DOM and list every like-looking node, shadow roots included."""
    page = surface._page
    data = await page.evaluate(_DOM_SNAPSHOT) or {}
    html = data.pop("html", "") or ""
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(html, encoding="utf-8")
    return {"url": page.url, "path": str(dest), "bytes": len(html),
            "candidates": data.get("candidates", []), "rail": data.get("rail", [])}


async def feed_probe(surface: Any) -> dict[str, Any]:
    """Describe what the driver sees in the open tab, for support questions.

    Reads with the same DOM contract the loop uses, then adds the raw counts the
    contract depends on, so a key or readiness failure can be explained without
    attaching a debugger to the workspace browser.
    """
    page = surface._page
    spec = _FEEDS["tiktok-web-warmup"]
    if "facebook.com" in (page.url or ""):
        spec = _FEEDS["facebook-web-reels-warmup"] if "/reel" in page.url else _FEEDS["facebook-web-home-warmup"]
    read = await page.evaluate(_FEED_DOM, {
        "kind": spec.kind, "roots": spec.roots, "operation": "read", "expected": None,
        "verification": ", ".join(_VERIFICATION), "loginWall": ", ".join(_LOGIN_WALL),
    }) or {}
    facts = await page.evaluate("""() => {
      const roots = [...document.querySelectorAll('[data-e2e="recommend-list-item-container"], [data-e2e="feed-video"], article')];
      const videos = [...document.querySelectorAll('video')];
      return {
        roots: roots.length,
        anchors: document.querySelectorAll('a[href]').length,
        permalinks: document.querySelectorAll('a[href*="/video/"], a[href*="/reel/"]').length,
        likeButtons: document.querySelectorAll('[data-e2e*="like"], [role="button"][aria-label*="Like" i]').length,
        videos: videos.slice(0, 3).map(v => ({rs: v.readyState, w: v.videoWidth, ns: v.networkState})),
        text: (document.body.innerText || '').replace(/\\s+/g, ' ').slice(0, 160),
        rail: [...document.querySelectorAll('div, span, a')]
          .map(el => ({el, r: el.getBoundingClientRect()}))
          .filter(({el, r}) => r.width > 24 && r.height > 24 && r.left > innerWidth * 0.88 &&
              r.top > innerHeight * 0.2 && r.bottom < innerHeight * 0.9 && el.querySelector('svg'))
          .sort((a, b) => a.r.top - b.r.top)
          .slice(0, 10)
          .map(({el, r}) => [el.tagName, el.getAttribute('role'), el.getAttribute('aria-label'),
              el.getAttribute('data-e2e'), Math.round(r.left), Math.round(r.top),
              Math.round(r.width), Math.round(r.height),
              (el.textContent || '').replace(/\\s+/g, ' ').trim().slice(0, 12)]),
        buttons: document.querySelectorAll('button, [role="button"]').length,
        buttonHtml: [...document.querySelectorAll('button, [role="button"]')].slice(0, 6)
          .map(el => el.outerHTML.replace(/\\s+/g, ' ').slice(0, 150)),
        likeNodes: [...document.querySelectorAll('[data-e2e], button, [role="button"]')]
          .filter(el => /like|赞/i.test((el.getAttribute('data-e2e') || '') + ' ' + (el.getAttribute('aria-label') || '')))
          .slice(0, 8)
          .map(el => [el.tagName, el.getAttribute('data-e2e'), el.getAttribute('aria-label'),
                      el.getAttribute('aria-pressed'), (el.className || '').toString().slice(0, 40)]),
      };
    }""")
    return {"url": page.url, "read": read, "facts": facts}
