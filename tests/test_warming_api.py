"""Tests for the warming HTTP surface and the scheduler pass.

No browser: the scheduler test injects a fake surface, and the API test replaces
the task spawner so a queued run stays queued until the test drives it.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import warming_api
from app.warming import WarmingPlan
from app.warming_scheduler import detect_chromium_version, tick
from app.warming_store import (
    create_account,
    get_run,
    init_warming_schema,
    list_runs,
    update_plan,
)


@pytest.fixture()
def api(tmp_path, monkeypatch):
    db = tmp_path / "ops.sqlite3"
    init_warming_schema(db)
    monkeypatch.setattr(warming_api, "_paths", lambda: (db, tmp_path))
    app = FastAPI()
    app.include_router(warming_api.router)
    return {"client": TestClient(app), "db": db, "dir": tmp_path}


def test_create_account_returns_plan_and_due_reason(api):
    response = api["client"].post(
        "/api/warming/accounts",
        json={"handle": "@nueva", "display_name": "Nueva", "sessions_per_day": 3},
    )
    assert response.status_code == 201
    body = response.json()
    assert body["handle"] == "@nueva"
    assert body["plan"]["sessions_per_day"] == 3
    assert body["due_reason"] in {
        "due", "outside_window", "daily_cap", "cooldown", "in_flight",
    }
    assert api["client"].get("/api/warming/accounts").json()["accounts"][0]["id"] == body["id"]


def test_bad_cadence_is_a_400_naming_the_field(api):
    response = api["client"].post(
        "/api/warming/accounts",
        json={"handle": "@mala", "session_min_seconds": 900, "session_max_seconds": 300},
    )
    assert response.status_code == 400
    assert "session seconds" in response.json()["detail"]


def test_proxy_cap_is_enforced_over_http(api):
    for index in range(3):
        assert api["client"].post(
            "/api/warming/accounts", json={"handle": f"@p{index}", "proxy_label": "mx-1"}
        ).status_code == 201
    blocked = api["client"].post(
        "/api/warming/accounts", json={"handle": "@p9", "proxy_label": "mx-1"}
    )
    assert blocked.status_code == 400
    assert "already carries" in blocked.json()["detail"]


def test_patch_plan_and_pause(api):
    account = api["client"].post("/api/warming/accounts", json={"handle": "@a"}).json()
    patched = api["client"].patch(
        f"/api/warming/accounts/{account['id']}",
        json={"window_start": "10:00", "cooldown_minutes": 240},
    )
    assert patched.status_code == 200
    assert patched.json()["plan"]["window_start"] == "10:00"

    paused = api["client"].post(
        f"/api/warming/accounts/{account['id']}/state", json={"state": "paused"}
    )
    assert paused.status_code == 200
    assert paused.json()["due_reason"] == "paused"

    assert api["client"].patch(
        f"/api/warming/accounts/{account['id']}", json={"sessions_per_day": 0}
    ).status_code == 400


def test_manual_run_is_queued_once(api, monkeypatch):
    account = api["client"].post("/api/warming/accounts", json={"handle": "@a"}).json()
    spawned: list = []
    monkeypatch.setattr(warming_api, "_spawn", spawned.append)

    first = api["client"].post(f"/api/warming/accounts/{account['id']}/run")
    assert first.status_code == 202
    run_id = first.json()["run_id"]
    assert len(spawned) == 1
    # The coroutine handed to the spawner is real; close it unrun.
    spawned[0].close()

    second = api["client"].post(f"/api/warming/accounts/{account['id']}/run")
    assert second.status_code == 409

    stored = api["client"].get(f"/api/warming/runs/{run_id}").json()
    assert stored["status"] == "queued"
    assert stored["trigger"] == "manual"
    assert api["client"].get("/api/warming/runs").json()["runs"][0]["id"] == run_id
    assert api["client"].get("/api/warming/runs/run-missing").status_code == 404


def test_unknown_account_is_404(api):
    assert api["client"].patch("/api/warming/accounts/warm-nope", json={}).status_code == 404
    assert api["client"].post("/api/warming/accounts/warm-nope/state",
                              json={"state": "paused"}).status_code == 404


# -- scheduler ------------------------------------------------------------
class QuietSurface:
    def __init__(self, **kwargs):
        self.kwargs = kwargs

    async def open_session(self):
        return None

    async def perform(self, kind, params):
        return f"did {kind}"

    async def close(self):
        return None


def test_tick_runs_due_account_then_respects_daily_cap(tmp_path):
    db = tmp_path / "ops.sqlite3"
    init_warming_schema(db)
    account = create_account(db, handle="@due")
    plan = WarmingPlan(
        account_id=account["id"], sessions_per_day=1, session_min_seconds=30,
        session_max_seconds=30, cooldown_minutes=10,
    )
    update_plan(db, account["id"], sessions_per_day=1, session_min_seconds=30,
                session_max_seconds=30, cooldown_minutes=10)
    # Pick an instant inside the account's window so the first tick is due.
    inside = datetime(2026, 3, 10, 18, 0, tzinfo=timezone.utc)  # 12:00 Mexico City

    first = asyncio.run(tick(db_path=db, data_dir=tmp_path, now=inside,
                             surface_factory=QuietSurface, chromium_version="124"))
    assert first[0].reason == "due"
    assert first[0].status == "succeeded"
    runs = list_runs(db, account_id=account["id"])
    assert len(runs) == 1 and runs[0]["status"] == "succeeded"
    assert get_run(db, runs[0]["id"])["actions"]

    second = asyncio.run(tick(db_path=db, data_dir=tmp_path, now=inside,
                              surface_factory=QuietSurface, chromium_version="124"))
    assert second[0].reason == "daily_cap"
    assert len(list_runs(db, account_id=account["id"])) == 1


def test_detect_chromium_version_returns_a_version_string():
    version = detect_chromium_version()
    assert version and version[0].isdigit()


def test_presets_endpoint_serves_the_vendor_schema_and_runnability(api):
    response = api["client"].get("/api/warming/presets")
    assert response.status_code == 200
    presets = {p["script_id"]: p for p in response.json()["presets"]}
    assert set(presets) == {"tiktok-web-warmup", "facebook-web-home-warmup", "facebook-web-reels-warmup"}

    tiktok = presets["tiktok-web-warmup"]
    assert tiktok["runnable"] is True
    assert tiktok["defaults"]["maxDurationSeconds"] == 180
    assert tiktok["defaults"]["maxVideos"] == 20
    assert tiktok["defaults"]["targetLikeProbabilityPercent"] == 35
    # the UI renders the form from this, so it has to be the vendor's schema
    assert tiktok["input_schema"]["properties"]["feed"]["enum"] == ["for-you", "following"]
    assert tiktok["input_schema"]["properties"]["maxDurationSeconds"]["maximum"] == 21600

    # both platforms have drivers now; the flag still means "we can drive it"
    assert presets["facebook-web-home-warmup"]["runnable"] is True
