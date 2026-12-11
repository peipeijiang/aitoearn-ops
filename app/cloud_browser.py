"""Session controls for the persistent browser owned by cloudspace.LIVE."""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import re
import secrets
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, TypedDict
from urllib.parse import urlsplit

from playwright.async_api import Error as PlaywrightError

from app.cloud_network import has_external_relay, is_batch_route
from app.cloud_proxy_routes import PinnedRoute, ProxyRouteError, get_route
from app.proxy_bridge import LocalProxyBridge, parse_proxy_config

logger = logging.getLogger(__name__)


async def attach_pinned_proxy(space: dict[str, Any], surface: Any) -> PinnedRoute | LocalProxyBridge | None:
    network = space.get("proxy") or {}
    route_id = network.get("id")
    if network.get("type") == "proxy" and is_batch_route(route_id):
        pinned = PinnedRoute(await asyncio.to_thread(get_route, route_id))
        surface.proxy = await pinned.start()
        return pinned
    if has_external_relay(network):
        relay_raw = network["relay"]
        try:
            external_cfg = parse_proxy_config(
                network.get("server", ""),
                network.get("username", ""),
                network.get("password", ""),
            )
            relay_cfg = parse_proxy_config(
                relay_raw.get("server", ""),
                relay_raw.get("username", ""),
                relay_raw.get("password", ""),
            )
        except ValueError:
            external_cfg = relay_cfg = None
        if external_cfg is None or relay_cfg is None:
            raise ProxyRouteError(
                "proxy_unavailable",
                "This workspace proxy is unavailable. Check its network settings.",
            )
        bridge = LocalProxyBridge(external_cfg, relay=relay_cfg)
        try:
            local_url = await bridge.start()
        except OSError:
            await bridge.close()
            raise ProxyRouteError(
                "proxy_start_failed",
                "Cloud could not start the relay proxy bridge.",
            ) from None
        surface.proxy = {"server": local_url}
        return bridge
    return None


class SessionUnavailable(RuntimeError):
    pass


class TabUnavailable(RuntimeError):
    pass


class AutomationBusy(RuntimeError):
    pass


class TabState(TypedDict):
    id: str
    title: str
    url: str


class SessionState(TypedDict):
    session_id: str
    expires_at: str
    tabs: list[TabState]
    active_tab_id: str | None


@dataclass
class _Tab:
    id: str = field(default_factory=lambda: secrets.token_urlsafe(12))
    title: str = ""
    title_url: str = ""

    async def read_title(self, page: Any) -> None:
        url = page.url
        try:
            title = await asyncio.wait_for(page.title(), timeout=2)
        except (PlaywrightError, asyncio.TimeoutError):
            return
        if page.url == url:
            self.title, self.title_url = title, url


@dataclass
class _Session:
    surface: Any
    deadline: float
    expires_at: str
    automation_busy: Callable[[], bool] | None
    id: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    tabs: dict[Any, _Tab] = field(default_factory=dict)
    disconnected: asyncio.Event = field(default_factory=asyncio.Event)
    expiry: asyncio.Task | None = None
    titles: asyncio.Task | None = None

    def sync_tabs(self) -> None:
        context = getattr(self.surface, "_context", None)
        pages = context.pages if context is not None else ()
        self.tabs = {page: self.tabs.get(page) or _Tab() for page in pages if not page.is_closed()}

    def busy(self) -> bool:
        return self.automation_busy is not None and self.automation_busy()

    def target(self, page_id: str, *, selected: bool) -> Any:
        page = next((page for page, tab in self.tabs.items() if tab.id == page_id), None)
        if page is None or (selected and page is not self.surface._page):
            raise TabUnavailable("browser tab is no longer available for this operation")
        return page


_SESSIONS: dict[str, _Session] = {}


def opened(
    space: dict[str, Any], surface: Any, stop: Callable[[], Awaitable[Any]], *,
    automation_busy: Callable[[], bool] | None = None,
) -> None:
    """Start the runtime deadline after publishing the surface in LIVE.

    The stop callback owns teardown and should call closed() before disposing of
    the surface. Reusing a live surface preserves its original deadline and token.
    """
    space_id = space["id"]
    if space_id in _SESSIONS and _SESSIONS[space_id].surface is surface:
        return
    ttl = float(space.get("timeout_seconds") or 3600)
    session = _Session(
        surface, time.monotonic() + ttl,
        (datetime.now(timezone.utc) + timedelta(seconds=ttl)).isoformat(), automation_busy,
    )
    _SESSIONS[space_id] = session
    context = getattr(surface, "_context", None)
    if context is not None:
        context.once("close", lambda _: session.disconnected.set())
    session.expiry = asyncio.create_task(_expire(space_id, session, stop))
    session.sync_tabs()
    _schedule_titles(session)


async def _expire(space_id: str, session: _Session, stop: Callable[[], Awaitable[Any]]) -> None:
    from app.cloudspace import LIVE

    try:
        await asyncio.wait_for(session.disconnected.wait(), timeout=max(0, session.deadline - time.monotonic()))
    except asyncio.TimeoutError:
        pass
    if _SESSIONS.get(space_id) is session and LIVE.get(space_id) is session.surface:
        try:
            await stop()
        except Exception:
            logger.exception("Failed to stop Cloud Browser workspace %s", space_id)


async def closed(space_id: str) -> None:
    """Revoke immediately and drain pending controls before closing the browser."""
    session = _SESSIONS.pop(space_id, None)
    if session is None:
        return
    if session.expiry is not None and session.expiry is not asyncio.current_task():
        session.expiry.cancel()
    if session.titles is not None:
        session.titles.cancel()
        await asyncio.gather(session.titles, return_exceptions=True)
    async with session.lock:
        pass


def _current(space_id: str) -> _Session | None:
    from app.cloudspace import LIVE

    session = _SESSIONS.get(space_id)
    if (session is not None and LIVE.get(space_id) is session.surface
            and not session.disconnected.is_set() and time.monotonic() < session.deadline):
        return session
    return None


def _require_session(space_id: str, session_id: str) -> _Session:
    session = _current(space_id)
    if (session is None or not isinstance(session_id, str) or not session_id.isascii()
            or not secrets.compare_digest(session.id, session_id)):
        raise SessionUnavailable("browser session is no longer available")
    return session


async def _update_titles(tabs: dict[Any, _Tab]) -> None:
    await asyncio.gather(*(tab.read_title(page) for page, tab in tabs.items()))


def _schedule_titles(session: _Session) -> None:
    if session.tabs and (session.titles is None or session.titles.done()):
        session.titles = asyncio.create_task(_update_titles(session.tabs))


def _sync_selection(space_id: str, session: _Session) -> None:
    session.sync_tabs()
    selected = getattr(session.surface, "_page", None)
    if selected in session.tabs or (selected is None and not session.tabs) or session.busy():
        return
    page = next(iter(session.tabs), None)
    session.surface._page = page
    caster = _detach_caster(space_id, page)
    if caster is not None:
        asyncio.create_task(caster.stop())


def session_expires_at(space_id: str) -> str | None:
    session = _current(space_id)
    return session.expires_at if session else None


def session_state(space_id: str) -> SessionState | None:
    session = _current(space_id)
    if session is None:
        return None
    _sync_selection(space_id, session)
    _schedule_titles(session)
    active = session.tabs.get(getattr(session.surface, "_page", None))
    return {
        "session_id": session.id,
        "expires_at": session.expires_at,
        "tabs": [
            {"id": tab.id, "title": tab.title if tab.title_url == page.url else "", "url": page.url}
            for page, tab in session.tabs.items()
        ],
        "active_tab_id": active.id if active else None,
    }


def selected_page(space_id: str, session_id: str, page_id: str) -> Any:
    """Validate a session and page for a stream or screenshot."""
    session = _require_session(space_id, session_id)
    _sync_selection(space_id, session)
    return session.target(page_id, selected=True)


def control_lock(space_id: str) -> asyncio.Lock | None:
    """Drain manual input at automation handover, after publishing busy state."""
    session = _current(space_id)
    return session.lock if session else None


@asynccontextmanager
async def _control(space_id: str, session_id: str) -> AsyncIterator[_Session]:
    session = _require_session(space_id, session_id)
    if session.busy():
        raise AutomationBusy("automation is controlling this browser")
    async with session.lock:
        _require_session(space_id, session_id)
        if session.busy():
            raise AutomationBusy("automation is controlling this browser")
        _sync_selection(space_id, session)
        yield session


def address_bar_url(url: str) -> str:
    """Accept web URLs for direct navigation. The deployment owns browser network isolation."""
    url = url.strip()
    message = "enter an absolute HTTP or HTTPS URL without credentials"
    if len(url) > 4096 or any(char.isspace() or ord(char) < 32 or char == "\\" for char in url):
        raise ValueError(message)
    try:
        destination = urlsplit(url)
        host = (destination.hostname or "").encode("idna").decode("ascii").lower().rstrip(".")
        if (destination.scheme not in ("http", "https") or not host or destination.username is not None
                or destination.port == 0 or "%" in host):
            raise ValueError
    except ValueError:
        raise ValueError(message) from None
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        labels = host.split(".")
        if (len(labels) < 2 or labels[-1] in {"localhost", "local"} or not labels[-1][0:1].isalpha()
                or any(not re.fullmatch(r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?", label) for label in labels)):
            raise ValueError("enter a public web address") from None
    else:
        if not address.is_global or address.is_multicast:
            raise ValueError("enter a public web address")
    return url


def _detach_caster(space_id: str, page: Any) -> Any:
    from app.cloudspace import CASTERS

    caster = CASTERS.get(space_id)
    if caster is not None and caster._page is not page:
        return CASTERS.pop(space_id)
    return None


async def _select(space_id: str, session: _Session, page: Any) -> None:
    session.surface._page = page
    caster = _detach_caster(space_id, page)
    if caster is not None:
        await caster.stop()


async def tab_action(space_id: str, session_id: str, action: str, page_id: str = "",
                     url: str = "") -> SessionState:
    async with _control(space_id, session_id) as session:
        if action not in {"create", "select", "close", "navigate", "back", "reload"}:
            raise ValueError("invalid browser tab action")
        wait = {"wait_until": "domcontentloaded", "timeout": 15_000}
        if action == "create":
            destination = address_bar_url(url) if url else None
            context = getattr(session.surface, "_context", None)
            if context is None:
                raise SessionUnavailable("browser session is no longer available")
            page = await context.new_page()
            await _select(space_id, session, page)
            if destination:
                await page.goto(destination, **wait)
        elif action == "select":
            page = session.target(page_id, selected=False)
            await page.bring_to_front()
            await _select(space_id, session, page)
        elif action == "close":
            page = session.target(page_id, selected=False)
            if len(session.tabs) == 1:
                replacement = await page.context.new_page()
                await _select(space_id, session, replacement)
            await page.close()
            session.sync_tabs()
            if session.surface._page not in session.tabs:
                await _select(space_id, session, next(iter(session.tabs), None))
        else:
            page = session.target(page_id, selected=True)
            if action == "navigate":
                await page.goto(address_bar_url(url), **wait)
            elif action == "back":
                await page.go_back(**wait)
            else:
                await page.reload(**wait)
        session.sync_tabs()
        active_page = session.surface._page
        if active_page in session.tabs:
            await session.tabs[active_page].read_title(active_page)
        state = session_state(space_id)
        if state is None:
            raise SessionUnavailable("browser session is no longer available")
        return state


_KEYS = frozenset({
    "Enter", "Tab", "Shift+Tab", "Backspace", "Escape", "ArrowUp", "ArrowDown", "ArrowLeft",
    "ArrowRight", "Delete", "Home", "End", "PageUp", "PageDown", "Space",
    "ControlOrMeta+A", "ControlOrMeta+Z",
})


def _number(value: Any, low: float, high: float) -> bool:
    return type(value) in (int, float) and low <= value <= high


def _point(page: Any, x: Any, y: Any) -> tuple[float, float]:
    viewport = page.viewport_size
    if viewport and _number(x, 0, viewport["width"]) and _number(y, 0, viewport["height"]):
        if x < viewport["width"] and y < viewport["height"]:
            return x, y
    raise ValueError("invalid browser coordinates")


async def send_input(space_id: str, session_id: str, page_id: str, payload: dict[str, Any]) -> None:
    async with _control(space_id, session_id) as session:
        page = session.target(page_id, selected=True)
        kind = payload.get("type")
        if kind == "click":
            button = payload.get("button", "left")
            if button not in ("left", "middle", "right"):
                raise ValueError("invalid mouse button")
            await page.mouse.click(*_point(page, payload.get("x"), payload.get("y")), button=button)
        elif kind == "move":
            await page.mouse.move(*_point(page, payload.get("x"), payload.get("y")))
        elif kind == "drag":
            points = payload.get("points")
            if not isinstance(points, list) or not 2 <= len(points) <= 200:
                raise ValueError("invalid drag")
            positions = []
            for point in points:
                if not isinstance(point, list) or len(point) != 2:
                    raise ValueError("invalid drag point")
                positions.append(_point(page, *point))
            await page.mouse.move(*positions[0])
            await page.mouse.down()
            try:
                for position in positions[1:]:
                    await page.mouse.move(*position)
            finally:
                await page.mouse.up()
        elif kind == "scroll":
            dx = payload.get("deltaX", 0)
            dy = payload.get("deltaY", payload.get("delta", 0))
            if not (_number(dx, -1200, 1200) and _number(dy, -1200, 1200)):
                raise ValueError("invalid scroll delta")
            if "x" in payload or "y" in payload:
                await page.mouse.move(*_point(page, payload.get("x"), payload.get("y")))
            await page.mouse.wheel(dx, dy)
        elif kind == "text" and isinstance(payload.get("text"), str) and len(payload["text"]) <= 2000:
            await page.keyboard.insert_text(payload["text"])
        elif kind == "key" and isinstance(payload.get("key"), str) and payload["key"] in _KEYS:
            await page.keyboard.press(payload["key"])
        else:
            raise ValueError("invalid browser input")
