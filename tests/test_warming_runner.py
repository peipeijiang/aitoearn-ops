"""Tests for the warming session loop.

The loop is exercised with a fake surface: no browser, no network.  What is
asserted is the contract a real surface must honour — actions recorded, budget
respected, login wall surfaced, repeated failure stops the session.
"""
from __future__ import annotations

import asyncio
import random

import pytest

from app.warming import WarmingPlan
from app.warming_runner import LoginRequired, is_login_path, run_session
from app.warming_store import (
    create_account,
    create_run,
    finish_run,
    get_run,
    init_warming_schema,
    start_run,
)


class FakeClock:
    def __init__(self) -> None:
        self.value = 0.0

    def __call__(self) -> float:
        return self.value

    def advance(self, seconds: float) -> None:
        self.value += seconds


class FakeSurface:
    """Records what it was asked to do; advances the clock per action."""

    def __init__(self, clock: FakeClock, *, login_on_open=False, login_at=None, fail=False, step=5.0):
        self.clock = clock
        self.login_on_open = login_on_open
        self.login_at = login_at
        self.fail = fail
        self.step = step
        self.calls: list[tuple[str, dict]] = []
        self.opened = False
        self.closed = False

    async def open_session(self) -> None:
        if self.login_on_open:
            raise LoginRequired("login button on load")
        self.opened = True

    async def perform(self, kind: str, params: dict) -> str:
        self.calls.append((kind, dict(params)))
        self.clock.advance(self.step)
        if self.login_at is not None and len(self.calls) >= self.login_at:
            raise LoginRequired("login modal appeared")
        if self.fail:
            raise RuntimeError("selector missing")
        return f"did {kind}"

    async def close(self) -> None:
        self.closed = True


async def _no_sleep(_seconds: float) -> None:
    return None


@pytest.fixture()
def db(tmp_path):
    path = tmp_path / "ops.sqlite3"
    init_warming_schema(path)
    account = create_account(path, handle="@a")
    return {"path": path, "account_id": account["id"]}


def plan(min_seconds=30, max_seconds=30) -> WarmingPlan:
    return WarmingPlan(
        account_id="warm-1",
        session_min_seconds=min_seconds,
        session_max_seconds=max_seconds,
        cooldown_minutes=10,
    )


def run(db, plan_obj, surface, clock):
    """Open a run, drive one session, and close it like the scheduler would."""
    store_path, account_id = db["path"], db["account_id"]
    run_row = create_run(store_path, account_id=account_id, trigger="manual")
    start_run(store_path, run_row["id"])
    outcome = asyncio.run(
        run_session(
            store_path=store_path,
            run_id=run_row["id"],
            plan=plan_obj,
            surface=surface,
            rng=random.Random(3),
            params_by_kind={"watch": {"seconds": 5}},
            sleep=_no_sleep,
            clock=clock,
        )
    )
    finish_run(
        store_path,
        run_row["id"],
        status=outcome.status,
        error=outcome.error,
        actions_done=outcome.actions_done,
        actions_failed=outcome.actions_failed,
    )
    return outcome, get_run(store_path, run_row["id"])


def test_session_fills_its_time_budget_and_records_every_action(db):
    clock = FakeClock()
    surface = FakeSurface(clock)
    outcome, stored = run(db, plan(min_seconds=30, max_seconds=30), surface, clock)

    assert outcome.status == "succeeded"
    assert outcome.actions_done >= 5
    assert surface.opened and surface.closed
    assert clock.value >= 30
    assert stored["status"] == "succeeded"
    assert len(stored["actions"]) == outcome.actions_done
    assert {action["kind"] for action in stored["actions"]} <= {
        "browse_feed", "watch", "like", "pause", "search",
    }
    assert all(action["outcome"] == "done" for action in stored["actions"])


def test_login_wall_at_open_needs_login_and_runs_no_action(db):
    clock = FakeClock()
    surface = FakeSurface(clock, login_on_open=True)
    outcome, stored = run(db, plan(), surface, clock)

    assert outcome.status == "needs_login"
    assert outcome.actions_done == 0
    assert surface.calls == []
    assert stored["status"] == "needs_login"
    assert stored["actions"] == []


def test_login_wall_mid_session_stops_immediately(db):
    clock = FakeClock()
    surface = FakeSurface(clock, login_at=2, step=2.0)
    outcome, stored = run(db, plan(min_seconds=60, max_seconds=60), surface, clock)

    assert outcome.status == "needs_login"
    assert len(surface.calls) == 2
    assert stored["status"] == "needs_login"
    assert [action["outcome"] for action in stored["actions"]] == ["done", "failed"]


def test_three_consecutive_failures_end_the_session(db):
    clock = FakeClock()
    surface = FakeSurface(clock, fail=True)
    outcome, stored = run(db, plan(min_seconds=600, max_seconds=600), surface, clock)

    assert outcome.status == "failed"
    assert outcome.actions_failed == 3
    assert "consecutive action failures" in (outcome.error or "")
    assert stored["status"] == "failed"
    assert len(stored["actions"]) == 3


def test_unusable_weights_fail_before_touching_the_surface(db):
    clock = FakeClock()
    surface = FakeSurface(clock)
    from app.warming import WarmingPlan as Plan

    broken = Plan(account_id="warm-1", session_min_seconds=30, session_max_seconds=30,
                  cooldown_minutes=10, weights={"search": 1.0})
    outcome, stored = run(db, broken, surface, clock)

    assert outcome.status == "failed"
    assert "satisfiable" in (outcome.error or "")
    assert surface.calls == []
    assert stored["status"] == "failed"


def test_login_path_is_matched_by_segment_not_substring():
    assert is_login_path("https://www.tiktok.com/login") is True
    assert is_login_path("https://www.tiktok.com/login/") is True
    assert is_login_path("https://www.tiktok.com/foryou") is False
    # A fixture called login.html is not a login route; a substring match would
    # end every session on such a page.
    assert is_login_path("file:///tmp/fixtures/login.html") is False
    assert is_login_path("https://example.com/logged-in") is False
