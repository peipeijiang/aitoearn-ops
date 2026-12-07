"""Tests for cloud workspaces: store, cron subset, execution loop, HTTP surface.

Feed behavior and browser sessions are covered by the separate Chromium suites.
"""
from __future__ import annotations

import asyncio
from base64 import b64encode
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
def test_one_time_schedule_fires_once_and_disables(db, monkeypatch):
    monkeypatch.setattr(cloudspace, "launch_execution", lambda *_args, **_kwargs: None)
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
    assert asyncio.run(cloudspace.tick(db["db"], db["dir"])) == []


def test_cron_schedule_advances_instead_of_disabling(db):
    space = cloudspace.create_space(db["db"], name="dd")
    schedule = cloudspace.create_schedule(
        db["db"], space_id=space["id"], script_id="tiktok-web-warmup", params={}, kind="cron", cron="*/15 * * * *"
    )
    now = datetime.fromisoformat(schedule["next_run_at"]) + timedelta(seconds=1)
    assert cloudspace.fire_schedule(db["db"], schedule["id"], due_at=now)
    assert cloudspace.fire_schedule(db["db"], schedule["id"], due_at=now) is None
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
# HTTP
# --------------------------------------------------------------------------
@pytest.fixture()
def api(db, monkeypatch):
    monkeypatch.setattr(cloudspace_api, "_paths", lambda: (db["db"], db["dir"]))
    app = FastAPI()
    app.include_router(cloudspace_api.router)
    monkeypatch.setenv("OPS_CLOUD_USERNAME", "operator")
    monkeypatch.setenv("OPS_CLOUD_PASSWORD", "test-password")
    client = TestClient(app, base_url="https://testserver")
    token = b64encode(b"operator:test-password").decode()
    client.headers["Authorization"] = f"Basic {token}"
    return {"client": client, "db": db}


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


# content targeting
# --------------------------------------------------------------------------
def test_rule_match_any_and_all():
    from app.targeting import ItemSignals, Targeter

    config = {
        "targetRules": [
            {"name": "咖啡 any", "matchMode": "any", "keywords": ["咖啡"], "hashtags": ["coffee"]},
            {"name": "双条件", "matchMode": "all", "keywords": ["猫"], "authorHandles": ["catlover"]},
        ]
    }
    targeter = Targeter.from_config(config)
    assert targeter.judge(ItemSignals(text="一杯咖啡")).rule == "咖啡 any"
    assert targeter.judge(ItemSignals(hashtags=("coffee",))).targeted is True
    assert targeter.judge(ItemSignals(text="猫咪", author_handle="catlover")).rule == "双条件"
    assert targeter.judge(ItemSignals(text="猫咪", author_handle="someone")).targeted is False


def test_excluded_keywords_veto_and_empty_rule_never_matches():
    from app.targeting import ItemSignals, Targeter

    targeter = Targeter.from_config(
        {"targetRules": [{"name": "空规则"}], "excludedKeywords": ["赌博", "casino"]}
    )
    assert targeter.judge(ItemSignals(text="这是一条赌博广告")).excluded is True
    assert targeter.judge(ItemSignals(hashtags=("Casino",))).excluded is True
    assert targeter.judge(ItemSignals(text="任何内容")).targeted is False


def test_api_stream_requires_a_running_workspace(api):
    space = api["client"].post("/api/cloud-spaces", json={"name": "dd"}).json()
    response = api["client"].get(f"/api/cloud-spaces/{space['id']}/stream")
    assert response.status_code == 409


def test_facebook_scripts_are_runnable_now(api):
    scripts = api["client"].get("/api/cloud-spaces/rpa/scripts").json()["scripts"]
    assert all(script["runnable"] for script in scripts)
