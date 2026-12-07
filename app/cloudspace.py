"""Cloud workspaces: one browser, one profile, one exit address.

A workspace is the self-hosted answer to the vendor's "Cloud Space": a named
browser environment that a person can open, watch, and run an automation script
against.  Three rules shape it:

* a workspace owns its profile directory — cookies survive a stop/start, which
  is what makes "log in once, warm for weeks" possible at all;
* an execution is a row before it is a browser: nothing runs without a record
  that can be followed, and a terminal execution cannot be re-run in place;
* the script parameters are the vendor's contract unchanged (see
  :mod:`app.rpa_schema`), so a workspace execution can be compared with a
  vendor execution field by field.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import secrets
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

from app.automations import WarmingScript
from app.db import connect, utc_now
from app.warming import ACTION_SPECS, choose_action, validate_action

STATUSES = ("stopped", "starting", "running", "stopping", "failed")
EXECUTION_STATUSES = ("queued", "running", "succeeded", "failed", "needs_login")

SCHEMA = """
CREATE TABLE IF NOT EXISTS cloud_spaces (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    platform TEXT NOT NULL DEFAULT 'tiktok',
    status TEXT NOT NULL DEFAULT 'stopped'
        CHECK (status IN ('stopped', 'starting', 'running', 'stopping', 'failed')),
    proxy_json TEXT NOT NULL DEFAULT '',
    viewport_json TEXT NOT NULL DEFAULT '{"width":1920,"height":1080}',
    home_url TEXT NOT NULL DEFAULT 'https://www.tiktok.com/foryou',
    timeout_seconds INTEGER NOT NULL DEFAULT 3600,
    created_at TEXT NOT NULL,
    started_at TEXT,
    last_seen_at TEXT,
    last_error TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS cloud_executions (
    id TEXT PRIMARY KEY,
    space_id TEXT NOT NULL REFERENCES cloud_spaces(id) ON DELETE CASCADE,
    script_id TEXT NOT NULL,
    params_json TEXT NOT NULL DEFAULT '{}',
    trigger TEXT NOT NULL DEFAULT 'manual' CHECK (trigger IN ('manual', 'schedule')),
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'needs_login')),
    scheduled_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    items_done INTEGER NOT NULL DEFAULT 0,
    likes_done INTEGER NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_cloud_exec_space
    ON cloud_executions(space_id, scheduled_at DESC);
CREATE INDEX IF NOT EXISTS idx_cloud_exec_status ON cloud_executions(status);

CREATE TABLE IF NOT EXISTS cloud_schedules (
    id TEXT PRIMARY KEY,
    space_id TEXT NOT NULL REFERENCES cloud_spaces(id) ON DELETE CASCADE,
    script_id TEXT NOT NULL,
    params_json TEXT NOT NULL DEFAULT '{}',
    kind TEXT NOT NULL CHECK (kind IN ('one_time', 'cron')),
    at TEXT NOT NULL DEFAULT '',
    cron TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    next_run_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_cloud_sched_space ON cloud_schedules(space_id);
"""


def init_cloud_schema(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with connect(path) as conn:
        conn.executescript(SCHEMA)


# --------------------------------------------------------------------------
# rows
# --------------------------------------------------------------------------
def _row(row: Any) -> dict[str, Any] | None:
    if row is None:
        return None
    space = dict(row)
    for key, default in (("proxy_json", None), ("viewport_json", {}), ("params_json", {})):
        if key not in space:
            continue
        raw = space.pop(key)
        try:
            space[key.removesuffix("_json")] = json.loads(raw) if raw else default
        except json.JSONDecodeError:
            space[key.removesuffix("_json")] = default
    return space


def create_space(path: Path, *, name: str, platform: str = "tiktok", proxy: dict[str, Any] | None = None,
                 viewport: dict[str, int] | None = None, home_url: str | None = None) -> dict[str, Any]:
    space_id = "ws_" + secrets.token_hex(8)
    now = utc_now()
    with connect(path) as conn:
        conn.execute(
            "INSERT INTO cloud_spaces (id, name, platform, proxy_json, viewport_json, home_url, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                space_id,
                name,
                platform,
                json.dumps(proxy or {}, ensure_ascii=False),
                json.dumps(viewport or {"width": 1920, "height": 1080}),
                home_url or ("https://www.tiktok.com/foryou" if platform == "tiktok" else "https://www.facebook.com"),
                now,
            ),
        )
    return get_space(path, space_id)  # type: ignore[return-value]


def get_space(path: Path, space_id: str) -> dict[str, Any] | None:
    with connect(path) as conn:
        return _row(conn.execute("SELECT * FROM cloud_spaces WHERE id = ?", (space_id,)).fetchone())


def list_spaces(path: Path) -> list[dict[str, Any]]:
    with connect(path) as conn:
        rows = conn.execute("SELECT * FROM cloud_spaces ORDER BY created_at DESC").fetchall()
    return [space for row in rows if (space := _row(row)) is not None]


def set_space_status(path: Path, space_id: str, status: str, *, error: str = "") -> None:
    if status not in STATUSES:
        raise ValueError(f"unknown space status {status!r}")
    now = utc_now()
    with connect(path) as conn:
        conn.execute(
            "UPDATE cloud_spaces SET status = ?, last_seen_at = ?, last_error = ? WHERE id = ?",
            (status, now, error, space_id),
        )
        if status == "running":
            conn.execute("UPDATE cloud_spaces SET started_at = ? WHERE id = ? AND started_at IS NULL", (now, space_id))


def create_execution(path: Path, *, space_id: str, script_id: str, params: dict[str, Any],
                     trigger: str = "manual") -> dict[str, Any]:
    execution_id = "ex_" + secrets.token_hex(8)
    now = utc_now()
    with connect(path) as conn:
        conn.execute(
            "INSERT INTO cloud_executions (id, space_id, script_id, params_json, trigger, scheduled_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (execution_id, space_id, script_id, json.dumps(params, ensure_ascii=False), trigger, now),
        )
    return get_execution(path, execution_id)  # type: ignore[return-value]


def get_execution(path: Path, execution_id: str) -> dict[str, Any] | None:
    with connect(path) as conn:
        return _row(conn.execute("SELECT * FROM cloud_executions WHERE id = ?", (execution_id,)).fetchone())


def list_executions(path: Path, *, space_id: str | None = None, page: int = 1, page_size: int = 20) -> dict[str, Any]:
    where, args = ("WHERE space_id = ?", (space_id,)) if space_id else ("", ())
    offset = max(0, (page - 1) * page_size)
    with connect(path) as conn:
        total = conn.execute(f"SELECT COUNT(*) FROM cloud_executions {where}", args).fetchone()[0]
        rows = conn.execute(
            f"SELECT * FROM cloud_executions {where} ORDER BY scheduled_at DESC LIMIT ? OFFSET ?",
            (*args, page_size, offset),
        ).fetchall()
    return {"total": int(total), "page": page, "pageSize": page_size,
            "items": [item for row in rows if (item := _row(row)) is not None]}


def has_live_execution(path: Path, space_id: str) -> bool:
    with connect(path) as conn:
        row = conn.execute(
            "SELECT 1 FROM cloud_executions WHERE space_id = ? AND status IN ('queued', 'running') LIMIT 1",
            (space_id,),
        ).fetchone()
    return row is not None


# --------------------------------------------------------------------------
# schedules (one-time and a small cron subset)
# --------------------------------------------------------------------------
def _field(expr: str, low: int, high: int) -> set[int]:
    values: set[int] = set()
    for part in expr.split(","):
        part = part.strip()
        if not part:
            raise ValueError("empty cron field")
        step = 1
        if "/" in part:
            part, raw_step = part.split("/", 1)
            step = int(raw_step)
            if step < 1:
                raise ValueError("cron step must be >= 1")
        if part in ("*", ""):
            start, end = low, high
        elif "-" in part:
            start_s, end_s = part.split("-", 1)
            start, end = int(start_s), int(end_s)
        else:
            start = end = int(part)
            if step > 1:
                end = high
        if start < low or end > high or start > end:
            raise ValueError(f"cron field {expr!r} outside {low}..{high}")
        values.update(range(start, end + 1, step))
    return values


def next_cron_run(expr: str, after: datetime | None = None) -> datetime:
    """Next UTC minute matching a five-field cron expression.

    Supports ``*``, ``n``, ``a-b``, ``*/n`` and comma lists — the subset the
    vendor's Cron schedule needs.  Raises ``ValueError`` for anything else
    instead of silently never firing.
    """
    fields = expr.split()
    if len(fields) != 5:
        raise ValueError("cron must have five fields: minute hour day month weekday")
    minutes, hours, days, months, weekdays = (
        _field(fields[0], 0, 59), _field(fields[1], 0, 23), _field(fields[2], 1, 31),
        _field(fields[3], 1, 12), _field(fields[4], 0, 6),
    )
    moment = (after or datetime.now(timezone.utc)).replace(second=0, microsecond=0) + timedelta(minutes=1)
    for _ in range(60 * 24 * 366):
        if (moment.minute in minutes and moment.hour in hours and moment.month in months
                and moment.day in days and (moment.weekday() + 1) % 7 in weekdays):
            return moment
        moment += timedelta(minutes=1)
    raise ValueError("cron expression never fires within a year")


def create_schedule(path: Path, *, space_id: str, script_id: str, params: dict[str, Any], kind: str,
                    at: str = "", cron: str = "") -> dict[str, Any]:
    if kind not in ("one_time", "cron"):
        raise ValueError("schedule kind must be one_time or cron")
    if kind == "cron":
        next_run = next_cron_run(cron).isoformat()
    else:
        next_run = datetime.fromisoformat(at).astimezone(timezone.utc).isoformat()
    schedule_id = "sc_" + secrets.token_hex(6)
    with connect(path) as conn:
        conn.execute(
            "INSERT INTO cloud_schedules (id, space_id, script_id, params_json, kind, at, cron, next_run_at, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (schedule_id, space_id, script_id, json.dumps(params, ensure_ascii=False), kind, at, cron, next_run, utc_now()),
        )
    return get_schedule(path, schedule_id)  # type: ignore[return-value]


def get_schedule(path: Path, schedule_id: str) -> dict[str, Any] | None:
    with connect(path) as conn:
        return _row(conn.execute("SELECT * FROM cloud_schedules WHERE id = ?", (schedule_id,)).fetchone())


def list_schedules(path: Path, space_id: str | None = None) -> list[dict[str, Any]]:
    where, args = ("WHERE space_id = ?", (space_id,)) if space_id else ("", ())
    with connect(path) as conn:
        rows = conn.execute(f"SELECT * FROM cloud_schedules {where} ORDER BY created_at DESC", args).fetchall()
    return [item for row in rows if (item := _row(row)) is not None]


def delete_schedule(path: Path, schedule_id: str) -> bool:
    with connect(path) as conn:
        cur = conn.execute("DELETE FROM cloud_schedules WHERE id = ?", (schedule_id,))
    return cur.rowcount > 0


def due_schedules(path: Path, now: datetime | None = None) -> list[dict[str, Any]]:
    moment = (now or datetime.now(timezone.utc)).isoformat()
    with connect(path) as conn:
        rows = conn.execute(
            "SELECT * FROM cloud_schedules WHERE enabled = 1 AND next_run_at != '' AND next_run_at <= ?",
            (moment,),
        ).fetchall()
    return [item for row in rows if (item := _row(row)) is not None]


def advance_schedule(path: Path, schedule: dict[str, Any], now: datetime | None = None) -> None:
    """Disable a one-time schedule, or move a cron schedule to its next run."""
    if schedule["kind"] == "one_time":
        with connect(path) as conn:
            conn.execute("UPDATE cloud_schedules SET enabled = 0, next_run_at = '' WHERE id = ?", (schedule["id"],))
        return
    upcoming = next_cron_run(schedule["cron"], now).isoformat()
    with connect(path) as conn:
        conn.execute("UPDATE cloud_schedules SET next_run_at = ? WHERE id = ?", (upcoming, schedule["id"]))


# --------------------------------------------------------------------------
# browser lifecycle
# --------------------------------------------------------------------------
LIVE: dict[str, Any] = {}
_LOCK = asyncio.Lock()
SURFACE_FACTORY: Callable[..., Any] | None = None  # tests inject a fake surface here


def _surface_for(space: dict[str, Any], data_dir: Path, *, headless: bool, script_id: str = "") -> Any:
    if SURFACE_FACTORY is not None:
        return SURFACE_FACTORY(space=space, data_dir=data_dir)
    from app.warming_runner import FacebookWarmingSurface, PlaywrightWarmingSurface

    profile = data_dir / "cloud_spaces" / space["id"]
    proxy = space.get("proxy") or None
    viewport = space.get("viewport") or {"width": 1920, "height": 1080}
    facebook = space.get("platform") == "facebook"
    default_home = "https://www.facebook.com/" if facebook else "https://www.tiktok.com/foryou"
    if facebook and "reels" in script_id:
        default_home = "https://www.facebook.com/reels/"
    surface_class = FacebookWarmingSurface if facebook else PlaywrightWarmingSurface
    return surface_class(
        profile_dir=profile,
        context_options={"viewport": viewport, "locale": "en-US", "timezone_id": "America/Mexico_City"},
        launch_args=["--disable-dev-shm-usage"],
        proxy=proxy,
        headless=headless,
        home_url=space.get("home_url") or default_home,
    )


async def start_space(path: Path, data_dir: Path, space_id: str, *, headless: bool = True,
                      script_id: str = "") -> dict[str, Any]:
    async with _LOCK:
        space = get_space(path, space_id)
        if space is None:
            raise KeyError(space_id)
        if space["id"] in LIVE:
            return {"space_id": space_id, "status": "running", "reused": True}
        set_space_status(path, space_id, "starting")
        surface = _surface_for(space, data_dir, headless=headless, script_id=script_id)
        try:
            await asyncio.wait_for(surface.open_session(), timeout=float(space.get("timeout_seconds") or 120))
        except Exception as exc:  # noqa: BLE001 - the message is the diagnostic
            set_space_status(path, space_id, "failed", error=str(exc)[:500])
            try:
                await surface.close()
            except Exception:  # noqa: BLE001
                pass
            raise
        LIVE[space_id] = surface
        set_space_status(path, space_id, "running")
        return {"space_id": space_id, "status": "running", "reused": False}


async def stop_space(path: Path, space_id: str) -> dict[str, Any]:
    async with _LOCK:
        caster = CASTERS.pop(space_id, None)
        if caster is not None:
            await caster.stop()
        surface = LIVE.pop(space_id, None)
        set_space_status(path, space_id, "stopping")
        if surface is not None:
            try:
                await surface.close()
            finally:
                pass
        set_space_status(path, space_id, "stopped")
        return {"space_id": space_id, "status": "stopped"}


async def screenshot(path: Path, space_id: str, *, full_page: bool = False) -> bytes:
    surface = LIVE.get(space_id)
    if surface is None:
        raise RuntimeError("workspace is not running")
    page = surface.page
    return await page.screenshot(type="jpeg", quality=70, full_page=full_page)


# --------------------------------------------------------------------------
# script execution
# --------------------------------------------------------------------------
def _outcome(raw: Any) -> str:
    """Classify a surface result.

    The browser surface reports prose ("scrolled 3x", "skipped like", "no like
    control on page") because a human reading an execution log wants that.  The
    loop needs three buckets, so it reads the prose instead of demanding a new
    vocabulary from every caller.
    """
    text = str(raw or "").strip().lower()
    if not text or text in ("failed", "error") or text.startswith(("fail", "error")):
        return "failed"
    if text.startswith(("skipped", "no ", "not ")):
        return "skipped"
    return "done"


async def _signals_of(surface: Any) -> Any:
    """Best-effort item signals; a surface without them yields empty signals."""
    from app.targeting import ItemSignals

    getter = getattr(surface, "item_signals", None)
    if getter is None:
        return ItemSignals()
    try:
        return ItemSignals.from_mapping(await getter())
    except Exception:  # noqa: BLE001 - a page without signals must not abort a run
        return ItemSignals()


async def run_execution(path: Path, execution_id: str, *, data_dir: Path, headless: bool = True,
                        rng: Any = None) -> str:
    """Drive one execution to a terminal state; returns the final status."""
    execution = get_execution(path, execution_id)
    if execution is None:
        raise KeyError(execution_id)
    script = WarmingScript.build(execution["script_id"], execution["params"])
    space = get_space(path, execution["space_id"])
    if space is None:
        raise KeyError(execution["space_id"])

    with connect(path) as conn:
        conn.execute(
            "UPDATE cloud_executions SET status = 'running', started_at = ? WHERE id = ?",
            (utc_now(), execution_id),
        )

    import random as _random
    from app.targeting import ItemSignals, Targeter

    targeter = Targeter.from_config(script.config)
    dice = rng or _random.Random()
    surface = LIVE.get(space["id"])
    owns_surface = surface is None
    deadline = time.monotonic() + float(script.max_duration_seconds)
    items = likes = 0
    status, error = "succeeded", ""

    try:
        if owns_surface:
            surface = _surface_for(space, data_dir=data_dir, headless=headless, script_id=execution["script_id"])
            await surface.open_session()
        failures = 0
        while items < script.max_items and time.monotonic() < deadline:
            # An execution without content targeting uses the non-target rate:
            # claiming the targeted rate here would be a number we cannot back.
            kind, params = choose_action(script.weights(), dice)
            if kind == "like":
                # The like decision belongs to the domain, not the page: a roll
                # that loses must not move the mouse at all.  Content targeting
                # decides which rate applies, and a veto kills the click outright.
                verdict = targeter.judge(await _signals_of(surface))
                if verdict.excluded:
                    continue
                if not script.decide_like(targeted=verdict.targeted, rng=dice):
                    continue
                params = {}
            outcome = await surface.perform(kind, params)
            failures = 0 if _outcome(outcome) != "failed" else failures + 1
            if kind in ("browse_feed", "watch"):
                items += 1
            elif kind == "like" and _outcome(outcome) == "done":
                likes += 1
            if failures >= 3:
                status = "failed"
                error = "three consecutive action failures"
                break
            if kind == "like" and script.max_likes and likes >= script.max_likes:
                break
    except Exception as exc:  # noqa: BLE001 - surface errors are the record
        status, error = "failed", str(exc)[:500]
    finally:
        if owns_surface and surface is not None:
            try:
                await surface.close()
            except Exception:  # noqa: BLE001
                pass
        with connect(path) as conn:
            conn.execute(
                "UPDATE cloud_executions SET status = ?, finished_at = ?, items_done = ?, likes_done = ?, error = ? "
                "WHERE id = ?",
                (status, utc_now(), items, likes, error, execution_id),
            )
    return status


# --------------------------------------------------------------------------
# scheduled firing
# --------------------------------------------------------------------------
async def tick(path: Path, data_dir: Path, *, now: datetime | None = None, headless: bool = True) -> list[str]:
    """Create one execution per due schedule, then advance the schedule.

    A due schedule whose workspace already has an execution in flight is left
    alone — the next tick will see it again, rather than stacking browsers.
    """
    created: list[str] = []
    for schedule in due_schedules(path, now):
        if has_live_execution(path, schedule["space_id"]):
            continue
        execution = create_execution(
            path, space_id=schedule["space_id"], script_id=schedule["script_id"],
            params=schedule.get("params") or {}, trigger="schedule",
        )
        advance_schedule(path, schedule, now)
        created.append(execution["id"])
        asyncio.create_task(run_execution(path, execution["id"], data_dir=data_dir, headless=headless))
    return created


async def scheduler_loop(path: Path, data_dir: Path, *, interval_seconds: int = 60,
                         stop: asyncio.Event | None = None, headless: bool = True) -> None:
    """Fire due schedules until ``stop`` is set."""
    halt = stop or asyncio.Event()
    while not halt.is_set():
        try:
            await tick(path, data_dir, headless=headless)
        except Exception:  # noqa: BLE001 - a bad schedule must not kill the loop
            logging.getLogger(__name__).exception("cloud schedule tick failed")
        try:
            await asyncio.wait_for(halt.wait(), timeout=interval_seconds)
        except asyncio.TimeoutError:
            continue


# --------------------------------------------------------------------------
# live view: CDP screencast, fanned out to every viewer
# --------------------------------------------------------------------------
class Screencaster:
    """A near-live view of the workspace, fanned out to every viewer.

    Implemented with a screenshot loop rather than ``Page.startScreencast``:
    CDP screencast only emits frames when the page produces one, and a settled
    page (a login wall, a paused feed) emits none at all — measured here as a
    cast that started and then delivered 0 frames for 4 s.  A screenshot forces
    a paint every time, so the view is alive on any page, at ~5 fps / ~150 KB/s.

    Frames are dropped, not queued, when a viewer is slow: a live view that lags
    is worse than one that skips.
    """

    def __init__(
        self,
        page: Any,
        *,
        interval: float = 0.2,
        quality: int = 45,
        max_width: int = 1280,
    ) -> None:
        self._page = page
        self._interval = interval
        self._quality = quality
        self._max_width = max_width
        self._viewers: set[asyncio.Queue] = set()
        self._last: bytes | None = None
        self._task: asyncio.Task | None = None

    async def start(self) -> None:
        if self._task is not None:
            return
        self._task = asyncio.create_task(self._loop())

    async def _loop(self) -> None:
        while True:
            try:
                raw = await self._page.screenshot(type="jpeg", quality=80)
                frame = _downscale_jpeg(raw, self._max_width, self._quality)
            except Exception:  # noqa: BLE001 - a closed page ends the loop
                return
            self._last = frame
            for queue in list(self._viewers):
                if queue.full():
                    try:
                        queue.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                try:
                    queue.put_nowait(frame)
                except asyncio.QueueFull:
                    pass
            await asyncio.sleep(self._interval)

    def subscribe(self) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=2)
        self._viewers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        self._viewers.discard(queue)

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        self._task = None
        self._viewers.clear()


def _downscale_jpeg(raw: bytes, max_width: int, quality: int) -> bytes:
    """Shrink a frame to ``max_width`` before it goes on the wire.

    Over the WAN into the cloud box a full 1920×1080 frame is ~58 KB at q45;
    at 1280 px it is roughly a third of that, and 1280 is still readable for a
    page you are only watching.  Falls back to the original bytes if Pillow is
    unavailable, since a viewer that works is worth more than one that is small.
    """
    try:
        import io

        from PIL import Image
    except ImportError:  # pragma: no cover - Pillow ships with the image
        return raw
    with Image.open(io.BytesIO(raw)) as image:
        if image.width <= max_width:
            return raw
        height = round(image.height * max_width / image.width)
        resized = image.resize((max_width, height), Image.LANCZOS).convert("RGB")
        buffer = io.BytesIO()
        resized.save(buffer, "JPEG", quality=quality, optimize=True)
        return buffer.getvalue()


CASTERS: dict[str, Screencaster] = {}


async def cast_for(space_id: str) -> Screencaster:
    surface = LIVE.get(space_id)
    if surface is None:
        raise RuntimeError("workspace is not running")
    caster = CASTERS.get(space_id)
    if caster is None:
        caster = Screencaster(surface.page)
        await caster.start()
        CASTERS[space_id] = caster
    return caster


async def stream_jpeg(space_id: str, *, timeout: float = 10.0, min_interval: float = 0.12):
    """Yield multipart JPEG frames for ``multipart/x-mixed-replace``."""
    caster = await cast_for(space_id)
    queue = caster.subscribe()
    try:
        # The newest frame is sent once so a viewer never waits for the next
        # change; after that the loop paces itself on the queue.  Yielding
        # ``_last`` on every pass would spin at CPU speed and flood the socket
        # (measured: 150k frames in 6 s, 3 GB).
        first = True
        while True:
            if first and caster._last is not None:
                frame = caster._last
                first = False
            else:
                try:
                    frame = await asyncio.wait_for(queue.get(), timeout=timeout)
                except asyncio.TimeoutError:
                    continue
            yield (
                b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                + str(len(frame)).encode()
                + b"\r\n\r\n"
                + frame
                + b"\r\n"
            )
            # The cast itself paces at ~5 fps; this floor protects the socket
            # from a viewer that consumes faster than the loop produces.
            if min_interval:
                await asyncio.sleep(min_interval)
    finally:
        caster.unsubscribe(queue)
