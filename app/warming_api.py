"""HTTP surface for account warming.

Mounted by :mod:`app.main`.  Every handler is thin: validate, call the store or
the scheduler, and translate ``ValueError`` into a 400 so a bad cadence never
becomes a 500.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, BackgroundTasks, HTTPException
from pydantic import BaseModel, Field

from app import automations, rpa_schema
from app.config import settings
from app.warming import WarmingPlan, decide_due
from app.warming_env import effective_plan, observed_mismatch
from app.warming_scheduler import local_day_start, run_once
from app.warming_store import (
    create_account,
    create_run,
    finish_run,
    get_account,
    get_run,
    has_unfinished_run,
    last_finished_at,
    list_accounts,
    list_runs,
    runs_finished_since,
    set_account_proxy,
    set_account_state,
    start_run,
    update_plan,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/warming", tags=["warming"])

_background: set[asyncio.Task] = set()


def _spawn(coro) -> None:
    """Start a session outside the request; tests replace this."""
    task = asyncio.create_task(coro)
    _background.add(task)
    task.add_done_callback(_background.discard)


def _paths() -> tuple[Path, Path]:
    """Where the store and browser profiles live; monkeypatched in tests."""
    return settings.db_path, settings.data_dir


class AccountInput(BaseModel):
    handle: str = Field(min_length=1, max_length=120)
    display_name: str = ""
    proxy_label: str = ""
    credential_ref: str = ""
    proxy: dict[str, str] | None = None
    search_terms: list[str] = Field(default_factory=list)
    sessions_per_day: int | None = None
    session_min_seconds: int | None = None
    session_max_seconds: int | None = None
    window_start: str | None = None
    window_end: str | None = None
    cooldown_minutes: int | None = None
    timezone: str | None = None


class PlanInput(BaseModel):
    sessions_per_day: int | None = None
    session_min_seconds: int | None = None
    session_max_seconds: int | None = None
    window_start: str | None = None
    window_end: str | None = None
    cooldown_minutes: int | None = None
    timezone: str | None = None
    weights: dict[str, float] | None = None


class StateInput(BaseModel):
    state: str


def _explain(account: dict[str, Any], now: datetime) -> dict[str, Any]:
    """Attach why the account would or would not start a session right now."""
    plan = effective_plan(account)
    decision = decide_due(
        account_state=account["state"],
        plan=plan,
        now=now,
        runs_finished_today=runs_finished_since(
            _paths()[0], account["id"], local_day_start(plan, now)
        ),
        last_finished_at=last_finished_at(_paths()[0], account["id"]),
        in_flight=has_unfinished_run(_paths()[0], account["id"]),
    )
    return {
        **account,
        "due": decision.due,
        "due_reason": decision.reason,
        "timezone_mismatch": observed_mismatch(account),
    }


@router.get("/presets")
async def list_script_presets() -> dict[str, Any]:
    """The vendor's three scripts, straight from its own schema payload.

    Each item carries the full ``inputSchema`` so the UI renders the same form
    the vendor renders, plus ``defaults`` already expanded and ``runnable`` so a
    card we cannot drive is disabled instead of failing on click.
    """
    return {
        "presets": [
            {
                "script_id": record["key"],
                "version": record.get("version"),
                "name": record["name"],
                "description": record["description"],
                "platform": automations.platform_of(record["key"]),
                "runnable": automations.runnable(record["key"]),
                "defaults": rpa_schema.defaults(record["key"]),
                "input_schema": record["inputSchema"],
            }
            for record in rpa_schema.scripts().values()
        ]
    }


@router.get("/accounts")
async def list_warming_accounts() -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    return {"accounts": [_explain(account, now) for account in list_accounts(_paths()[0])]}


@router.post("/accounts", status_code=201)
async def add_warming_account(payload: AccountInput) -> dict[str, Any]:
    db_path = _paths()[0]
    try:
        account = create_account(
            db_path,
            handle=payload.handle.strip(),
            display_name=payload.display_name.strip(),
            proxy_label=payload.proxy_label.strip(),
            credential_ref=payload.credential_ref.strip(),
            proxy=payload.proxy,
            search_terms=payload.search_terms,
            plan=WarmingPlan(
                account_id="pending",
                sessions_per_day=payload.sessions_per_day or 2,
                session_min_seconds=payload.session_min_seconds or 300,
                session_max_seconds=payload.session_max_seconds or 600,
                window_start=payload.window_start or "09:00",
                window_end=payload.window_end or "23:00",
                cooldown_minutes=payload.cooldown_minutes or 180,
                timezone=payload.timezone or "America/Mexico_City",
            ),
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _explain(account, datetime.now(timezone.utc))


@router.post("/accounts/{account_id}/proxy")
async def bind_warming_proxy(account_id: str, payload: "ProxyInput") -> dict[str, Any]:
    """Bind (or clear) the account's exit address; ≤3 accounts per address."""
    db_path = _paths()[0]
    if get_account(db_path, account_id) is None:
        raise HTTPException(status_code=404, detail="account not found")
    try:
        account = set_account_proxy(
            db_path, account_id, proxy_label=payload.label, proxy=payload.proxy
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _explain(account or {}, datetime.now(timezone.utc))


class ProxyInput(BaseModel):
    label: str = Field(default="", max_length=120)
    proxy: dict[str, str] | None = None


@router.patch("/accounts/{account_id}")
async def patch_warming_account(account_id: str, payload: PlanInput) -> dict[str, Any]:
    db_path = _paths()[0]
    if get_account(db_path, account_id) is None:
        raise HTTPException(status_code=404, detail="account not found")
    try:
        update_plan(db_path, account_id, **payload.model_dump(exclude_none=True))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _explain(get_account(db_path, account_id) or {}, datetime.now(timezone.utc))


@router.post("/accounts/{account_id}/state")
async def set_warming_state(account_id: str, payload: StateInput) -> dict[str, Any]:
    db_path = _paths()[0]
    try:
        account = set_account_state(db_path, account_id, payload.state)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if account is None:
        raise HTTPException(status_code=404, detail="account not found")
    return _explain(account, datetime.now(timezone.utc))


@router.post("/accounts/{account_id}/run", status_code=202)
async def run_warming_session(account_id: str, background: BackgroundTasks) -> dict[str, Any]:
    """Start one manual session; the run row is the handle to poll."""
    db_path, data_dir = _paths()
    account = get_account(db_path, account_id)
    if account is None:
        raise HTTPException(status_code=404, detail="account not found")
    if account["state"] == "retired":
        raise HTTPException(status_code=400, detail="account is retired")
    if has_unfinished_run(db_path, account_id):
        raise HTTPException(status_code=409, detail="a session is already in flight")
    run_row = create_run(
        db_path,
        account_id=account_id,
        trigger="manual",
        proxy_used=account.get("proxy_label") or "",
    )

    async def _drive() -> None:
        await run_once(db_path=db_path, data_dir=data_dir, account=account, run_id=run_row["id"])

    _spawn(_drive())
    return {"run_id": run_row["id"], "status": "queued"}


@router.get("/runs")
async def list_warming_runs(account_id: str | None = None, limit: int = 50) -> dict[str, Any]:
    return {"runs": list_runs(_paths()[0], account_id=account_id, limit=limit)}


@router.get("/runs/{run_id}")
async def read_warming_run(run_id: str) -> dict[str, Any]:
    run = get_run(_paths()[0], run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    return run
