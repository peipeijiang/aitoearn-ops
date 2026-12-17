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
import dataclasses
import hashlib
import ipaddress
import json
import logging
import os
import random
import secrets
import shutil
import sqlite3
import tempfile
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import time
from collections import OrderedDict
from weakref import WeakValueDictionary
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable, Literal

from app import cloud_browser, cloud_execution
from app.cloud_network import browser_proxy, has_external_relay, is_batch_route, network_summary
from app.cloud_proxy_routes import PinnedRoute, ProxyRouteError
from app.automations import WarmingScript, platform_of
from app.browser_channel import default_headless, installed_chrome_version
from app.browser_profile import build_profile
from app.db import connect, utc_now


STATUSES = ("stopped", "starting", "running", "stopping", "failed")
EXECUTION_STATUSES = ("queued", "running", "succeeded", "failed", "needs_login", "stopped")

EXECUTION_TABLE = f"""
CREATE TABLE IF NOT EXISTS cloud_executions (
    id TEXT PRIMARY KEY,
    space_id TEXT NOT NULL REFERENCES cloud_spaces(id) ON DELETE CASCADE,
    script_id TEXT NOT NULL,
    params_json TEXT NOT NULL DEFAULT '{{}}',
    trigger TEXT NOT NULL DEFAULT 'manual' CHECK (trigger IN ('manual', 'schedule')),
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN {EXECUTION_STATUSES}),
    scheduled_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    items_done INTEGER NOT NULL DEFAULT 0,
    likes_done INTEGER NOT NULL DEFAULT 0,
    error TEXT NOT NULL DEFAULT '',
    schedule_id TEXT
)
"""

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS cloud_spaces (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    platform TEXT NOT NULL DEFAULT 'tiktok',
    status TEXT NOT NULL DEFAULT 'stopped'
        CHECK (status IN ('stopped', 'starting', 'running', 'stopping', 'failed')),
    proxy_json TEXT NOT NULL DEFAULT '',
    viewport_json TEXT NOT NULL DEFAULT '{{"width":1920,"height":1080}}',
    home_url TEXT NOT NULL DEFAULT 'https://www.tiktok.com/foryou',
    timeout_seconds INTEGER NOT NULL DEFAULT 3600,
    created_at TEXT NOT NULL,
    started_at TEXT,
    last_seen_at TEXT,
    last_error TEXT NOT NULL DEFAULT ''
);

{EXECUTION_TABLE};

CREATE INDEX IF NOT EXISTS idx_cloud_exec_space
    ON cloud_executions(space_id, scheduled_at DESC);
CREATE INDEX IF NOT EXISTS idx_cloud_exec_status ON cloud_executions(status);

CREATE TABLE IF NOT EXISTS cloud_execution_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    execution_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    item_key TEXT NOT NULL,
    author TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL DEFAULT '',
    dwell_ms INTEGER NOT NULL,
    likeable INTEGER NOT NULL,
    liked INTEGER NOT NULL,
    skipped_reason TEXT,
    recorded_at TEXT
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_cloud_exec_item_seq
    ON cloud_execution_items(execution_id, seq);

CREATE TABLE IF NOT EXISTS cloud_schedules (
    id TEXT PRIMARY KEY,
    space_id TEXT NOT NULL REFERENCES cloud_spaces(id) ON DELETE CASCADE,
    script_id TEXT NOT NULL,
    params_json TEXT NOT NULL DEFAULT '{{}}',
    kind TEXT NOT NULL CHECK (kind IN ('one_time', 'cron')),
    at TEXT NOT NULL DEFAULT '',
    cron TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    next_run_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cloud_batch_submissions (
    id TEXT PRIMARY KEY,
    items_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cloud_workspace_batches (
    id TEXT PRIMARY KEY,
    names_json TEXT NOT NULL,
    workspace_ids_json TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_cloud_sched_space ON cloud_schedules(space_id);
"""


def init_cloud_schema(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with connect(path) as conn:
        conn.executescript(SCHEMA)
        for table, column, definition in (
            ("cloud_spaces", "archived_at", "TEXT"),
            ("cloud_spaces", "account_handle", "TEXT NOT NULL DEFAULT ''"),
            ("cloud_spaces", "egress_json", "TEXT NOT NULL DEFAULT ''"),
            ("cloud_spaces", "pin_json", "TEXT NOT NULL DEFAULT ''"),
            ("cloud_executions", "schedule_id", "TEXT"),
            ("cloud_execution_items", "recorded_at", "TEXT"),
            ("cloud_schedules", "timezone", "TEXT NOT NULL DEFAULT 'UTC'"),
            ("cloud_schedules", "name", "TEXT NOT NULL DEFAULT ''"),
        ):
            if column not in {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
        # A workspace provisioned by batch login keeps the exit it was born with,
        # even after an operator points it at a subscription node for a while.
        try:
            conn.execute(
                "UPDATE cloud_spaces SET pin_json = proxy_json "
                "WHERE pin_json = '' AND json_extract(proxy_json, '$.type') = 'pinned'"
            )
        except Exception:
            pass
        conn.commit()
        conn.execute("BEGIN IMMEDIATE")
        execution_ddl = conn.execute("SELECT sql FROM sqlite_master WHERE name='cloud_executions'").fetchone()[0]
        if "'stopped'" not in execution_ddl:
            conn.execute("ALTER TABLE cloud_executions RENAME TO cloud_executions_previous")
            conn.execute(EXECUTION_TABLE)
            fields = "id, space_id, script_id, params_json, trigger, status, scheduled_at, started_at, finished_at, items_done, likes_done, error, schedule_id"
            conn.execute(f"INSERT INTO cloud_executions ({fields}) SELECT {fields} FROM cloud_executions_previous")
            conn.execute("DROP TABLE cloud_executions_previous")
            conn.execute("CREATE INDEX idx_cloud_exec_space ON cloud_executions(space_id, scheduled_at DESC)")
            conn.execute("CREATE INDEX idx_cloud_exec_status ON cloud_executions(status)")


def recover_cloud(path: Path) -> None:
    with connect(path) as conn:
        conn.execute("UPDATE cloud_spaces SET status = 'stopped' WHERE status IN ('starting', 'running', 'stopping')")
        conn.execute(
            "UPDATE cloud_executions SET status = 'failed', finished_at = ?, error = 'service restarted' "
            "WHERE status IN ('queued', 'running')", (utc_now(),),
        )


def backfill_account_handles(path: Path, vault: Any) -> int:
    """Name each workspace card after the account the vault already holds.

    Runs once at startup and stays idempotent: an empty handle is filled from the
    newest vault entry of that workspace, a handle a person typed is never
    overwritten.  The vault is optional so a host without one still boots.
    """
    try:
        pairs = vault.workspace_logins()
    except (AttributeError, OSError):
        return 0
    handled: dict[str, str] = {}
    for workspace_id, login in pairs:
        handled.setdefault(workspace_id, login)
    if not handled:
        return 0
    changed = 0
    with connect(path) as conn:
        for workspace_id, login in handled.items():
            cursor = conn.execute(
                "UPDATE cloud_spaces SET account_handle = ? "
                "WHERE id = ? AND (account_handle IS NULL OR account_handle = '')",
                (login[:200], workspace_id),
            )
            changed += cursor.rowcount or 0
    return changed


# --------------------------------------------------------------------------
# rows
# --------------------------------------------------------------------------
def _row(row: Any) -> dict[str, Any] | None:
    if row is None:
        return None
    space = dict(row)
    for key, default in (("proxy_json", None), ("viewport_json", {}), ("params_json", {}), ("pin_json", None)):
        if key not in space:
            continue
        raw = space.pop(key)
        try:
            space[key.removesuffix("_json")] = json.loads(raw) if raw else default
        except json.JSONDecodeError:
            space[key.removesuffix("_json")] = default
    if "egress_json" in space:
        raw_egress = space.pop("egress_json")
        try:
            space["egress"] = json.loads(raw_egress) if raw_egress else {}
        except json.JSONDecodeError:
            space["egress"] = {}
    if isinstance(space.get("pin"), dict):
        name = str(((space["pin"].get("relay") or {}).get("name")) or "").strip()
        space["pin"] = {"type": "pinned", "relay": {"name": name}} if name else None
    if "proxy" in space:
        space["network"] = network_summary(space["proxy"], egress=space.get("egress"))
    return space


def recover_batch_submissions(path: Path) -> None:
    """Resolve interrupted receipts using the existing authorization task records."""
    with connect(path) as conn:
        records = conn.execute(
            "SELECT id, items_json FROM cloud_batch_submissions WHERE items_json LIKE ?", ('%"pending"%',)
        ).fetchall()
        for record in records:
            items = json.loads(record["items_json"])
            for item in items:
                if item["status"] != "pending":
                    continue
                task_id = item.pop("task_id", None)
                exists = conn.execute("SELECT 1 FROM authorization_tasks WHERE id = ?", (task_id,)).fetchone()
                if exists:
                    item.update(status="queued", task_id=task_id)
                else:
                    item.update(status="failed", error="服务重启前未能入队，请重试该行")
            conn.execute("UPDATE cloud_batch_submissions SET items_json = ? WHERE id = ?",
                         (json.dumps(items, ensure_ascii=False), record["id"]))


def _insert_space(conn: sqlite3.Connection, *, name: str, platform: str = "tiktok",
                  proxy: dict[str, Any] | None = None, viewport: dict[str, int] | None = None,
                  home_url: str | None = None, timeout_seconds: int = 3600) -> str:
    space_id = "ws_" + secrets.token_hex(8)
    now = utc_now()
    conn.execute(
        "INSERT INTO cloud_spaces (id, name, platform, proxy_json, pin_json, viewport_json, home_url, timeout_seconds, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            space_id,
            name,
            platform,
            json.dumps(proxy or {}, ensure_ascii=False),
            json.dumps(proxy or {}, ensure_ascii=False) if (proxy or {}).get("type") == "pinned" else "",
            json.dumps(viewport or {"width": 1920, "height": 1080}),
            home_url or ("https://www.tiktok.com/foryou" if platform == "tiktok" else "https://www.facebook.com"),
            timeout_seconds,
            now,
        ),
    )
    return space_id


def create_space(path: Path, *, name: str, platform: str = "tiktok", proxy: dict[str, Any] | None = None,
                 viewport: dict[str, int] | None = None, home_url: str | None = None,
                 timeout_seconds: int = 3600) -> dict[str, Any]:
    with connect(path) as conn:
        space_id = _insert_space(conn, name=name, platform=platform, proxy=proxy, viewport=viewport,
                                 home_url=home_url, timeout_seconds=timeout_seconds)
    return get_space(path, space_id)  # type: ignore[return-value]


def find_or_create_workspace(path: Path, *, name: str, platform: str = "tiktok",
                             proxy: dict[str, Any] | None = None) -> str:
    """Return the id of the live workspace with this name, creating it if absent."""
    clean = name.strip()
    with connect(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        found = conn.execute(
            "SELECT id FROM cloud_spaces WHERE name = ? AND platform = ? AND archived_at IS NULL "
            "ORDER BY created_at LIMIT 1", (clean, platform)).fetchone()
        if found is not None:
            return str(found["id"])
        return _insert_space(conn, name=clean, platform=platform, proxy=proxy)


class WorkspaceBatchConflict(ValueError):
    pass


def create_workspace_batch(path: Path, request_id: str, names: list[str],
                           proxy: dict[str, Any] | None = None) -> list[str]:
    with connect(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT names_json, workspace_ids_json FROM cloud_workspace_batches WHERE id = ?", (request_id,)
        ).fetchone()
        if existing is not None:
            if json.loads(existing["names_json"]) != names:
                raise WorkspaceBatchConflict
            return json.loads(existing["workspace_ids_json"])

        ids = [_insert_space(conn, name=name, proxy=proxy) for name in names]
        conn.execute("INSERT INTO cloud_workspace_batches (id, names_json, workspace_ids_json) VALUES (?, ?, ?)",
                     (request_id, json.dumps(names), json.dumps(ids)))
        return ids


def get_space(path: Path, space_id: str) -> dict[str, Any] | None:
    with connect(path) as conn:
        return _row(conn.execute("SELECT * FROM cloud_spaces WHERE id = ? AND archived_at IS NULL", (space_id,)).fetchone())


def list_spaces(path: Path) -> list[dict[str, Any]]:
    with connect(path) as conn:
        rows = conn.execute("SELECT * FROM cloud_spaces WHERE archived_at IS NULL ORDER BY created_at DESC").fetchall()
    return [space for row in rows if (space := _row(row)) is not None]


def update_space(path: Path, space_id: str, changes: dict[str, Any]) -> dict[str, Any]:
    with connect(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        current = _editable_space(conn, space_id)
        _write_space_settings(conn, current, _prepare_space_settings(conn, current, changes))
    return get_space(path, space_id)  # type: ignore[return-value]


def _prepare_space_settings(conn: Any, current: dict[str, Any], changes: dict[str, Any]) -> dict[str, Any]:
    space_id = current["id"]
    updated = {**current, **changes}
    if updated["platform"] != current["platform"]:
        if conn.execute("SELECT 1 FROM cloud_schedules WHERE space_id=? LIMIT 1", (space_id,)).fetchone():
            raise RuntimeError("Remove this workspace's schedules before changing platform")
        if "home_url" not in changes:
            updated["home_url"] = "https://www.facebook.com" if updated["platform"] == "facebook" else "https://www.tiktok.com/foryou"
    return updated


def _write_space_settings(conn: Any, current: dict[str, Any], updated: dict[str, Any]) -> None:
    conn.execute(
        "UPDATE cloud_spaces SET name=?, platform=?, proxy_json=?, viewport_json=?, home_url=?, timeout_seconds=? WHERE id=?",
        (updated["name"], updated["platform"], json.dumps(updated["proxy"] or {}),
         json.dumps(updated["viewport"]),
         updated["home_url"], updated["timeout_seconds"], updated["id"]),
    )
    if current["proxy"] != updated["proxy"]:
        conn.execute("UPDATE cloud_spaces SET egress_json=? WHERE id=?", ("", updated["id"]))


def _editable_space(conn: Any, space_id: str) -> dict[str, Any]:
    row = _row(conn.execute("SELECT * FROM cloud_spaces WHERE id=? AND archived_at IS NULL", (space_id,)).fetchone())
    if row is None:
        raise KeyError(space_id)
    if (row["status"] not in ("stopped", "failed") or space_id in LIVE
            or _has_live_execution(conn, space_id)):
        raise RuntimeError("Stop the workspace and its execution first")
    return row


def archive_space(path: Path, space_id: str) -> None:
    with connect(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        _editable_space(conn, space_id)
        conn.execute("UPDATE cloud_spaces SET archived_at=? WHERE id=?", (utc_now(), space_id))
        conn.execute("UPDATE cloud_schedules SET enabled=0 WHERE space_id=?", (space_id,))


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
    with connect(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        execution_id = _enqueue(conn, space_id, script_id, params, trigger)
    return get_execution(path, execution_id)  # type: ignore[return-value]


def _enqueue(conn: Any, space_id: str, script_id: str, params: dict[str, Any], trigger: str,
             schedule_id: str | None = None) -> str:
    if _has_live_execution(conn, space_id):
        raise RuntimeError("an execution is already in flight")
    _require_script_platform(conn, space_id, script_id)
    execution_id = "ex_" + secrets.token_hex(8)
    conn.execute(
        "INSERT INTO cloud_executions (id, space_id, script_id, params_json, trigger, scheduled_at, schedule_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (execution_id, space_id, script_id, json.dumps(params, ensure_ascii=False), trigger, utc_now(), schedule_id),
    )
    return execution_id


def _require_script_platform(conn: Any, space_id: str, script_id: str) -> None:
    row = conn.execute("SELECT platform FROM cloud_spaces WHERE id=? AND archived_at IS NULL", (space_id,)).fetchone()
    if row is None:
        raise KeyError(space_id)
    if row["platform"] != platform_of(script_id):
        raise ValueError("This script requires a workspace for the same platform")


# The persisted item rows are the source for reporting, including active runs.
_EXECUTION_REPORT = """
SELECT e.*,
    (SELECT COUNT(*) FROM cloud_execution_items i WHERE i.execution_id=e.id) AS report_count,
    (SELECT COALESCE(SUM(i.liked), 0) FROM cloud_execution_items i WHERE i.execution_id=e.id) AS report_likes,
    (SELECT AVG(i.dwell_ms) FROM cloud_execution_items i WHERE i.execution_id=e.id) AS report_dwell,
    (SELECT COUNT(*) FROM cloud_execution_items i WHERE i.execution_id=e.id AND i.likeable=1 AND i.liked=0) AS report_missed,
    (SELECT MAX(i.recorded_at) FROM cloud_execution_items i WHERE i.execution_id=e.id) AS report_updated_at
FROM cloud_executions e
"""


def _execution_report(row: Any) -> dict[str, Any] | None:
    data = _row(row)
    if data is None:
        return None
    count = data.pop("report_count")
    likes = data.pop("report_likes")
    dwell = data.pop("report_dwell")
    missed = data.pop("report_missed")
    updated_at = data.pop("report_updated_at")
    if count:
        source = "items"
        data["items_done"], data["likes_done"] = count, likes
    elif data["items_done"] or data["likes_done"]:
        source = "legacy"
    else:
        source = "empty"
    data["stats"] = {
        "watched": data["items_done"],
        "liked": data["likes_done"],
        "avg_dwell_ms": int(round(dwell)) if dwell is not None else None,
        "missed": missed if count else None,
        "source": source,
        "updated_at": updated_at,
    }
    return data


def get_execution(path: Path, execution_id: str, *, include_items: bool = False) -> dict[str, Any] | None:
    with connect(path) as conn:
        # Both SELECTs in a detail response must see the same snapshot.
        conn.execute("BEGIN")
        report = _execution_report(conn.execute(_EXECUTION_REPORT + " WHERE e.id=?", (execution_id,)).fetchone())
        if report is not None and include_items:
            report["items"] = _list_execution_items(conn, execution_id)
        return report


def list_executions(path: Path, *, space_id: str | None = None, page: int = 1, page_size: int = 20, status: str = "") -> dict[str, Any]:
    filters = [("space_id", space_id), ("status", status)]
    clauses = [f"e.{column} = ?" for column, value in filters if value]
    args = [value for _, value in filters if value]
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    offset = max(0, (page - 1) * page_size)
    with connect(path) as conn:
        conn.execute("BEGIN")
        total = conn.execute(f"SELECT COUNT(*) FROM cloud_executions e{where}", args).fetchone()[0]
        rows = conn.execute(
            _EXECUTION_REPORT + where + " ORDER BY e.scheduled_at DESC, e.id DESC LIMIT ? OFFSET ?",
            (*args, page_size, offset),
        ).fetchall()
    return {"total": int(total), "page": page, "pageSize": page_size,
            "items": [_execution_report(row) for row in rows]}


def has_live_execution(path: Path, space_id: str) -> bool:
    with connect(path) as conn:
        return _has_live_execution(conn, space_id)


def _has_live_execution(conn: Any, space_id: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM cloud_executions WHERE space_id = ? AND status IN ('queued', 'running') LIMIT 1",
        (space_id,),
    ).fetchone() is not None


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


def next_cron_run(expr: str, after: datetime | None = None, zone: str = "UTC") -> datetime:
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
    try:
        tz = ZoneInfo(zone)
    except (ValueError, ZoneInfoNotFoundError):
        raise ValueError("unknown IANA timezone") from None
    moment = (after or datetime.now(timezone.utc)).astimezone(timezone.utc).replace(second=0, microsecond=0) + timedelta(minutes=1)
    for _ in range(60 * 24 * 366):
        local = moment.astimezone(tz)
        day_match = local.day in days
        weekday_match = (local.weekday() + 1) % 7 in weekdays
        matches_calendar = day_match or weekday_match if fields[2] != "*" and fields[4] != "*" else day_match and weekday_match
        if local.minute in minutes and local.hour in hours and local.month in months and matches_calendar:
            return moment
        moment += timedelta(minutes=1)
    raise ValueError("cron expression never fires within a year")


def _next_run(kind: str, at: str, cron: str, zone: str, now: datetime | None = None) -> str:
    if kind == "cron":
        return next_cron_run(cron, now, zone).isoformat()
    if kind != "one_time":
        raise ValueError("schedule kind must be one_time or cron")
    moment = datetime.fromisoformat(at.replace("Z", "+00:00"))
    if moment.utcoffset() is None:
        raise ValueError("one-time schedule needs an absolute time with offset")
    return moment.astimezone(timezone.utc).isoformat()


def create_schedule(path: Path, *, space_id: str, script_id: str, params: dict[str, Any], kind: str,
                    at: str = "", cron: str = "", timezone_name: str = "UTC", name: str = "") -> dict[str, Any]:
    next_run = _next_run(kind, at, cron, timezone_name)
    schedule_id = "sc_" + secrets.token_hex(6)
    with connect(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        _require_script_platform(conn, space_id, script_id)
        conn.execute(
            "INSERT INTO cloud_schedules (id, space_id, script_id, params_json, kind, at, cron, timezone, next_run_at, created_at, name) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (schedule_id, space_id, script_id, json.dumps(params, ensure_ascii=False), kind, at, cron, timezone_name, next_run, utc_now(), name),
        )
    return get_schedule(path, schedule_id)  # type: ignore[return-value]


def update_schedule(path: Path, schedule_id: str, *, script_id: str, params: dict[str, Any], kind: str,
                    at: str, cron: str, timezone_name: str, name: str | None = None) -> dict[str, Any]:
    next_run = _next_run(kind, at, cron, timezone_name)
    with connect(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        schedule = conn.execute("SELECT space_id FROM cloud_schedules WHERE id=?", (schedule_id,)).fetchone()
        if schedule is None:
            raise KeyError(schedule_id)
        _require_script_platform(conn, schedule["space_id"], script_id)
        conn.execute(
            "UPDATE cloud_schedules SET script_id=?, params_json=?, kind=?, at=?, cron=?, timezone=?, next_run_at=?, name=COALESCE(?,name) WHERE id=?",
            (script_id, json.dumps(params, ensure_ascii=False), kind, at, cron, timezone_name, next_run, name, schedule_id),
        )
    return get_schedule(path, schedule_id)  # type: ignore[return-value]


def toggle_schedule(path: Path, schedule_id: str, enabled: bool) -> dict[str, Any]:
    with connect(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        schedule = _row(conn.execute("SELECT * FROM cloud_schedules WHERE id=?", (schedule_id,)).fetchone())
        if schedule is None:
            raise KeyError(schedule_id)
        next_run = schedule["next_run_at"]
        if enabled:
            _require_script_platform(conn, schedule["space_id"], schedule["script_id"])
            if schedule["kind"] == "one_time" and not next_run:
                raise ValueError("Set a new run time for a completed schedule")
            next_run = _next_run(schedule["kind"], schedule["at"], schedule["cron"], schedule["timezone"])
        conn.execute("UPDATE cloud_schedules SET enabled=?, next_run_at=? WHERE id=?", (enabled, next_run, schedule_id))
    return {**schedule, "enabled": int(enabled), "next_run_at": next_run}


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


def fire_schedule(path: Path, schedule_id: str, *, due_at: datetime | None = None) -> str | None:
    with connect(path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = _row(conn.execute("SELECT * FROM cloud_schedules WHERE id=?", (schedule_id,)).fetchone())
        if row is None:
            return None
        if due_at is not None and (
            not row["enabled"] or not row["next_run_at"] or row["next_run_at"] > due_at.isoformat()
        ):
            return None
        execution_id = _enqueue(conn, row["space_id"], row["script_id"], row["params"], "schedule", schedule_id)
        if due_at is not None:
            recurring = row["kind"] == "cron"
            next_run = _next_run(row["kind"], row["at"], row["cron"], row["timezone"], due_at) if recurring else ""
            conn.execute("UPDATE cloud_schedules SET enabled=?, next_run_at=? WHERE id=?", (recurring, next_run, schedule_id))
    return execution_id


# --------------------------------------------------------------------------
# browser lifecycle
# --------------------------------------------------------------------------
LIVE: dict[str, Any] = {}
_PINNED_PROXIES: dict[str, Any] = {}
_LOCKS: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
_EXECUTIONS: dict[str, asyncio.Task] = {}
_CANCEL_REQUESTED: set[asyncio.Task] = set()
_MANUAL: set[str] = set()


def _space_lock(space_id: str) -> asyncio.Lock:
    return _LOCKS.setdefault(space_id, asyncio.Lock())

SURFACE_FACTORY: Callable[..., Any] | None = None  # tests inject a fake surface here


def profile_dir(data_dir: Path, space_id: str) -> Path:
    """Persistent Chromium profile owned by one workspace."""
    return Path(data_dir) / "cloud_spaces" / space_id


# Cookies that only exist while a real account session is alive.
SESSION_COOKIES: dict[str, tuple[str, ...]] = {
    "tiktok": ("sessionid", "sessionid_ss", "sid_tt"),
    "facebook": ("c_user", "xs"),
}
SESSION_HOSTS = {"tiktok": "tiktok.com", "facebook": "facebook.com"}
_LOGIN_CACHE: dict[str, tuple[float, int, dict[str, Any]]] = {}


def _cookie_db(profile: Path) -> Path | None:
    for candidate in (profile / "Default" / "Cookies", profile / "Cookies"):
        if candidate.is_file():
            return candidate
    return None


def _chromium_time(value: int | None) -> str | None:
    """Chromium stores expiry as microseconds since 1601-01-01 UTC."""
    if not value:
        return None
    try:
        stamp = datetime(1601, 1, 1, tzinfo=timezone.utc) + timedelta(microseconds=int(value))
    except (OverflowError, ValueError):
        return None
    return stamp.isoformat(timespec="seconds")


def _read_session_cookie(db: Path, platform: str) -> dict[str, Any] | None:
    """Return the strongest live session cookie, or None.

    The browser holds an exclusive lock on the profile database, so read a copy
    instead of opening the live file.
    """
    names = SESSION_COOKIES.get(platform)
    if not names:
        return None
    host = SESSION_HOSTS[platform]
    with tempfile.TemporaryDirectory(prefix="ops-cookies-") as tmp:
        copy = Path(tmp) / "Cookies"
        shutil.copy2(db, copy)
        for suffix in ("-wal", "-shm"):
            extra = db.with_name(db.name + suffix)
            if extra.is_file():
                shutil.copy2(extra, copy.with_name(copy.name + suffix))
        try:
            con = sqlite3.connect(copy)
            try:
                rows = con.execute(
                    "SELECT name, host_key, expires_utc FROM cookies WHERE name IN ("
                    + ",".join("?" * len(names))
                    + ") AND host_key LIKE ?",
                    (*names, f"%{host}"),
                ).fetchall()
            finally:
                con.close()
        except sqlite3.DatabaseError:
            return None
    if not rows:
        return None
    now = datetime.now(timezone.utc)
    best: dict[str, Any] | None = None
    for name, host_key, expires_utc in rows:
        expires = _chromium_time(expires_utc)
        if expires and datetime.fromisoformat(expires) <= now:
            continue  # expired session cookies do not count
        rank = names.index(name) if name in names else len(names)
        if best is None or rank < best["_rank"]:
            best = {"cookie": name, "host": host_key, "expires_at": expires, "_rank": rank}
    if best is None:
        return None
    best.pop("_rank", None)
    return best


def login_state(data_dir: Path, space_id: str, platform: str) -> dict[str, Any]:
    """Whether this workspace's saved profile still holds a live session.

    ``unknown`` means the profile was never opened (no cookie database yet);
    it is not an error and should read as "not checked" in the UI.
    """
    profile = profile_dir(data_dir, space_id)
    db = _cookie_db(profile)
    if db is None:
        return {"state": "unknown", "checked_at": utc_now(), "expires_at": None, "cookie": ""}
    try:
        stat = db.stat()
    except OSError:
        return {"state": "unknown", "checked_at": utc_now(), "expires_at": None, "cookie": ""}
    cache_key = f"{db}:{platform}"
    cached = _LOGIN_CACHE.get(cache_key)
    if cached and cached[0] == stat.st_mtime and cached[1] == stat.st_size:
        return cached[2]
    found = _read_session_cookie(db, platform)
    state = {
        "state": "logged_in" if found else "logged_out",
        "checked_at": utc_now(),
        "expires_at": (found or {}).get("expires_at"),
        "cookie": (found or {}).get("cookie", ""),
    }
    _LOGIN_CACHE[cache_key] = (stat.st_mtime, stat.st_size, state)
    return state


def _container_proxy_url(proxy: dict[str, Any]) -> str:
    """Turn ``browser_proxy`` output into the URL the container entrypoint gets.

    The entrypoint validates it and pins egress to that address, so an
    unparseable value must fail here rather than inside a container start.
    """
    from urllib.parse import quote, urlsplit

    server = str(proxy.get("server") or "")
    parts = urlsplit(server)
    if not parts.hostname or not parts.port:
        raise ProxyRouteError("proxy_unavailable", "This workspace proxy is incomplete. Set it again in Network.")
    credentials = ""
    username = proxy.get("username")
    if username:
        credentials = f"{quote(str(username), safe='')}:{quote(str(proxy.get('password') or ''), safe='')}@"
    return f"{parts.scheme or 'http'}://{credentials}{parts.hostname}:{parts.port}"


async def _container_surface(space: dict[str, Any], data_dir: Path, *, headless: bool, manual: bool) -> Any:
    """Attach to the workspace's own container instead of launching locally.

    Only reached when ``OPS_CLOUD_CONTAINERS=1``; the container owns the profile,
    the proxy and the exit IP, and this process owns nothing but the CDP link.
    """
    from app import cloud_container
    from app.warming_runner import RemoteWarmingSurface

    network = space.get("proxy") or {}
    try:
        proxy = browser_proxy(network)
    except ValueError:
        raise ProxyRouteError(
            "proxy_unavailable", "This workspace proxy is unavailable. Check its network settings.",
        ) from None
    if not proxy or not proxy.get("server"):
        raise ProxyRouteError(
            "container_needs_proxy",
            "A workspace container needs an exit proxy. Choose one in Network first.",
        )
    spec = cloud_container.Spec(
        space_id=space["id"],
        account=space["id"],
        proxy_url=_container_proxy_url(proxy),
        expected_ip=str(network.get("expected_ip") or ""),
    )
    info = await asyncio.to_thread(cloud_container.up, spec)
    viewport = space.get("viewport") or {"width": 1920, "height": 1080}
    return RemoteWarmingSurface(
        url=str(info.get("cdp") or ""),
        profile_dir=profile_dir(data_dir, space["id"]),
        context_options={"viewport": {"width": int(viewport["width"]), "height": int(viewport["height"])}},
        launch_args=[],
        headless=headless,
        home_url=space["home_url"] if manual else "about:blank",
        interactive=True,
    )


async def _open_surface(space: dict[str, Any], data_dir: Path, *, headless: bool | None, manual: bool) -> Any:
    from app import cloud_container

    if headless is None:
        headless = default_headless()
    if cloud_container.enabled():
        return await _container_surface(space, data_dir, headless=headless, manual=manual)
    return _surface_for(space, data_dir, headless=headless, manual=manual)


def _surface_for(space: dict[str, Any], data_dir: Path, *, headless: bool, manual: bool) -> Any:
    if SURFACE_FACTORY is not None:
        return SURFACE_FACTORY(space=space, data_dir=data_dir)
    from app.warming_runner import FacebookWarmingSurface, PlaywrightWarmingSurface

    profile = profile_dir(data_dir, space["id"])
    network = space.get("proxy") or {}
    # A batch node or external+relay chain gets its Playwright proxy after its private listener is ready.
    deferred = (network.get("type") == "proxy" and is_batch_route(network.get("id"))) or has_external_relay(network)
    try:
        proxy = browser_proxy(network) if not deferred else None
    except ValueError:
        raise ProxyRouteError(
            "proxy_unavailable", "This workspace proxy is unavailable. Check its network settings.",
        ) from None
    viewport = space.get("viewport") or {"width": 1920, "height": 1080}
    browser_env = dict(os.environ)
    browser_env.setdefault("OPS_BROWSER_LOCALE", "en-SG")
    browser_env.setdefault("OPS_BROWSER_TIMEZONE", "Asia/Singapore")
    browser_profile = build_profile(
        installed_chrome_version(), browser_env, identity=space["id"]
    )
    browser_profile = dataclasses.replace(
        browser_profile,
        viewport={"width": int(viewport["width"]), "height": int(viewport["height"])},
        outer={"width": int(viewport["width"]), "height": int(viewport["height"]) + 80},
    )
    context_options = browser_profile.context_options()
    context_options["viewport"] = dict(browser_profile.viewport)
    facebook = space.get("platform") == "facebook"
    surface_class = FacebookWarmingSurface if facebook else PlaywrightWarmingSurface
    return surface_class(
        profile_dir=profile,
        context_options=context_options,
        launch_args=browser_profile.launch_args(),
        init_script=browser_profile.init_script,
        cdp_metadata=browser_profile.cdp_metadata(),
        proxy=proxy,
        headless=headless,
        home_url=space["home_url"] if manual else "about:blank",
        interactive=True,
    )


async def start_space(path: Path, data_dir: Path, space_id: str, *, headless: bool | None = None,
                      manual: bool = True) -> dict[str, Any]:
    async with _space_lock(space_id):
        space = get_space(path, space_id)
        if space is None:
            raise KeyError(space_id)
        return await _start_locked(path, data_dir, space, headless=headless, manual=manual)


async def _start_locked(path: Path, data_dir: Path, space: dict[str, Any], *, headless: bool | None = None,
                        manual: bool = True, measure_network: bool = True) -> dict[str, Any]:
    space_id = space["id"]
    if space_id in LIVE:
        if cloud_browser.session_state(space_id) is None:
            raise RuntimeError("Browser session is closing. Try again shortly.")
        if manual:
            _MANUAL.add(space_id)
        return {"space_id": space_id, "status": "running", "reused": True}
    set_space_status(path, space_id, "starting")
    surface = None
    pinned_proxy = None
    from app import cloud_container

    containerised = cloud_container.enabled()
    try:
        surface = await _open_surface(space, data_dir, headless=headless, manual=manual)
        if not containerised:
            pinned_proxy = await cloud_browser.attach_pinned_proxy(space, surface)
            if pinned_proxy is not None:
                _PINNED_PROXIES[space_id] = pinned_proxy
        await asyncio.wait_for(surface.open_session(), timeout=120 if containerised else 90)
        LIVE[space_id] = surface
        cloud_browser.opened(space, surface, lambda: stop_space(path, space_id, expected_surface=surface),
                             automation_busy=lambda: has_live_execution(path, space_id))
        set_space_status(path, space_id, "running")
        if measure_network:
            asyncio.create_task(_remember_egress(path, space_id, surface))
    except (Exception, asyncio.CancelledError) as exc:
        LIVE.pop(space_id, None)
        await cloud_browser.closed(space_id)
        if surface is not None:
            with contextlib.suppress(Exception):
                await surface.close()
        await _close_pinned_proxy(space_id)
        if isinstance(exc, asyncio.CancelledError):
            set_space_status(path, space_id, "stopped")
            raise
        if isinstance(exc, ProxyRouteError):
            set_space_status(path, space_id, "failed", error=str(exc))
            raise
        if isinstance(pinned_proxy, (PinnedRoute, cloud_browser.PinnedRoute)):
            message = "Browser did not start with this node. Test the node or select another one."
            set_space_status(path, space_id, "failed", error=message)
            raise ProxyRouteError("proxy_browser_failed", message) from None
        message = "Browser did not start. Check the workspace network and retry."
        set_space_status(path, space_id, "failed", error=message)
        logging.getLogger(__name__).warning("Cloud workspace %s startup failed (%s)", space_id, type(exc).__name__)
        raise RuntimeError(message) from None
    if manual:
        _MANUAL.add(space_id)
    return {"space_id": space_id, "status": "running", "reused": False}


async def _close_pinned_proxy(space_id: str) -> None:
    pinned = _PINNED_PROXIES.pop(space_id, None)
    if pinned is not None:
        await pinned.close()


async def _close_space(path: Path, space_id: str) -> None:
    from app import cloud_container

    set_space_status(path, space_id, "stopping")
    try:
        await cloud_browser.closed(space_id)
        caster = CASTERS.get(space_id)
        if caster is not None:
            await caster.stop()
            CASTERS.pop(space_id, None)
        surface = LIVE.get(space_id)
        try:
            if surface is not None:
                await surface.close()
        finally:
            await _close_pinned_proxy(space_id)
            if cloud_container.enabled():
                await asyncio.to_thread(cloud_container.down, space_id)
    except Exception:
        set_space_status(path, space_id, "failed", error="Could not stop the workspace. Retry stopping it.")
        raise
    LIVE.pop(space_id, None)
    _MANUAL.discard(space_id)
    set_space_status(path, space_id, "stopped")


async def _stop_locked(path: Path, space_id: str, tasks: list[tuple[str, asyncio.Task]]) -> None:
    with connect(path) as conn:
        ids = [row[0] for row in conn.execute(
            "SELECT id FROM cloud_executions WHERE space_id=? AND status IN ('queued', 'running')", (space_id,),
        )]
    for execution_id in ids:
        task = _cancel_execution(path, execution_id)
        if task is not None:
            tasks.append((execution_id, task))
    await _close_space(path, space_id)


async def _join_stopped(path: Path, tasks: list[tuple[str, asyncio.Task]]) -> None:
    # A canceled execution can take the lifecycle lock in its finalizer.
    for execution_id, task in tasks:
        with contextlib.suppress(asyncio.CancelledError):
            await asyncio.shield(task)
        _finish(path, execution_id, "stopped")


async def stop_space(path: Path, space_id: str, *, expected_surface: Any = None) -> dict[str, Any]:
    tasks = []
    try:
        async with _space_lock(space_id):
            if expected_surface is not None and LIVE.get(space_id) is not expected_surface:
                return {"space_id": space_id, "status": "unchanged"}
            await _stop_locked(path, space_id, tasks)
    finally:
        await _join_stopped(path, tasks)
    return {"space_id": space_id, "status": "stopped"}


class LaunchConflict(RuntimeError):
    pass


_LaunchKey = tuple[Path, str, str]
_LAUNCHES: dict[_LaunchKey, tuple[bytes, asyncio.Task]] = {}
_LAUNCHED: OrderedDict[_LaunchKey, tuple[bytes, dict[str, Any]]] = OrderedDict()


async def launch_space(path: Path, data_dir: Path, space_id: str, *, action: Literal["start", "restart"],
                       request_id: str, changes: dict[str, Any],
                       validate: Callable[[dict[str, Any]], dict[str, Any]]) -> dict[str, Any]:
    key = (path, space_id, request_id)
    fingerprint = hashlib.sha256(json.dumps([action, changes], sort_keys=True).encode()).digest()
    if saved := _LAUNCHED.get(key):
        if saved[0] != fingerprint:
            raise LaunchConflict("Request ID was already used for different settings")
        return saved[1]
    if pending := _LAUNCHES.get(key):
        if pending[0] != fingerprint:
            raise LaunchConflict("Request ID is in use for different settings")
        return await asyncio.shield(pending[1])

    async def apply() -> dict[str, Any]:
        tasks = []
        try:
            async with _space_lock(space_id):
                with connect(path) as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    space = _row(conn.execute(
                        "SELECT * FROM cloud_spaces WHERE id=? AND archived_at IS NULL", (space_id,),
                    ).fetchone())
                    if space is None:
                        raise KeyError(space_id)
                    active = (space["status"] not in ("stopped", "failed") or space_id in LIVE
                              or _has_live_execution(conn, space_id))
                    if action == "start" and active:
                        raise LaunchConflict("Workspace state changed. Refresh before starting or restarting.")
                    validated = validate(space)
                    try:
                        updated = _prepare_space_settings(conn, space, validated)
                    except RuntimeError as exc:
                        raise LaunchConflict(str(exc)) from None
                if action == "restart":
                    await _stop_locked(path, space_id, tasks)
                if validated:
                    with connect(path) as conn:
                        _write_space_settings(conn, space, updated)
                result = await _start_locked(path, data_dir, updated)
                return {**result, "expires_at": cloud_browser.session_expires_at(space_id)}
        finally:
            await _join_stopped(path, tasks)

    def remember(task: asyncio.Task) -> None:
        _LAUNCHES.pop(key, None)
        if not task.cancelled() and task.exception() is None:
            _LAUNCHED[key] = (fingerprint, task.result())
            if len(_LAUNCHED) > 256:
                _LAUNCHED.popitem(last=False)

    task = asyncio.create_task(apply())
    _LAUNCHES[key] = (fingerprint, task)
    task.add_done_callback(remember)
    return await asyncio.shield(task)


async def dom_diag(space_id: str) -> dict[str, Any]:
    from app.cloud_execution import dom_diag as _diag

    surface = LIVE.get(space_id)
    if surface is None:
        raise LookupError(space_id)
    return await _diag(surface)


async def dom_snapshot(space_id: str) -> dict[str, Any]:
    from app.cloud_execution import dom_snapshot as _snapshot

    surface = LIVE.get(space_id)
    if surface is None:
        raise LookupError(space_id)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    data_dir = Path(surface.profile_dir).parent.parent
    dest = data_dir / "dom-snapshots" / f"{space_id}-{stamp}.html"
    return await _snapshot(surface, dest)


async def dom_probe(space_id: str) -> dict[str, Any]:
    surface = LIVE.get(space_id)
    if surface is None:
        raise RuntimeError("workspace is not running")
    from app.cloud_execution import feed_probe
    return await feed_probe(surface)


EGRESS_PROBE = """async () => {
  const response = await fetch('https://api.ipify.org?format=json', {cache: 'no-store'});
  if (!response.ok) throw new Error('ipify ' + response.status);
  const body = await response.json();
  return String(body.ip || '');
}"""


def record_egress(path: Path, space_id: str, ip: str) -> None:
    """Remember the last measured public exit so a card can name it without a probe."""
    try:
        ip = str(ipaddress.ip_address(ip))
    except ValueError:
        return
    with connect(path) as conn:
        conn.execute("UPDATE cloud_spaces SET egress_json=? WHERE id=?",
                     (json.dumps({"ip": ip, "at": utc_now()}), space_id))


async def egress_ip(space_id: str, *, timeout: float = 20.0) -> dict[str, Any]:
    """Ask the running browser what public address it reaches the internet from."""
    surface = LIVE.get(space_id)
    if surface is None:
        raise RuntimeError("workspace is not running")
    try:
        ip = await asyncio.wait_for(surface.page.evaluate(EGRESS_PROBE), timeout=timeout)
    except Exception as exc:  # a blocked egress is an answer, not a crash
        return {"ip": "", "error": f"{type(exc).__name__}: {exc}"[:300]}
    try:
        return {"ip": str(ipaddress.ip_address(str(ip).strip())), "error": ""}
    except ValueError:
        return {"ip": "", "error": "The egress probe did not return an IP address."}


async def _remember_egress(path: Path, space_id: str, surface: Any, *, delay: float = 3.0) -> None:
    await asyncio.sleep(delay)
    if LIVE.get(space_id) is not surface:
        return
    try:
        await measure_egress(path, space_id, timeout=15.0)
    except Exception:
        logging.getLogger(__name__).warning("Cloud workspace %s egress measurement failed", space_id)


async def measure_egress(path: Path, space_id: str, *, timeout: float = 20.0) -> dict[str, Any]:
    surface = LIVE.get(space_id)
    if surface is None or cloud_browser.session_expires_at(space_id) is None:
        return {"ip": "", "error": "No ready workspace session to measure."}
    result = await egress_ip(space_id, timeout=timeout)
    if LIVE.get(space_id) is not surface or cloud_browser.session_expires_at(space_id) is None:
        return {"ip": "", "error": "The workspace session changed before the measurement completed."}
    if result["ip"]:
        record_egress(path, space_id, result["ip"])
    else:
        result["error"] = "Could not measure this browser's egress IP."
    return result


async def screenshot(path: Path, space_id: str, *, full_page: bool = False) -> bytes:
    surface = LIVE.get(space_id)
    if surface is None:
        raise RuntimeError("workspace is not running")
    return await surface.page.screenshot(type="jpeg", quality=70, full_page=full_page, timeout=5000)


ITEM_TEXT_LIMIT = 200


def record_execution_item(path: Path, execution_id: str, row: dict[str, Any]) -> None:
    """Store one watched item the moment its outcome is known.

    Rows are written one at a time rather than batched at the end of a run, so a
    run that is stopped, cancelled or crashes still keeps everything it already
    watched.  ``text`` is clipped here, which makes this the one place that
    guarantees the column width.
    """
    liked = 1 if row.get("liked") else 0
    reason = "" if liked else str(row.get("skipped_reason") or "")
    with connect(path) as conn:
        conn.execute(
            "INSERT INTO cloud_execution_items "
            "(execution_id, seq, item_key, author, text, dwell_ms, likeable, liked, skipped_reason, recorded_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(execution_id, seq) DO NOTHING",
            (
                execution_id,
                int(row.get("seq") or 0),
                str(row.get("item_key") or "")[:500],
                str(row.get("author") or "")[:120],
                str(row.get("text") or "")[:ITEM_TEXT_LIMIT],
                max(0, int(row.get("dwell_ms") or 0)),
                1 if row.get("likeable") else 0,
                liked,
                reason or None,
                utc_now(),
            ),
        )


def list_execution_items(path: Path, execution_id: str) -> list[dict[str, Any]]:
    """Every watched item of one run, in the order it was watched."""
    with connect(path) as conn:
        return _list_execution_items(conn, execution_id)


def _list_execution_items(conn: Any, execution_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT seq, author, text, dwell_ms, likeable, liked, skipped_reason, recorded_at "
        "FROM cloud_execution_items WHERE execution_id=? ORDER BY seq",
        (execution_id,),
    ).fetchall()
    return [
        {
            "seq": int(row["seq"]),
            "author": row["author"] or "",
            "text": row["text"] or "",
            "dwell_ms": int(row["dwell_ms"]),
            "likeable": bool(row["likeable"]),
            "liked": bool(row["liked"]),
            "skipped_reason": row["skipped_reason"],
            "recorded_at": row["recorded_at"],
        }
        for row in rows
    ]


def _execution_item_counts(conn: Any, execution_id: str) -> tuple[int, int]:
    row = conn.execute(
        "SELECT COUNT(*) AS watched, COALESCE(SUM(liked), 0) AS liked "
        "FROM cloud_execution_items WHERE execution_id=?",
        (execution_id,),
    ).fetchone()
    return int(row["watched"]), int(row["liked"])


def _finish(path: Path, execution_id: str, status: str, error: str = "") -> None:
    """Close a run and count what it did straight from ``cloud_execution_items``.

    The rows are the truth: ``items_done`` is how many were recorded and
    ``likes_done`` how many of those carry ``liked=1``, so the columns can never
    drift from the table.  Counting happens in the same connection as the update.
    """
    with connect(path) as conn:
        watched, liked = _execution_item_counts(conn, execution_id)
        conn.execute(
            "UPDATE cloud_executions SET status=?, finished_at=?, items_done=?, likes_done=?, error=? "
            "WHERE id=? AND status IN ('queued', 'running')",
            (status, utc_now(), watched, liked, error, execution_id),
        )


def _cancel_execution(path: Path, execution_id: str) -> asyncio.Task | None:
    task = _EXECUTIONS.get(execution_id)
    if task is not None and not task.done():
        if task not in _CANCEL_REQUESTED:
            _CANCEL_REQUESTED.add(task)
            task.cancel()
    else:
        _finish(path, execution_id, "stopped")
    return task


async def stop_execution(path: Path, execution_id: str) -> dict[str, Any] | None:
    task = _cancel_execution(path, execution_id)
    if task is not None:
        with contextlib.suppress(asyncio.CancelledError):
            await task
        _finish(path, execution_id, "stopped")
    return get_execution(path, execution_id)


async def run_execution(path: Path, execution_id: str, *, data_dir: Path, headless: bool | None = None,
                        rng: Any = None) -> str:
    execution = get_execution(path, execution_id)
    if execution is None:
        raise KeyError(execution_id)
    with connect(path) as conn:
        claimed = conn.execute(
            "UPDATE cloud_executions SET status='running', started_at=? WHERE id=? AND status='queued'",
            (utc_now(), execution_id),
        ).rowcount
    if not claimed:
        return get_execution(path, execution_id)["status"]

    space_id = execution["space_id"]
    status, error = "failed", "Execution interrupted"
    owned_surface = None
    try:
        script = WarmingScript.build(execution["script_id"], execution["params"])
        space = get_space(path, space_id)
        if space is None:
            raise KeyError(space_id)
        if platform_of(script.script_id) != space["platform"]:
            error = "This script requires a workspace for the same platform"
            return status
        started = await start_space(path, data_dir, space_id, headless=headless, manual=False)
        surface = LIVE[space_id]
        if not started["reused"]:
            owned_surface = surface
        lock = cloud_browser.control_lock(space_id)
        if lock is None:
            raise RuntimeError("Workspace browser is closing")
        async with lock:
            result = await cloud_execution.drive(
                script, surface, deadline=time.monotonic() + script.max_duration_seconds,
                rng=rng or random.Random(),
                record=lambda row: record_execution_item(path, execution_id, row),
            )
        status, error = result.status, result.error
    except asyncio.CancelledError:
        status, error = "stopped", ""
        raise
    except Exception as exc:
        error = "Workspace automation could not start or complete. Check the browser session and retry."
        logging.getLogger(__name__).warning("Cloud execution %s failed (%s)", execution_id, type(exc).__name__)
    finally:
        try:
            if owned_surface is not None:
                async with _space_lock(space_id):
                    if LIVE.get(space_id) is owned_surface and space_id not in _MANUAL:
                        await _close_space(path, space_id)
        finally:
            _finish(path, execution_id, status, error)
    return status


def launch_execution(path: Path, data_dir: Path, execution_id: str, *, headless: bool | None = None) -> None:
    task = asyncio.create_task(run_execution(path, execution_id, data_dir=data_dir, headless=headless))
    _EXECUTIONS[execution_id] = task
    def forget(finished: asyncio.Task) -> None:
        _EXECUTIONS.pop(execution_id, None)
        _CANCEL_REQUESTED.discard(finished)

    task.add_done_callback(forget)


async def shutdown_cloud(path: Path) -> None:
    for execution_id in tuple(_EXECUTIONS):
        await stop_execution(path, execution_id)
    for space_id in tuple(LIVE):
        await stop_space(path, space_id)


async def tick(path: Path, data_dir: Path, *, now: datetime | None = None, headless: bool | None = None) -> list[str]:
    moment = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    created: list[str] = []
    for schedule in due_schedules(path, moment):
        try:
            execution_id = fire_schedule(path, schedule["id"], due_at=moment)
        except (RuntimeError, KeyError):
            continue
        except ValueError as exc:
            logging.getLogger(__name__).warning("Cloud schedule %s was skipped: %s", schedule["id"], exc)
            continue
        if execution_id is not None:
            created.append(execution_id)
            launch_execution(path, data_dir, execution_id, headless=headless)
    return created


async def scheduler_loop(path: Path, data_dir: Path, *, interval_seconds: int = 60,
                         stop: asyncio.Event | None = None, headless: bool | None = None) -> None:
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
    page = surface.page
    if caster is not None and caster._page is not page:
        CASTERS.pop(space_id, None)
        await caster.stop()
        caster = None
    if caster is None:
        caster = Screencaster(page)
        await caster.start()
        CASTERS[space_id] = caster
    return caster


async def stream_jpeg(space_id: str, *, timeout: float = 10.0, min_interval: float = 0.12, page: Any = None):
    """Yield multipart JPEG frames for ``multipart/x-mixed-replace``."""
    caster = await cast_for(space_id)
    if page is not None and caster._page is not page:
        return
    queue = caster.subscribe()
    try:
        # The newest frame is sent once so a viewer never waits for the next
        # change; after that the loop paces itself on the queue.  Yielding
        # ``_last`` on every pass would spin at CPU speed and flood the socket
        # (measured: 150k frames in 6 s, 3 GB).
        first = True
        while caster._task is not None and not caster._task.done():
            if first and caster._last is not None:
                frame = caster._last
                first = False
            else:
                try:
                    frame = await asyncio.wait_for(queue.get(), timeout=timeout)
                except asyncio.TimeoutError:
                    continue
                first = False
            if CASTERS.get(space_id) is not caster:
                return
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
        if not caster._viewers and CASTERS.get(space_id) is caster:
            CASTERS.pop(space_id, None)
            await caster.stop()


# --------------------------------------------------------------------------
# stats
# --------------------------------------------------------------------------
STATS_WINDOWS = {"today": 1, "7d": 7, "30d": 30}

_TERMINAL_SQL = "('succeeded', 'failed', 'needs_login', 'stopped')"
_SECONDS_SQL = (
    "COALESCE(SUM(CASE WHEN e.started_at IS NOT NULL AND e.finished_at IS NOT NULL "
    "THEN max(0, CAST(strftime('%s', e.finished_at) AS INTEGER) - CAST(strftime('%s', e.started_at) AS INTEGER)) "
    "ELSE 0 END), 0)"
)
_ABNORMAL_SQL = "COALESCE(SUM(CASE WHEN e.finished_at IS NULL THEN 1 ELSE 0 END), 0)"


def space_stats(path: Path, *, window: str = "7d", platform: str | None = None) -> dict[str, Any]:
    """Aggregate terminal executions per workspace for the data page.

    Runs are counted by the local date of ``started_at``; a terminal execution
    that never finished still counts as a run, contributes no seconds and is
    reported as abnormal.  Aggregation stays in SQLite — three grouped queries
    feed every workspace, including the ones with no runs at all.
    """
    buckets = STATS_WINDOWS.get(window)
    if buckets is None:
        raise ValueError(f"unknown stats window {window!r}")
    start_day = date.today() - timedelta(days=buckets - 1)
    since = f"-{buckets - 1} days"
    scope = (
        "FROM cloud_executions e JOIN cloud_spaces s ON s.id = e.space_id "
        f"WHERE e.status IN {_TERMINAL_SQL} AND s.archived_at IS NULL "
        "AND date(e.started_at, 'localtime') >= date('now', 'localtime', ?) "
        "AND (? IS NULL OR s.platform = ?)"
    )
    with connect(path) as conn:
        grouped = conn.execute(
            "SELECT e.space_id AS space_id, COUNT(*) AS runs, "
            f"{_SECONDS_SQL} AS seconds, {_ABNORMAL_SQL} AS abnormal, "
            "(SELECT MAX(last.started_at) FROM cloud_executions last "
            f"WHERE last.space_id = e.space_id AND last.status IN {_TERMINAL_SQL}) AS last_run_at "
            f"{scope} GROUP BY e.space_id",
            (since, platform, platform),
        ).fetchall()
        if buckets == 1:
            todays = grouped
        else:
            todays = conn.execute(
                "SELECT e.space_id AS space_id, COUNT(*) AS runs, "
                f"{_SECONDS_SQL} AS seconds "
                f"{scope} AND date(e.started_at, 'localtime') = date('now', 'localtime') "
                "GROUP BY e.space_id",
                (since, platform, platform),
            ).fetchall()
        dailies = conn.execute(
            "SELECT e.space_id AS space_id, date(e.started_at, 'localtime') AS day, COUNT(*) AS runs "
            f"{scope} GROUP BY e.space_id, day",
            (since, platform, platform),
        ).fetchall()

    per_window = {row["space_id"]: row for row in grouped}
    per_today = {row["space_id"]: row for row in todays}
    daily: dict[str, list[int]] = {}
    for row in dailies:
        try:
            day = date.fromisoformat(str(row["day"]))
        except ValueError:
            continue
        offset = (day - start_day).days
        if not 0 <= offset < buckets:
            continue
        daily.setdefault(row["space_id"], [0] * buckets)[offset] += int(row["runs"] or 0)

    totals = {"accounts": 0, "runs": 0, "seconds": 0, "abnormal": 0}
    rows: list[dict[str, Any]] = []
    for space in list_spaces(path):
        if platform is not None and space["platform"] != platform:
            continue
        space_id = space["id"]
        aggregate = per_window.get(space_id)
        today_aggregate = per_today.get(space_id)
        network = space.get("network") or network_summary(space.get("proxy"))
        row: dict[str, Any] = {
            "space_id": space_id,
            "name": space["name"],
            "platform": space["platform"],
            "account_handle": space.get("account_handle") or "",
        }
        if network.get("exit"):
            row["exit"] = network["exit"]
        row["relay"] = network.get("relay", "")
        row["relay_mode"] = network.get("relay_mode", "none")
        row["exit_kind"] = network.get("exit_kind", "none")
        row["exit_label"] = network.get("exit_label", "")
        row["today"] = {
            "runs": int(today_aggregate["runs"]) if today_aggregate else 0,
            "seconds": int(today_aggregate["seconds"]) if today_aggregate else 0,
        }
        row["window"] = {
            "runs": int(aggregate["runs"]) if aggregate else 0,
            "seconds": int(aggregate["seconds"]) if aggregate else 0,
        }
        row["last_run_at"] = (aggregate["last_run_at"] if aggregate else None) or None
        row["daily"] = daily.get(space_id) or [0] * buckets
        totals["accounts"] += 1
        totals["runs"] += row["window"]["runs"]
        totals["seconds"] += row["window"]["seconds"]
        totals["abnormal"] += int(aggregate["abnormal"]) if aggregate else 0
        rows.append(row)
    rows.sort(key=lambda item: (-item["window"]["seconds"], item["name"]))
    generated_at = utc_now()
    if generated_at.endswith("+00:00"):
        generated_at = generated_at[:-6] + "Z"
    return {"window": window, "generated_at": generated_at, "totals": totals, "rows": rows}
