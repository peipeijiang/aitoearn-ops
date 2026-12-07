"""SQLite persistence for account warming.

One schema module, one row shape per domain object.  Status changes go through
``_advance_run`` so the run state machine in :mod:`app.warming` is the only
authority on legal transitions; a caller cannot write a terminal state from a
terminal state even by accident.
"""
from __future__ import annotations

import json
import sqlite3
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from app.db import connect, utc_now
from app.warming import (
    MAX_ACCOUNTS_PER_PROXY,
    RUN_TRANSITIONS,
    TERMINAL_RUN_STATUSES,
    WarmingPlan,
    normalize_weights,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS warming_accounts (
    id TEXT PRIMARY KEY,
    platform TEXT NOT NULL DEFAULT 'tiktok',
    handle TEXT NOT NULL,
    display_name TEXT NOT NULL DEFAULT '',
    credential_ref TEXT NOT NULL DEFAULT '',
    proxy_label TEXT NOT NULL DEFAULT '',
    proxy_json TEXT NOT NULL DEFAULT '',
    egress_json TEXT NOT NULL DEFAULT '',
    search_terms_json TEXT NOT NULL DEFAULT '[]',
    profile_seed INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'active' CHECK (state IN ('active', 'paused', 'retired')),
    session_state TEXT NOT NULL DEFAULT 'unknown' CHECK (session_state IN ('unknown', 'logged_in', 'logged_out')),
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (platform, handle)
);

CREATE TABLE IF NOT EXISTS warming_plans (
    account_id TEXT PRIMARY KEY REFERENCES warming_accounts(id) ON DELETE CASCADE,
    sessions_per_day INTEGER NOT NULL DEFAULT 2,
    session_min_seconds INTEGER NOT NULL DEFAULT 240,
    session_max_seconds INTEGER NOT NULL DEFAULT 600,
    window_start TEXT NOT NULL DEFAULT '09:00',
    window_end TEXT NOT NULL DEFAULT '23:00',
    cooldown_minutes INTEGER NOT NULL DEFAULT 180,
    timezone TEXT NOT NULL DEFAULT 'America/Mexico_City',
    weights_json TEXT NOT NULL DEFAULT '{}',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS warming_runs (
    id TEXT PRIMARY KEY,
    account_id TEXT NOT NULL REFERENCES warming_accounts(id) ON DELETE CASCADE,
    status TEXT NOT NULL CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'skipped', 'needs_login')),
    trigger TEXT NOT NULL CHECK (trigger IN ('scheduler', 'manual')),
    scheduled_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    skip_reason TEXT,
    error TEXT,
    actions_done INTEGER NOT NULL DEFAULT 0,
    actions_failed INTEGER NOT NULL DEFAULT 0,
    proxy_used TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_warming_runs_account
    ON warming_runs(account_id, scheduled_at DESC);
CREATE INDEX IF NOT EXISTS idx_warming_runs_status
    ON warming_runs(status);

CREATE TABLE IF NOT EXISTS warming_actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES warming_runs(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    kind TEXT NOT NULL,
    params_json TEXT NOT NULL DEFAULT '{}',
    outcome TEXT NOT NULL CHECK (outcome IN ('done', 'failed', 'skipped')),
    duration_ms INTEGER NOT NULL DEFAULT 0,
    detail TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    UNIQUE (run_id, seq)
);
"""


def init_warming_schema(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with connect(path) as conn:
        conn.executescript(SCHEMA)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_ts(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _account_row(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    account = dict(row)
    raw_proxy = account.pop("proxy_json", "")
    try:
        proxy = json.loads(raw_proxy) if raw_proxy else None
    except json.JSONDecodeError:
        proxy = None
    account["proxy"] = proxy if isinstance(proxy, dict) else None
    raw_egress = account.pop("egress_json", "")
    try:
        egress = json.loads(raw_egress) if raw_egress else None
    except json.JSONDecodeError:
        egress = None
    account["egress"] = egress if isinstance(egress, dict) else None
    raw_terms = account.pop("search_terms_json", "[]")
    try:
        terms = json.loads(raw_terms or "[]")
    except json.JSONDecodeError:
        terms = []
    account["search_terms"] = [str(term) for term in terms if str(term).strip()]
    return account


def accounts_on_proxy(path: Path, proxy_label: str, *, exclude: str = "") -> int:
    """How many accounts would share one exit address; blank means direct."""
    if not proxy_label:
        return 0
    with connect(path) as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM warming_accounts"
            " WHERE proxy_label = ? AND state != 'retired' AND id != ?",
            (proxy_label, exclude),
        ).fetchone()
    return int(row["n"]) if row else 0


def create_account(
    path: Path,
    *,
    handle: str,
    platform: str = "tiktok",
    display_name: str = "",
    credential_ref: str = "",
    proxy_label: str = "",
    proxy: dict[str, str] | None = None,
    search_terms: list[str] | None = None,
    profile_seed: int | None = None,
    plan: WarmingPlan | None = None,
) -> dict[str, Any]:
    if proxy_label and accounts_on_proxy(path, proxy_label) >= MAX_ACCOUNTS_PER_PROXY:
        raise ValueError(
            f"proxy {proxy_label!r} already carries {MAX_ACCOUNTS_PER_PROXY} accounts"
        )
    account_id = f"warm-{secrets.token_hex(4)}"
    now = utc_now()
    seed = profile_seed if profile_seed is not None else secrets.randbelow(2**31)
    with connect(path) as conn:
        conn.execute(
            """
            INSERT INTO warming_accounts
                (id, platform, handle, display_name, credential_ref, proxy_label,
                 proxy_json, search_terms_json, profile_seed, state, session_state,
                 created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', 'unknown', ?, ?)
            """,
            (
                account_id, platform, handle, display_name, credential_ref, proxy_label,
                json.dumps(proxy, ensure_ascii=False) if proxy else "",
                json.dumps([str(t).strip() for t in (search_terms or []) if str(t).strip()],
                           ensure_ascii=False),
                seed, now, now,
            ),
        )
        _write_plan(conn, account_id, plan or WarmingPlan(account_id=account_id))
    return get_account(path, account_id) or {}


def get_account(path: Path, account_id: str) -> dict[str, Any] | None:
    with connect(path) as conn:
        row = conn.execute("SELECT * FROM warming_accounts WHERE id = ?", (account_id,)).fetchone()
        account = _account_row(row)
        if account is None:
            return None
        account["plan"] = _read_plan(conn, account_id)
    return account


def list_accounts(path: Path) -> list[dict[str, Any]]:
    with connect(path) as conn:
        rows = conn.execute("SELECT * FROM warming_accounts ORDER BY created_at").fetchall()
        accounts = [account for account in map(_account_row, rows) if account is not None]
        for account in accounts:
            account["plan"] = _read_plan(conn, account["id"])
    return accounts


def set_account_state(path: Path, account_id: str, state: str) -> dict[str, Any] | None:
    if state not in ("active", "paused", "retired"):
        raise ValueError(f"unknown account state {state!r}")
    with connect(path) as conn:
        conn.execute(
            "UPDATE warming_accounts SET state = ?, updated_at = ? WHERE id = ?",
            (state, utc_now(), account_id),
        )
    return get_account(path, account_id)


def set_account_proxy(
    path: Path, account_id: str, *, proxy_label: str, proxy: dict[str, str] | None
) -> dict[str, Any] | None:
    """Bind an account to one exit address; the ≤3 per-address cap still applies."""
    if proxy_label and accounts_on_proxy(path, proxy_label, exclude=account_id) >= MAX_ACCOUNTS_PER_PROXY:
        raise ValueError(f"proxy {proxy_label!r} already carries {MAX_ACCOUNTS_PER_PROXY} accounts")
    with connect(path) as conn:
        conn.execute(
            "UPDATE warming_accounts SET proxy_label = ?, proxy_json = ?, updated_at = ? WHERE id = ?",
            (proxy_label, json.dumps(proxy, ensure_ascii=False) if proxy else "", utc_now(), account_id),
        )
    return get_account(path, account_id)


def set_egress(path: Path, account_id: str, payload: dict[str, Any]) -> None:
    """Remember the last observed exit identity for this account."""
    with connect(path) as conn:
        conn.execute(
            "UPDATE warming_accounts SET egress_json = ?, updated_at = ? WHERE id = ?",
            (json.dumps(payload, ensure_ascii=False), utc_now(), account_id),
        )


def set_session_state(path: Path, account_id: str, session_state: str, *, error: str | None = None) -> None:
    if session_state not in ("unknown", "logged_in", "logged_out"):
        raise ValueError(f"unknown session state {session_state!r}")
    with connect(path) as conn:
        conn.execute(
            "UPDATE warming_accounts SET session_state = ?, last_error = ?, updated_at = ? WHERE id = ?",
            (session_state, error, utc_now(), account_id),
        )


# -- plans -----------------------------------------------------------------
def _write_plan(conn: sqlite3.Connection, account_id: str, plan: WarmingPlan) -> None:
    conn.execute(
        """
        INSERT INTO warming_plans
            (account_id, sessions_per_day, session_min_seconds, session_max_seconds,
             window_start, window_end, cooldown_minutes, timezone, weights_json, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(account_id) DO UPDATE SET
            sessions_per_day = excluded.sessions_per_day,
            session_min_seconds = excluded.session_min_seconds,
            session_max_seconds = excluded.session_max_seconds,
            window_start = excluded.window_start,
            window_end = excluded.window_end,
            cooldown_minutes = excluded.cooldown_minutes,
            timezone = excluded.timezone,
            weights_json = excluded.weights_json,
            updated_at = excluded.updated_at
        """,
        (
            account_id,
            plan.sessions_per_day,
            plan.session_min_seconds,
            plan.session_max_seconds,
            plan.window_start,
            plan.window_end,
            plan.cooldown_minutes,
            plan.timezone,
            json.dumps(normalize_weights(plan.weights), ensure_ascii=False, sort_keys=True),
            utc_now(),
        ),
    )


def _read_plan(conn: sqlite3.Connection, account_id: str) -> WarmingPlan:
    row = conn.execute("SELECT * FROM warming_plans WHERE account_id = ?", (account_id,)).fetchone()
    if row is None:
        return WarmingPlan(account_id=account_id)
    try:
        weights = json.loads(row["weights_json"] or "{}")
    except json.JSONDecodeError:
        weights = {}
    return WarmingPlan(
        account_id=account_id,
        sessions_per_day=row["sessions_per_day"],
        session_min_seconds=row["session_min_seconds"],
        session_max_seconds=row["session_max_seconds"],
        window_start=row["window_start"],
        window_end=row["window_end"],
        cooldown_minutes=row["cooldown_minutes"],
        timezone=row["timezone"],
        weights=weights or None,
    )


def update_plan(path: Path, account_id: str, **changes: Any) -> WarmingPlan:
    current = get_account(path, account_id)
    if current is None:
        raise KeyError(account_id)
    plan: WarmingPlan = current["plan"]
    merged = {
        "account_id": account_id,
        "sessions_per_day": plan.sessions_per_day,
        "session_min_seconds": plan.session_min_seconds,
        "session_max_seconds": plan.session_max_seconds,
        "window_start": plan.window_start,
        "window_end": plan.window_end,
        "cooldown_minutes": plan.cooldown_minutes,
        "timezone": plan.timezone,
        "weights": plan.weights,
    }
    merged.update({key: value for key, value in changes.items() if value is not None})
    updated = WarmingPlan(**merged)
    with connect(path) as conn:
        _write_plan(conn, account_id, updated)
    return updated


# -- runs ------------------------------------------------------------------
def create_run(path: Path, *, account_id: str, trigger: str, proxy_used: str = "") -> dict[str, Any]:
    if trigger not in ("scheduler", "manual"):
        raise ValueError(f"unknown trigger {trigger!r}")
    run_id = f"run-{secrets.token_hex(6)}"
    now = utc_now()
    with connect(path) as conn:
        conn.execute(
            """
            INSERT INTO warming_runs
                (id, account_id, status, trigger, scheduled_at, proxy_used, created_at)
            VALUES (?, ?, 'queued', ?, ?, ?, ?)
            """,
            (run_id, account_id, trigger, now, proxy_used, now),
        )
    return get_run(path, run_id) or {}


def get_run(path: Path, run_id: str) -> dict[str, Any] | None:
    with connect(path) as conn:
        row = conn.execute("SELECT * FROM warming_runs WHERE id = ?", (run_id,)).fetchone()
        run = dict(row) if row else None
        if run is None:
            return None
        actions = conn.execute(
            "SELECT * FROM warming_actions WHERE run_id = ? ORDER BY seq", (run_id,)
        ).fetchall()
        run["actions"] = [dict(action) for action in actions]
    return run


def list_runs(path: Path, *, account_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
    query = "SELECT * FROM warming_runs"
    params: list[Any] = []
    if account_id:
        query += " WHERE account_id = ?"
        params.append(account_id)
    query += " ORDER BY scheduled_at DESC, rowid DESC LIMIT ?"
    params.append(max(1, min(500, limit)))
    with connect(path) as conn:
        return [dict(row) for row in conn.execute(query, params).fetchall()]


def _advance_run(conn: sqlite3.Connection, run_id: str, to_status: str, **fields: Any) -> None:
    row = conn.execute("SELECT status FROM warming_runs WHERE id = ?", (run_id,)).fetchone()
    if row is None:
        raise KeyError(run_id)
    current = row["status"]
    if to_status not in RUN_TRANSITIONS.get(current, ()):
        raise ValueError(f"run {run_id} cannot move {current} -> {to_status}")
    assignments = ["status = ?"]
    values: list[Any] = [to_status]
    for column, value in fields.items():
        assignments.append(f"{column} = ?")
        values.append(value)
    if to_status == "running":
        assignments.append("started_at = ?")
        values.append(utc_now())
    if to_status in TERMINAL_RUN_STATUSES:
        assignments.append("finished_at = ?")
        values.append(utc_now())
    values.append(run_id)
    conn.execute(f"UPDATE warming_runs SET {', '.join(assignments)} WHERE id = ?", values)


def start_run(path: Path, run_id: str) -> None:
    with connect(path) as conn:
        _advance_run(conn, run_id, "running")


def finish_run(
    path: Path,
    run_id: str,
    *,
    status: str,
    error: str | None = None,
    actions_done: int = 0,
    actions_failed: int = 0,
    proxy_used: str | None = None,
) -> None:
    fields: dict[str, Any] = {
        "error": error,
        "actions_done": actions_done,
        "actions_failed": actions_failed,
    }
    if proxy_used is not None:
        fields["proxy_used"] = proxy_used
    with connect(path) as conn:
        _advance_run(conn, run_id, status, **fields)


def skip_run(path: Path, run_id: str, reason: str) -> None:
    with connect(path) as conn:
        _advance_run(conn, run_id, "skipped", skip_reason=reason)


def record_action(
    path: Path,
    *,
    run_id: str,
    seq: int,
    kind: str,
    params: dict[str, Any] | None = None,
    outcome: str,
    duration_ms: int = 0,
    detail: str = "",
) -> None:
    if outcome not in ("done", "failed", "skipped"):
        raise ValueError(f"unknown action outcome {outcome!r}")
    with connect(path) as conn:
        conn.execute(
            """
            INSERT INTO warming_actions
                (run_id, seq, kind, params_json, outcome, duration_ms, detail, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                seq,
                kind,
                json.dumps(params or {}, ensure_ascii=False, sort_keys=True),
                outcome,
                max(0, int(duration_ms)),
                detail,
                utc_now(),
            ),
        )


# -- scheduler facts -------------------------------------------------------
def runs_finished_since(path: Path, account_id: str, since: datetime) -> int:
    with connect(path) as conn:
        row = conn.execute(
            """
            SELECT COUNT(*) AS n FROM warming_runs
            WHERE account_id = ? AND finished_at IS NOT NULL AND finished_at >= ?
              AND status IN ('succeeded', 'failed', 'needs_login')
            """,
            (account_id, since.astimezone(timezone.utc).isoformat(timespec="seconds")),
        ).fetchone()
    return int(row["n"]) if row else 0


def last_finished_at(path: Path, account_id: str) -> datetime | None:
    with connect(path) as conn:
        row = conn.execute(
            """
            SELECT MAX(finished_at) AS ts FROM warming_runs
            WHERE account_id = ? AND finished_at IS NOT NULL
            """,
            (account_id,),
        ).fetchone()
    return _parse_ts(row["ts"]) if row else None


def has_unfinished_run(path: Path, account_id: str) -> bool:
    with connect(path) as conn:
        row = conn.execute(
            "SELECT 1 FROM warming_runs WHERE account_id = ? AND status IN ('queued', 'running') LIMIT 1",
            (account_id,),
        ).fetchone()
    return row is not None


def stale_unfinished_runs(path: Path, older_than: datetime) -> Iterable[dict[str, Any]]:
    with connect(path) as conn:
        rows = conn.execute(
            """
            SELECT * FROM warming_runs
            WHERE status IN ('queued', 'running') AND scheduled_at < ?
            """,
            (older_than.astimezone(timezone.utc).isoformat(timespec="seconds"),),
        ).fetchall()
    return [dict(row) for row in rows]
