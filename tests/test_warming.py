"""Tests for the warming domain and its store.

The domain half needs no database: cadence and action rules are pure functions.
The store half runs against a throwaway SQLite file and asserts the run state
machine actually refuses illegal moves instead of trusting callers.
"""
from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone

import pytest

from app.db import utc_now
from app.warming import (
    ACTION_SPECS,
    MAX_ACCOUNTS_PER_PROXY,
    DueDecision,
    WarmingPlan,
    choose_action,
    decide_due,
    normalize_weights,
    validate_action,
)
from app.warming_store import (
    accounts_on_proxy,
    create_account,
    create_run,
    finish_run,
    get_account,
    get_run,
    has_unfinished_run,
    init_warming_schema,
    last_finished_at,
    list_accounts,
    list_runs,
    record_action,
    runs_finished_since,
    set_account_state,
    skip_run,
    start_run,
    update_plan,
)

# 12:00 in Mexico City is 18:00 UTC (CST, no DST at this date).
NOON_MX = datetime(2026, 3, 10, 18, 0, tzinfo=timezone.utc)


def plan(**changes) -> WarmingPlan:
    base = {"account_id": "warm-1"}
    base.update(changes)
    return WarmingPlan(**base)


# -- domain ---------------------------------------------------------------
def test_plan_rejects_impossible_cadence():
    with pytest.raises(ValueError):
        plan(sessions_per_day=0)
    with pytest.raises(ValueError):
        plan(session_min_seconds=900, session_max_seconds=300)
    with pytest.raises(ValueError):
        plan(cooldown_minutes=1)
    with pytest.raises(ValueError):
        plan(window_start="23:00", window_end="08:00")
    with pytest.raises(ValueError):
        plan(timezone="Mars/Olympus")


def test_plan_normalizes_weights_to_one():
    weights = normalize_weights({"watch": 3, "like": 1})
    assert weights == {"watch": 0.75, "like": 0.25}
    with pytest.raises(ValueError):
        normalize_weights({"not_an_action": 1})
    with pytest.raises(ValueError):
        normalize_weights({"watch": -1})


def test_plan_window_uses_account_timezone():
    warming = plan()  # Mexico City is UTC-6 all year, no DST since 2022
    assert warming.inside_window(NOON_MX) is True  # 12:00 local
    assert warming.inside_window(datetime(2026, 3, 10, 12, 0, tzinfo=timezone.utc)) is False  # 06:00 local
    assert warming.inside_window(datetime(2026, 3, 10, 19, 0, tzinfo=timezone.utc)) is True  # 13:00 local
    assert warming.inside_window(datetime(2026, 3, 11, 5, 30, tzinfo=timezone.utc)) is False  # 23:30 local


def test_actions_validate_bounds_and_unknown_parameters():
    assert validate_action("watch", {"seconds": 30}) == {"seconds": 30}
    # Args fill in documented defaults, so a kind is runnable without parameters.
    assert validate_action("browse_feed", {"scrolls": 3}) == {
        "scrolls": 3, "dwell_min_ms": 1200, "dwell_max_ms": 6000,
    }
    assert validate_action("like", {}) == {"chance": 0.15}
    assert validate_action("watch", {}) == {"seconds": 15}
    with pytest.raises(ValueError):
        validate_action("watch", {"seconds": 1000})  # out of range
    with pytest.raises(ValueError):
        validate_action("watch", {"seconds": 30, "speed": 3})  # unknown parameter
    with pytest.raises(ValueError):
        validate_action("search", {"query": "   "})
    with pytest.raises(ValueError):
        validate_action("search", {})  # a query has no safe default
    with pytest.raises(ValueError):
        validate_action("teleport", {})


def test_choose_action_only_returns_known_kinds_with_valid_params():
    rng = random.Random(7)
    weights = plan().weights
    seen = set()
    # `search` needs a query, so without one it must never be chosen.
    for _ in range(200):
        kind, params = choose_action(weights, rng, {"watch": {"seconds": 12}})
        assert kind in ACTION_SPECS
        assert kind != "search"
        assert isinstance(params, dict)
        seen.add(kind)
    assert {"watch", "browse_feed"} <= seen

    # With a query supplied, search becomes a candidate again.
    supplied = {"search": {"query": "comida mexicana"}, "watch": {"seconds": 12}}
    kinds = {choose_action({"search": 1.0, "watch": 0.0}, rng, supplied)[0] for _ in range(20)}
    assert kinds == {"search"}


def test_decide_due_states():
    warming = plan()
    facts = dict(account_state="active", plan=warming, now=NOON_MX,
                 runs_finished_today=0, last_finished_at=None, in_flight=False)
    assert decide_due(**facts) == DueDecision(True, "due")

    assert decide_due(**{**facts, "account_state": "paused"}).reason == "paused"
    assert decide_due(**{**facts, "account_state": "retired"}).reason == "retired"
    assert decide_due(**{**facts, "in_flight": True}).reason == "in_flight"
    assert decide_due(**{**facts, "runs_finished_today": warming.sessions_per_day}).reason == "daily_cap"
    assert decide_due(**{**facts, "now": datetime(2026, 3, 10, 12, 0, tzinfo=timezone.utc)}).reason == "outside_window"
    recent = NOON_MX - timedelta(minutes=30)
    assert decide_due(**{**facts, "last_finished_at": recent}).reason == "cooldown"
    old = NOON_MX - timedelta(minutes=warming.cooldown_minutes + 1)
    assert decide_due(**{**facts, "last_finished_at": old}).due is True


# -- store ----------------------------------------------------------------
@pytest.fixture()
def db(tmp_path):
    path = tmp_path / "ops.sqlite3"
    init_warming_schema(path)
    return path


def test_account_round_trip_with_default_plan(db):
    account = create_account(db, handle="@cuenta", display_name="Cuenta", profile_seed=42)
    assert account["id"].startswith("warm-")
    assert account["state"] == "active"
    assert account["plan"].sessions_per_day == 2
    assert [row["handle"] for row in list_accounts(db)] == ["@cuenta"]
    assert set_account_state(db, account["id"], "paused")["state"] == "paused"
    with pytest.raises(ValueError):
        set_account_state(db, account["id"], "on_fire")


def test_proxy_capacity_is_capped(db):
    for index in range(MAX_ACCOUNTS_PER_PROXY):
        create_account(db, handle=f"@p{index}", proxy_label="mx-resi-1")
    with pytest.raises(ValueError):
        create_account(db, handle="@p4", proxy_label="mx-resi-1")
    # A different address, or no proxy at all, is unaffected.
    create_account(db, handle="@p5", proxy_label="mx-resi-2")
    create_account(db, handle="@p6")
    assert accounts_on_proxy(db, "mx-resi-1") == MAX_ACCOUNTS_PER_PROXY


def test_duplicate_handle_is_rejected(db):
    create_account(db, handle="@same")
    with pytest.raises(Exception):
        create_account(db, handle="@same")


def test_plan_update_validates_and_persists(db):
    account = create_account(db, handle="@a")
    updated = update_plan(db, account["id"], sessions_per_day=3, window_start="08:30")
    assert updated.sessions_per_day == 3
    assert get_account(db, account["id"])["plan"].window_start == "08:30"
    with pytest.raises(ValueError):
        update_plan(db, account["id"], session_max_seconds=5)


def test_run_moves_through_the_state_machine(db):
    account = create_account(db, handle="@a")
    run = create_run(db, account_id=account["id"], trigger="manual")
    assert run["status"] == "queued"
    assert has_unfinished_run(db, account["id"]) is True

    start_run(db, run["id"])
    record_action(db, run_id=run["id"], seq=1, kind="watch", params={"seconds": 10},
                  outcome="done", duration_ms=10_000, detail="watched")
    finish_run(db, run["id"], status="succeeded", actions_done=1)

    stored = get_run(db, run["id"])
    assert stored["status"] == "succeeded"
    assert stored["started_at"] and stored["finished_at"]
    assert stored["actions"][0]["kind"] == "watch"
    assert has_unfinished_run(db, account["id"]) is False

    # A finished run cannot be restarted or re-finished.
    with pytest.raises(ValueError):
        start_run(db, run["id"])
    with pytest.raises(ValueError):
        finish_run(db, run["id"], status="failed")


def test_skip_is_terminal_and_records_reason(db):
    account = create_account(db, handle="@a")
    run = create_run(db, account_id=account["id"], trigger="scheduler")
    skip_run(db, run["id"], "outside_window")
    stored = get_run(db, run["id"])
    assert stored["status"] == "skipped"
    assert stored["skip_reason"] == "outside_window"
    assert stored["finished_at"] is not None


def test_scheduler_facts_count_only_finished_runs(db):
    account = create_account(db, handle="@a")
    since = datetime.now(timezone.utc) - timedelta(hours=1)
    assert runs_finished_since(db, account["id"], since) == 0

    ok = create_run(db, account_id=account["id"], trigger="scheduler")
    start_run(db, ok["id"])
    finish_run(db, ok["id"], status="succeeded")

    skipped = create_run(db, account_id=account["id"], trigger="scheduler")
    skip_run(db, skipped["id"], "cooldown")  # a skip does not count as a session

    running = create_run(db, account_id=account["id"], trigger="scheduler")
    start_run(db, running["id"])

    assert runs_finished_since(db, account["id"], since) == 1
    assert last_finished_at(db, account["id"]) is not None
    assert has_unfinished_run(db, account["id"]) is True
    assert [row["status"] for row in list_runs(db, account_id=account["id"])][0] == "running"
