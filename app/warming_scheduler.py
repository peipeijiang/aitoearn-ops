"""Turn cadence decisions into real warming sessions.

One pass per account: gather the facts the decision needs, ask
:func:`app.warming.decide_due`, and only then open a browser.  Decisions that
say no are returned with their reason instead of being written as rows, so the
ops view can explain "why is this account idle" without a skip-row for every
tick.
"""
from __future__ import annotations

import asyncio
import logging
import random
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

from app import warming_store
from app.warming import WarmingPlan, decide_due
from app.warming_env import build_environment, effective_plan
from app.warming_runner import PlaywrightWarmingSurface, run_session
from app.warming_store import (
    create_run,
    finish_run,
    has_unfinished_run,
    last_finished_at,
    list_accounts,
    runs_finished_since,
    set_session_state,
    start_run,
)

logger = logging.getLogger(__name__)

SURFACE_FACTORY = Callable[..., PlaywrightWarmingSurface]


def local_day_start(plan: WarmingPlan, now: datetime) -> datetime:
    """Midnight in the account's own timezone, as a UTC instant."""
    zone = ZoneInfo(plan.timezone)
    local = now.astimezone(zone)
    midnight = datetime.combine(local.date(), time(0, 0), tzinfo=zone)
    return midnight.astimezone(timezone.utc)


def detect_chromium_version() -> str:
    """Best-effort Chromium version for the fingerprint, e.g. ``124.0.6367.78``."""
    import subprocess

    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as playwright:
            executable = playwright.chromium.executable_path
        output = subprocess.run(
            [executable, "--version"], capture_output=True, text=True, timeout=10
        ).stdout
        for token in output.split():
            if token[:1].isdigit():
                return token.strip()
    except Exception:  # noqa: BLE001 - a missing version is not fatal
        logger.debug("chromium version detection failed", exc_info=True)
    return "124"


@dataclass(frozen=True)
class TickResult:
    account_id: str
    handle: str
    reason: str
    run_id: str | None = None
    status: str | None = None


async def run_once(
    *,
    db_path: Path,
    data_dir: Path,
    account: dict[str, Any],
    run_id: str,
    rng: random.Random | None = None,
    surface_factory: SURFACE_FACTORY | None = None,
    detect: Callable[..., Awaitable[Any]] | None = None,
    headless: bool = True,
    chromium_version: str | None = None,
) -> str:
    """Drive exactly one already-created run to a terminal state."""
    plan = effective_plan(account)
    rng = rng or random.Random()
    env_kwargs: dict[str, Any] = {
        "store_path": db_path,
        "account": account,
        "chromium_version": chromium_version or detect_chromium_version(),
    }
    if detect is not None:
        env_kwargs["detect"] = detect
    environment = await build_environment(**env_kwargs)
    if environment.mismatch:
        logger.warning("warming %s: %s", account["handle"], environment.mismatch)
    surface_kwargs: dict[str, Any] = {
        "profile_dir": data_dir / "warming_profiles" / account["id"],
        "context_options": environment.profile.context_options(),
        "launch_args": environment.profile.launch_args(),
        "init_script": environment.profile.init_script,
        "cdp_metadata": environment.profile.cdp_metadata(),
        "headless": headless,
        "rng": rng,
    }
    if environment.proxy:
        surface_kwargs["proxy"] = environment.proxy
    surface = (surface_factory or PlaywrightWarmingSurface)(**surface_kwargs)
    start_run(db_path, run_id)
    outcome = await run_session(
        store_path=db_path,
        run_id=run_id,
        plan=plan,
        surface=surface,
        rng=rng,
        params_by_kind=_params_for(account),
    )
    finish_run(
        db_path,
        run_id,
        status=outcome.status,
        error=outcome.error,
        actions_done=outcome.actions_done,
        actions_failed=outcome.actions_failed,
    )
    if outcome.status == "needs_login":
        set_session_state(db_path, account["id"], "logged_out", error=outcome.error)
    elif outcome.status == "succeeded":
        set_session_state(db_path, account["id"], "logged_in")
    logger.info(
        "warming %s run=%s status=%s done=%s failed=%s",
        account["handle"], run_id, outcome.status,
        outcome.actions_done, outcome.actions_failed,
    )
    return outcome.status


async def tick(
    *,
    db_path: Path,
    data_dir: Path,
    now: datetime | None = None,
    rng: random.Random | None = None,
    surface_factory: SURFACE_FACTORY | None = None,
    headless: bool = True,
    chromium_version: str | None = None,
    max_sessions: int = 3,
) -> list[TickResult]:
    """Run at most ``max_sessions`` due accounts, one session each."""
    moment = now or datetime.now(timezone.utc)
    rng = rng or random.Random()
    results: list[TickResult] = []
    started = 0

    for account in list_accounts(db_path):
        plan = effective_plan(account)
        decision = decide_due(
            account_state=account["state"],
            plan=plan,
            now=moment,
            runs_finished_today=runs_finished_since(
                db_path, account["id"], local_day_start(plan, moment)
            ),
            last_finished_at=last_finished_at(db_path, account["id"]),
            in_flight=has_unfinished_run(db_path, account["id"]),
        )
        if not decision.due or started >= max_sessions:
            results.append(
                TickResult(account["id"], account["handle"], decision.reason)
            )
            continue

        started += 1
        run_row = create_run(
            db_path,
            account_id=account["id"],
            trigger="scheduler",
            proxy_used=account.get("proxy_label") or "",
        )
        status = await run_once(
            db_path=db_path,
            data_dir=data_dir,
            account=account,
            run_id=run_row["id"],
            rng=rng,
            surface_factory=surface_factory,
            headless=headless,
            chromium_version=chromium_version,
        )
        results.append(
            TickResult(account["id"], account["handle"], "due", run_row["id"], status)
        )

    return results


def _params_for(account: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Per-account action parameters.  Search needs a query, so it is opt-in."""
    search_terms = account.get("search_terms") or []
    params: dict[str, dict[str, Any]] = {}
    if search_terms:
        params["search"] = {"query": str(search_terms[0])}
    return params


async def scheduler_loop(
    *,
    db_path: Path,
    data_dir: Path,
    interval_seconds: int = 900,
    stop: asyncio.Event | None = None,
    **tick_kwargs: Any,
) -> None:
    """Background loop for the app lifespan: one tick per interval."""
    while stop is None or not stop.is_set():
        try:
            await tick(db_path=db_path, data_dir=data_dir, **tick_kwargs)
        except Exception:  # noqa: BLE001 - a bad tick must not kill the loop
            logger.exception("warming tick failed")
        delay = max(30, interval_seconds)
        try:
            if stop is None:
                await asyncio.sleep(delay)
            else:
                await asyncio.wait_for(stop.wait(), timeout=delay)
        except asyncio.TimeoutError:
            continue
