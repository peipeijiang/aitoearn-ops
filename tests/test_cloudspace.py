"""Tests for cloud workspaces: store, cron subset, execution loop, HTTP surface.

No real browser: the execution test injects a fake surface, and the API test
replaces the task spawner so a queued execution stays queued until driven.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import cloudspace, cloudspace_api


@pytest.fixture()
def db(tmp_path):
    path = tmp_path / "ops.sqlite3"
    cloudspace.init_cloud_schema(path)
    return {"db": path, "dir": tmp_path}


# --------------------------------------------------------------------------
# cron
# --------------------------------------------------------------------------
def test_cron_quarter_hour():
    start = datetime(2026, 1, 1, 10, 1, tzinfo=timezone.utc)
    assert cloudspace.next_cron_run("*/15 * * * *", start) == datetime(2026, 1, 1, 10, 15, tzinfo=timezone.utc)


def test_cron_daily_at_nine():
    start = datetime(2026, 1, 1, 10, 30, tzinfo=timezone.utc)
    assert cloudspace.next_cron_run("0 9 * * *", start) == datetime(2026, 1, 2, 9, 0, tzinfo=timezone.utc)


@pytest.mark.parametrize("expr", ["* * * *", "61 * * * *", "0 0 0 * *", "*/0 * * * *", "a * * * *"])
def test_cron_rejects_bad_expressions(expr):
    with pytest.raises(ValueError):
        cloudspace.next_cron_run(expr)


# --------------------------------------------------------------------------
# store
# --------------------------------------------------------------------------
def test_space_lifecycle_sets_started_at_once(db):
    space = cloudspace.create_space(db["db"], name="dd")
    assert space["status"] == "stopped" and space["id"].startswith("ws_")
    assert space["viewport"] == {"width": 1920, "height": 1080}

    cloudspace.set_space_status(db["db"], space["id"], "running")
    first = cloudspace.get_space(db["db"], space["id"])["started_at"]
    cloudspace.set_space_status(db["db"], space["id"], "stopped")
    cloudspace.set_space_status(db["db"], space["id"], "running")
    assert cloudspace.get_space(db["db"], space["id"])["started_at"] == first


def test_space_status_rejects_unknown_state(db):
    space = cloudspace.create_space(db["db"], name="dd")
    with pytest.raises(ValueError):
        cloudspace.set_space_status(db["db"], space["id"], "paused")


def test_executions_are_listed_per_space_and_block_concurrency(db):
    space = cloudspace.create_space(db["db"], name="dd")
    execution = cloudspace.create_execution(db["db"], space_id=space["id"], script_id="tiktok-web-warmup", params={})
    assert execution["status"] == "queued"
    assert cloudspace.has_live_execution(db["db"], space["id"]) is True

    listed = cloudspace.list_executions(db["db"], space_id=space["id"])
    assert listed["total"] == 1 and listed["items"][0]["id"] == execution["id"]


# --------------------------------------------------------------------------
# schedules
# --------------------------------------------------------------------------
def test_one_time_schedule_fires_once_and_disables(db):
    space = cloudspace.create_space(db["db"], name="dd")
    at = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    schedule = cloudspace.create_schedule(
        db["db"], space_id=space["id"], script_id="tiktok-web-warmup", params={}, kind="one_time", at=at
    )
    assert schedule["next_run_at"] != ""

    created = asyncio.run(cloudspace.tick(db["db"], db["dir"]))
    assert len(created) == 1
    assert cloudspace.get_schedule(db["db"], schedule["id"])["enabled"] == 0
    assert cloudspace.get_execution(db["db"], created[0])["trigger"] == "schedule"


def test_cron_schedule_advances_instead_of_disabling(db):
    space = cloudspace.create_space(db["db"], name="dd")
    schedule = cloudspace.create_schedule(
        db["db"], space_id=space["id"], script_id="tiktok-web-warmup", params={}, kind="cron", cron="*/15 * * * *"
    )
    now = datetime.fromisoformat(schedule["next_run_at"]) + timedelta(seconds=1)
    cloudspace.advance_schedule(db["db"], schedule, now)
    row = cloudspace.get_schedule(db["db"], schedule["id"])
    assert row["enabled"] == 1
    assert datetime.fromisoformat(row["next_run_at"]) > now


def test_due_schedule_is_skipped_while_an_execution_is_in_flight(db):
    space = cloudspace.create_space(db["db"], name="dd")
    cloudspace.create_execution(db["db"], space_id=space["id"], script_id="tiktok-web-warmup", params={})
    at = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    cloudspace.create_schedule(db["db"], space_id=space["id"], script_id="tiktok-web-warmup", params={}, kind="one_time", at=at)
    assert asyncio.run(cloudspace.tick(db["db"], db["dir"])) == []


# --------------------------------------------------------------------------
# execution loop
# --------------------------------------------------------------------------
class FakeSurface:
    def __init__(self):
        self.kinds: list[tuple[str, dict]] = []
        self.closed = False

    async def open_session(self) -> None:
        return None

    async def perform(self, kind: str, params: dict) -> str:
        self.kinds.append((kind, params))
        return "done"

    async def close(self) -> None:
        self.closed = True


def test_execution_uses_non_target_like_rate_and_stops_at_max_items(db, monkeypatch):
    surface = FakeSurface()
    monkeypatch.setattr(cloudspace, "SURFACE_FACTORY", lambda **_: surface)
    space = cloudspace.create_space(db["db"], name="dd")
    execution = cloudspace.create_execution(
        db["db"], space_id=space["id"], script_id="tiktok-web-warmup",
        params={"maxVideos": 2, "maxDurationSeconds": 30, "nonTargetLikeProbabilityPercent": 0},
    )
    status = asyncio.run(cloudspace.run_execution(db["db"], execution["id"], data_dir=db["dir"]))
    row = cloudspace.get_execution(db["db"], execution["id"])

    assert status == "succeeded" and row["status"] == "succeeded"
    assert row["items_done"] == 2
    assert row["likes_done"] == 0
    assert surface.closed is True
    likes = [params for kind, params in surface.kinds if kind == "like"]
    assert all(params["chance"] == 0 for params in likes)


def test_execution_fails_after_three_consecutive_failures(db, monkeypatch):
    class Broken(FakeSurface):
        async def perform(self, kind: str, params: dict) -> str:
            self.kinds.append((kind, params))
            return "failed"

    surface = Broken()
    monkeypatch.setattr(cloudspace, "SURFACE_FACTORY", lambda **_: surface)
    space = cloudspace.create_space(db["db"], name="dd")
    execution = cloudspace.create_execution(
        db["db"], space_id=space["id"], script_id="tiktok-web-warmup", params={"maxDurationSeconds": 30, "maxVideos": 50}
    )
    asyncio.run(cloudspace.run_execution(db["db"], execution["id"], data_dir=db["dir"]))
    row = cloudspace.get_execution(db["db"], execution["id"])
    assert row["status"] == "failed" and len(surface.kinds) == 3


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------
@pytest.fixture()
def api(db, monkeypatch):
    monkeypatch.setattr(cloudspace_api, "_paths", lambda: (db["db"], db["dir"]))
    app = FastAPI()
    app.include_router(cloudspace_api.router)
    return {"client": TestClient(app), "db": db}


def test_api_creates_and_lists_workspaces(api):
    created = api["client"].post("/api/cloud-spaces", json={"name": "dd"}).json()
    assert created["id"].startswith("ws_")
    listed = api["client"].get("/api/cloud-spaces").json()["spaces"]
    assert [space["id"] for space in listed] == [created["id"]]


def test_api_scripts_mirror_the_vendor_contract(api):
    scripts = api["client"].get("/api/cloud-spaces/rpa/scripts").json()["scripts"]
    ids = [script["script_id"] for script in scripts]
    assert ids == ["tiktok-web-warmup", "facebook-web-home-warmup", "facebook-web-reels-warmup"]
    tiktok = scripts[0]
    assert tiktok["runnable"] is True
    assert tiktok["defaults"]["maxDurationSeconds"] == 180
    assert "maxVideos" in tiktok["input_schema"]["properties"]


def test_api_screenshot_requires_a_running_workspace(api):
    space = api["client"].post("/api/cloud-spaces", json={"name": "dd"}).json()
    response = api["client"].get(f"/api/cloud-spaces/{space['id']}/screenshot")
    assert response.status_code == 409
    assert "not running" in response.json()["detail"]


def test_api_rejects_unknown_script_and_bad_cron(api):
    space = api["client"].post("/api/cloud-spaces", json={"name": "dd"}).json()
    bad_script = api["client"].post(
        f"/api/cloud-spaces/{space['id']}/rpa/executions", json={"script_id": "nope"}
    )
    assert bad_script.status_code == 400
    bad_cron = api["client"].post(
        f"/api/cloud-spaces/{space['id']}/rpa/schedules",
        json={"script_id": "tiktok-web-warmup", "kind": "cron", "cron": "not a cron"},
    )
    assert bad_cron.status_code == 400


def test_prose_outcomes_are_classified_not_counted_as_failures(db, monkeypatch):
    """The browser surface answers in prose; only real failures raise the counter."""
    class Prose(FakeSurface):
        async def perform(self, kind: str, params: dict) -> str:
            self.kinds.append((kind, params))
            return "scrolled 3x" if kind == "browse_feed" else "no like control on page"

    surface = Prose()
    monkeypatch.setattr(cloudspace, "SURFACE_FACTORY", lambda **_: surface)
    space = cloudspace.create_space(db["db"], name="dd")
    execution = cloudspace.create_execution(
        db["db"], space_id=space["id"], script_id="tiktok-web-warmup",
        params={"maxVideos": 4, "maxDurationSeconds": 30},
    )
    status = asyncio.run(cloudspace.run_execution(db["db"], execution["id"], data_dir=db["dir"]))
    assert status == "succeeded"
    assert cloudspace.get_execution(db["db"], execution["id"])["items_done"] == 4
