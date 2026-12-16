"""Tests for cloud workspaces: store, cron subset, execution loop, HTTP surface.

Feed behavior and browser sessions are covered by the separate Chromium suites.
"""
from __future__ import annotations

import asyncio
import json
import random
import time
from base64 import b64encode
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from dataclasses import replace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import cloud_container, cloudspace, cloudspace_api, warming_runner
from app.automations import WarmingScript
from app.cloud_execution import drive, skip_reason
from app.config import settings
from app.cloud_network import normalize_proxy, public_workspace
from app.cloud_proxy_routes import ProxyRouteError
from app.credential_vault import CredentialVault
from app.db import connect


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
# per-item records
# --------------------------------------------------------------------------
def test_skip_reason_follows_the_gate_order():
    base = {"item_likeable": True, "reaction": "unliked", "likes": 0, "max_likes": 5}
    assert skip_reason(**base) is None
    assert skip_reason(**{**base, "item_likeable": False}) == "not_likeable"
    assert skip_reason(**{**base, "likes": 5}) == "max_likes_reached"
    assert skip_reason(**{**base, "reaction": "liked"}) == "already_liked"
    assert skip_reason(**{**base, "reaction": "unknown"}) == "already_liked"
    assert skip_reason(**base, allowlist=["video"], media="text") == "not_allowlisted"
    assert skip_reason(**base, allowlist=["video"], media="video") is None
    assert skip_reason(**base, excluded=True) == "excluded"
    assert skip_reason(**base, dice=False) == "dice_miss"
    assert skip_reason(**base, confirmed=False) == "not_confirmed"


class _FakeMouse:
    def __init__(self) -> None:
        self.clicks: list[tuple[float, float]] = []

    async def move(self, x: float, y: float, steps: int = 1) -> None:
        return None

    async def click(self, x: float, y: float) -> None:
        self.clicks.append((x, y))


class _FakeKeyboard:
    async def press(self, key: str) -> None:
        return None


class _FakeLocator:
    async def count(self) -> int:
        return 0


class _FakePage:
    """Exactly the page surface ``FeedPage`` touches, backed by a card list."""

    def __init__(self, cards: list[dict], *, confirm: bool = True) -> None:
        self.cards = [dict(card) for card in cards]
        self.index = 0
        self.confirm = confirm
        self.url = "https://fixture.test/feed"
        self.mouse = _FakeMouse()
        self.keyboard = _FakeKeyboard()

    def is_closed(self) -> bool:
        return False

    def on(self, event: str, handler) -> None:
        return None

    def remove_listener(self, event: str, handler) -> None:
        return None

    async def goto(self, url: str, wait_until: str | None = None) -> None:
        self.url = url

    def locator(self, selector: str) -> _FakeLocator:
        return _FakeLocator()

    async def evaluate(self, script: str, payload: dict | None = None) -> dict | None:
        payload = payload or {}
        operation = payload.get("operation")
        if operation == "read":
            return dict(self.cards[self.index]) if self.index < len(self.cards) else None
        if operation == "advance":
            self.index = min(self.index + 1, len(self.cards))
            return {"advance": "scroll"}
        if operation == "like":
            card = self.cards[self.index]
            if card["reaction"] != "unliked" or not card.get("clickable", True):
                return {"clicked": False}
            if self.confirm:
                card["reaction"] = "liked"
            return {"clicked": True, "x": 12, "y": 24}
        return {}


class _FakeSurface:
    def __init__(self, page: _FakePage) -> None:
        self._page = page

    async def _assert_logged_in(self) -> None:
        return None


def _card(key, *, text="", author="roaster", media="video", reaction="unliked", likeable=True,
          clickable=True):
    return {
        "key": key, "ready": True, "media": media, "reaction": reaction, "likeable": likeable,
        "clickable": clickable,
        "signals": {"text": text, "hashtags": [], "author_handle": author, "author_name": author},
    }


def _fake_run(script_id, params, cards, *, confirm=True):
    script = WarmingScript.build(script_id, params)
    surface = _FakeSurface(_FakePage(cards, confirm=confirm))
    rows: list[dict] = []
    result = asyncio.run(drive(
        script, surface, deadline=time.monotonic() + 30, rng=random.Random(7),
        home_url="https://fixture.test/feed", record=rows.append,
    ))
    return result, rows


def test_drive_records_one_row_per_item_with_its_own_reason():
    result, rows = _fake_run("facebook-web-home-warmup", {
        "maxItems": 6, "maxLikes": 1, "dwellDurationSeconds": {"min": 1, "max": 1},
        "likeContentTypes": ["video"],
        "targetRules": [{"name": "Coffee", "matchMode": "all", "keywords": ["coffee"]}],
        "excludedKeywords": ["casino"],
        "targetLikeProbabilityPercent": 100, "nonTargetLikeProbabilityPercent": 0,
    }, [
        _card("text-post", text="plain note", media="text"),
        _card("excluded-card", text="Casino coffee tasting"),
        _card("off-target", text="bread baking"),
        _card("target", text="coffee tasting", author="@roaster"),
        _card("over-cap", text="coffee again"),
        _card("no-rail", text="coffee no rail", likeable=False),
    ])
    assert result.status == "succeeded"
    assert [row["seq"] for row in rows] == [1, 2, 3, 4, 5, 6]
    assert [row["item_key"] for row in rows] == [
        "text-post", "excluded-card", "off-target", "target", "over-cap", "no-rail"]
    assert [row["skipped_reason"] for row in rows] == [
        "not_allowlisted", "excluded", "dice_miss", None, "max_likes_reached", "not_likeable"]
    assert [row["liked"] for row in rows] == [False, False, False, True, False, False]
    assert rows[3]["author"] == "@roaster" and rows[3]["text"] == "coffee tasting"
    assert all(row["dwell_ms"] >= 900 for row in rows)
    assert (result.items, result.likes) == (len(rows), 1)


def test_drive_records_already_liked_and_unconfirmed_rows():
    result, rows = _fake_run("tiktok-web-warmup", {
        "maxVideos": 3, "maxLikes": 5, "watchDurationSeconds": {"min": 1, "max": 1},
        "nonTargetLikeProbabilityPercent": 100,
    }, [
        # A control that already reads as liked is never clicked again, and a
        # like the driver could not click is recorded as unconfirmed.
        _card("already", text="seen before", reaction="liked"),
        _card("unconfirmed", text="click did nothing", clickable=False),
        _card("no-rail", text="no rail here", likeable=False),
    ])
    assert result.status == "succeeded"
    assert [row["skipped_reason"] for row in rows] == ["already_liked", "not_confirmed", "not_likeable"]
    assert [row["liked"] for row in rows] == [False, False, False]
    assert result.likes == 0


def test_execution_detail_returns_items_and_stats(api):
    client = api["client"]
    path = api["db"]["db"]
    space = client.post("/api/cloud-spaces", json={"name": "dd"}).json()
    execution = cloudspace.create_execution(
        path, space_id=space["id"], script_id="tiktok-web-warmup", params={})
    rows = [
        {"seq": 1, "item_key": "v1", "author": "@one", "text": "a" * 260, "dwell_ms": 4200,
         "likeable": True, "liked": True, "skipped_reason": None},
        {"seq": 2, "item_key": "v2", "author": "@two", "text": "second", "dwell_ms": 2600,
         "likeable": True, "liked": False, "skipped_reason": "dice_miss"},
        {"seq": 3, "item_key": "v3", "author": "", "text": "third", "dwell_ms": 1000,
         "likeable": False, "liked": False, "skipped_reason": "not_likeable"},
    ]
    for row in rows:
        cloudspace.record_execution_item(path, execution["id"], row)

    detail = client.get(
        f"/api/cloud-spaces/{space['id']}/rpa/executions/{execution['id']}").json()
    assert [item["seq"] for item in detail["items"]] == [1, 2, 3]
    assert detail["items"][0]["text"] == "a" * 200
    assert detail["items"][0]["skipped_reason"] is None
    assert detail["items"][1]["skipped_reason"] == "dice_miss"
    assert detail["items"][2]["likeable"] is False
    assert detail["stats"] == {
        "watched": 3, "liked": 1, "avg_dwell_ms": 2600, "missed": 1,
        "source": "items", "updated_at": detail["items"][-1]["recorded_at"],
    }

    listed = client.get(f"/api/cloud-spaces/{space['id']}/rpa/executions").json()
    assert "items" not in listed["items"][0]
    assert listed["items"][0]["stats"] == detail["stats"]


def test_finish_counts_rows_instead_of_reported_totals(db):
    path = db["db"]
    space = cloudspace.create_space(path, name="dd")
    execution = cloudspace.create_execution(
        path, space_id=space["id"], script_id="tiktok-web-warmup", params={})
    for seq, liked, likeable in [(1, True, True), (2, False, True), (3, False, False), (4, False, True)]:
        cloudspace.record_execution_item(path, execution["id"], {
            "seq": seq, "item_key": f"v{seq}", "text": "x", "dwell_ms": 1000,
            "likeable": likeable, "liked": liked,
            "skipped_reason": None if liked else "dice_miss",
        })

    cloudspace._finish(path, execution["id"], "stopped")

    row = cloudspace.get_execution(path, execution["id"])
    assert (row["status"], row["items_done"], row["likes_done"]) == ("stopped", 4, 1)
    assert row["items_done"] == len(cloudspace.list_execution_items(path, execution["id"]))
    with connect(path) as conn:
        counted = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(liked), 0) FROM cloud_execution_items WHERE execution_id=?",
            (execution["id"],),
        ).fetchone()
    assert (row["items_done"], row["likes_done"]) == (counted[0], counted[1])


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
    # The form starts from our farming pacing, not the vendor's demo numbers...
    assert tiktok["defaults"]["maxDurationSeconds"] == 900
    assert tiktok["defaults"]["watchDurationSeconds"] == {"min": 8, "max": 28}
    # ...while the schema it renders still mirrors the vendor field for field.
    assert tiktok["input_schema"]["properties"]["maxDurationSeconds"]["default"] == 180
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


def test_upgrade_preserves_execution_records_and_schedule_ids(db):
    path = db["db"]
    space = cloudspace.create_space(path, name="Before upgrade")
    schedule = cloudspace.create_schedule(path, space_id=space["id"], script_id="tiktok-web-warmup",
                                          params={}, kind="cron", cron="0 9 * * *")
    with cloudspace.connect(path) as conn:
        conn.execute("DROP TABLE cloud_executions")
        old_ddl = cloudspace.EXECUTION_TABLE.replace(", 'stopped'", "")
        conn.execute(old_ddl)
        conn.execute("""INSERT INTO cloud_executions
            (id, space_id, script_id, trigger, status, scheduled_at, items_done, likes_done, schedule_id)
            VALUES ('ex_old', ?, 'tiktok-web-warmup', 'schedule', 'succeeded', '2026-12-07', 7, 2, ?)
        """, (space["id"], schedule["id"]))
    before = cloudspace.get_execution(path, "ex_old")
    for _ in range(2):
        cloudspace.init_cloud_schema(path)
        assert cloudspace.get_execution(path, "ex_old") == before
        assert cloudspace.get_schedule(path, schedule["id"]) == schedule
    with cloudspace.connect(path) as conn:
        names = {row[1] for row in conn.execute("PRAGMA index_list(cloud_executions)")}
        assert {"idx_cloud_exec_space", "idx_cloud_exec_status"} <= names
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
    queued = cloudspace.fire_schedule(path, schedule["id"])
    assert asyncio.run(cloudspace.stop_execution(path, queued))["status"] == "stopped"


def test_stop_while_browser_opens_is_idempotent(db, monkeypatch):
    path = db["db"]

    async def scenario():
        opening, closing, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

        class Surface:
            async def open_session(self):
                opening.set()
                await asyncio.Future()

            async def close(self):
                closing.set()
                await release.wait()

        monkeypatch.setattr(cloudspace, "SURFACE_FACTORY", lambda **_: Surface())
        space = cloudspace.create_space(path, name="Starting")
        execution = cloudspace.create_execution(path, space_id=space["id"], script_id="tiktok-web-warmup", params={})
        cloudspace.launch_execution(path, db["dir"], execution["id"])
        await opening.wait()
        first = asyncio.create_task(cloudspace.stop_execution(path, execution["id"]))
        await closing.wait()
        second = asyncio.create_task(cloudspace.stop_execution(path, execution["id"]))
        await asyncio.sleep(0)
        assert not first.done() and not second.done()
        release.set()
        assert [row["status"] for row in await asyncio.gather(first, second)] == ["stopped", "stopped"]
        assert cloudspace.get_space(path, space["id"])["status"] == "stopped"

    asyncio.run(asyncio.wait_for(scenario(), timeout=3))


def test_schedule_names_and_platform_consistency(api):
    client = api["client"]
    space = client.post("/api/cloud-spaces", json={"name": "test"}).json()
    workspace = "/api/cloud-spaces/" + space["id"]
    endpoint = workspace + "/rpa/schedules"
    config = {"scriptKey": "tiktok-web-warmup", "name": "Daily", "kind": "cron", "cron": "0 9 * * *"}
    result = client.post(endpoint, json=config)
    assert result.status_code == 201, result.text
    assert result.json()["name"] == "Daily"
    schedule = endpoint + "/" + result.json()["id"]
    assert client.patch(workspace, json={"platform": "facebook"}).status_code == 409
    assert client.put(schedule, json={**config, "name": "After rename"}).json()["name"] == "After rename"
    assert client.post(schedule + "/pause").json()["enabled"] == 0
    assert client.post(schedule + "/resume").json()["enabled"] == 1
    assert client.delete(schedule).status_code == 200
    assert client.patch(workspace, json={"platform": "facebook"}).status_code == 200
    assert client.post(endpoint, json=config).status_code == 400


@pytest.mark.parametrize("params", [
    {"watchDurationSeconds": {"min": 20, "max": 8}},
    {"maxVideos": 1, "maxLikes": 2},
    {"nonTargetLikeProbabilityPercent": 90},
    {"targetRules": [{"name": "No matchers"}]},
])
def test_cloud_rejects_inconsistent_run_and_schedule_inputs(api, params):
    client = api["client"]
    space = client.post("/api/cloud-spaces", json={"name": "constraints"}).json()
    root = "/api/cloud-spaces/" + space["id"] + "/rpa"
    payload = {"scriptKey": "tiktok-web-warmup", "input": params}
    assert client.post(root + "/executions", json=payload).status_code == 400
    assert client.post(root + "/schedules", json={**payload, "kind": "cron", "cron": "0 9 * * *"}).status_code == 400


# --------------------------------------------------------------------------
# network summary
# --------------------------------------------------------------------------
SG_EXIT = {"type": "external", "server": "http://203.166.135.206:443",
           "username": "oZBVNsKQ", "password": "QeS2vDcy"}


def test_network_summary_names_exit_and_relay_without_credentials(db):
    space = cloudspace.create_space(db["db"], name="SG-01", proxy=dict(SG_EXIT))
    assert space["network"] == {"exit": "203.166.135.206:443", "exit_server": SG_EXIT["server"], "relay": "未配置中转",
                                "relay_mode": "none", "exit_kind": "external",
                                "exit_label": "203.166.135.206:443", "exit_has_auth": True}
    serialized = json.dumps(space["network"], ensure_ascii=False)
    assert "QeS2vDcy" not in serialized and "oZBVNsKQ" not in serialized


def test_network_summary_labels_custom_relay_and_direct_workspace(db):
    custom = cloudspace.create_space(db["db"], name="HK-01", proxy={
        **SG_EXIT,
        "relay": {"server": "http://172.18.0.10:7890", "username": "relay-user", "password": "relay-pass"},
    })
    assert custom["network"] == {"exit": "203.166.135.206:443", "relay": "自定义中转",
                                 "relay_mode": "custom", "exit_kind": "external",
                                 "exit_server": SG_EXIT["server"], "relay_server": "http://172.18.0.10:7890",
                                 "relay_host": "172.18.0.10", "exit_label": "203.166.135.206:443",
                                 "exit_has_auth": True, "relay_has_auth": True}
    assert "relay-pass" not in json.dumps(custom["network"], ensure_ascii=False)

    direct = cloudspace.create_space(db["db"], name="DIRECT")
    assert direct["network"] == {"relay": "未配置中转", "relay_mode": "none",
                                 "exit_kind": "direct", "exit_label": "未配置出口代理"}
    assert "exit" not in direct["network"]


def test_network_summary_keeps_unresolved_pin_as_historical_source(db, monkeypatch):
    monkeypatch.setattr("app.cloud_network.settings", replace(settings, proxy_config_dir=db["dir"]))
    pinned = cloudspace.create_space(db["db"], name="SG-02", proxy={
        "type": "pinned", "server": "http://aitoearn-auth-proxy:7901",
        "relay": {"name": "SG-Resi-2", "server": "http://172.18.0.10:7902"},
    })
    assert pinned["network"]["relay_mode"] == "unknown"
    assert pinned["network"]["exit_kind"] == "external"
    assert "exit_server" not in pinned["network"]
    assert pinned["network"]["binding_status"] == "unresolved"
    assert pinned["network"]["saved_listener"] == "http://aitoearn-auth-proxy:7901"
    assert pinned["pin"]["relay"] == {"name": "SG-Resi-2"}


def test_api_workspace_payload_carries_network_and_refreshes_on_update(api):
    created = api["client"].post(
        "/api/cloud-spaces",
        json={"name": "SG-01", "proxy": {"type": "external", "server": "http://203.166.135.206:443",
                                         "username": "oZBVNsKQ", "password": "QeS2vDcy"}},
    ).json()
    assert created["network"]["exit"] == "203.166.135.206:443"
    assert created["network"]["relay_mode"] == "none"

    payload = api["client"].get(f"/api/cloud-spaces/{created['id']}").text
    assert "QeS2vDcy" not in payload

    patched = api["client"].patch(
        f"/api/cloud-spaces/{created['id']}",
        json={"proxy": {"type": "external", "server": "http://198.51.100.7:8000",
                        "username": "u", "password": "secret-pass"}},
    ).json()
    assert patched["network"] == {"exit": "198.51.100.7:8000", "relay": "未配置中转",
                                  "relay_mode": "none", "exit_kind": "external",
                                  "exit_server": "http://198.51.100.7:8000",
                                  "exit_label": "198.51.100.7:8000", "exit_has_auth": True}
    assert "secret-pass" not in json.dumps(patched, ensure_ascii=False)


def test_pinned_exit_survives_editing_and_is_described_honestly(api, db, monkeypatch):
    monkeypatch.setattr("app.cloud_network.settings", replace(settings, proxy_config_dir=db["dir"]))
    pinned = {"type": "pinned", "server": "http://aitoearn-auth-proxy:7901",
              "username": "ops", "password": "bridge-pass",
              "relay": {"type": "listener", "server": "aitoearn-auth-proxy:7901", "name": "SG-Resi-1"}}
    # Batch login provisions pinned workspaces directly; the HTTP surface refuses
    # to create one because an operator must not fabricate a managed listener.
    space = cloudspace.create_space(db["db"], name="SG-01", proxy=pinned)
    created = api["client"].get(f"/api/cloud-spaces/{space['id']}").json()
    assert created["network"]["relay"] == "中转配置未知"
    assert "exit_server" not in created["network"]
    assert created["proxy"]["type"] == "external"
    assert created["proxy"]["managed"] is True
    assert "bridge-pass" not in json.dumps(created, ensure_ascii=False)

    patched = api["client"].patch(
        f"/api/cloud-spaces/{space['id']}", json={"name": "SG-01b"},
    ).json()
    assert patched["name"] == "SG-01b"
    assert patched["proxy"]["type"] == "external"
    assert patched["network"]["exit_kind"] == "external"
    assert patched["pin"]["relay"]["name"] == "SG-Resi-1"
    stored = cloudspace.get_space(db["db"], space["id"])
    assert stored["proxy"]["server"].endswith(":7901")

    with pytest.raises(ValueError):
        normalize_proxy({"type": "pinned"})


def test_public_workspace_never_leaks_pinned_credentials(db):
    space = cloudspace.create_space(db["db"], name="SG-01", proxy={
        "type": "pinned", "server": "http://aitoearn-auth-proxy:7901",
        "username": "ops", "password": "bridge-pass",
        "relay": {"type": "listener", "server": "aitoearn-auth-proxy:7901", "name": "SG-Resi-1"},
    })
    public = public_workspace(space)
    assert public["proxy"]["type"] == "external"
    assert public["proxy"]["server"] == "http://aitoearn-auth-proxy:7901"
    dumped = json.dumps(public, ensure_ascii=False)
    assert "bridge-pass" not in dumped


# --------------------------------------------------------------------------
# stats
# --------------------------------------------------------------------------
def _local_moment(days_ago: int, hour: int, minute: int = 0) -> datetime:
    """A UTC instant on the local calendar day `days_ago` days back."""
    local = datetime.now().astimezone() - timedelta(days=days_ago)
    return local.replace(hour=hour, minute=minute, second=0, microsecond=0).astimezone(timezone.utc)


def _insert_run(path, space_id: str, status: str, started: datetime, seconds: int | None) -> None:
    finished = None if seconds is None else started + timedelta(seconds=seconds)
    with connect(path) as conn:
        conn.execute(
            "INSERT INTO cloud_executions (id, space_id, script_id, params_json, trigger, status, "
            "scheduled_at, started_at, finished_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (f"ex_{uuid4().hex[:12]}", space_id, "tiktok-web-warmup", "{}", "manual", status,
             started.isoformat(timespec="seconds"),
             started.isoformat(timespec="seconds"),
             finished.isoformat(timespec="seconds") if finished else None),
        )


@pytest.fixture()
def seeded(db):
    spaces = {
        "sg01": cloudspace.create_space(db["db"], name="SG-01", proxy={
            "type": "external", "server": "http://203.166.135.206:443", "username": "u", "password": "p",
            "relay": {"server": "http://172.18.0.10:7890"}}),
        "sg02": cloudspace.create_space(db["db"], name="SG-02"),
        "fb01": cloudspace.create_space(db["db"], name="FB-01", platform="facebook"),
        "old": cloudspace.create_space(db["db"], name="OLD-01"),
    }
    with connect(db["db"]) as conn:
        conn.execute("UPDATE cloud_spaces SET account_handle = 'fqlrxbsadtfw' WHERE id = ?",
                     (spaces["sg01"]["id"],))
    today_early = _local_moment(0, 12)
    today_late = _local_moment(0, 13)
    three_days = _local_moment(3, 12)
    two_days = _local_moment(2, 12)
    eight_days = _local_moment(8, 12)
    yesterday = _local_moment(1, 12)
    sg01 = spaces["sg01"]["id"]
    _insert_run(db["db"], sg01, "succeeded", today_early, 34 * 60)      # 2040s, today
    _insert_run(db["db"], sg01, "succeeded", today_late, 10 * 60)       # 600s, today
    _insert_run(db["db"], sg01, "failed", three_days, 45 * 60)          # 2700s, 3 days back
    _insert_run(db["db"], sg01, "needs_login", two_days, None)          # abnormal, 2 days back
    _insert_run(db["db"], sg01, "stopped", eight_days, 5 * 60)          # outside 7d
    _insert_run(db["db"], spaces["fb01"]["id"], "succeeded", yesterday, 20 * 60)  # 1200s
    _insert_run(db["db"], spaces["old"]["id"], "succeeded", today_early, 60 * 60)
    cloudspace.archive_space(db["db"], spaces["old"]["id"])
    return {"db": db["db"], "spaces": spaces, "today_late": today_late}


def test_stats_totals_seconds_abnormal_and_daily(seeded):
    payload = cloudspace.space_stats(seeded["db"], window="7d")
    assert payload["window"] == "7d" and payload["generated_at"].endswith("Z")
    assert payload["totals"] == {"accounts": 3, "runs": 5, "seconds": 6540, "abnormal": 1}
    rows = payload["rows"]
    assert [row["name"] for row in rows] == ["SG-01", "FB-01", "SG-02"]

    sg01, fb01, sg02 = rows
    assert sg01["account_handle"] == "fqlrxbsadtfw"
    assert sg01["today"] == {"runs": 2, "seconds": 2640}
    assert sg01["window"] == {"runs": 4, "seconds": 5340}
    assert sg01["daily"] == [0, 0, 0, 1, 1, 0, 2]
    assert sg01["last_run_at"] == seeded["today_late"].isoformat(timespec="seconds")
    assert sg01["exit"] == "203.166.135.206:443" and sg01["relay"] == "自定义中转"
    assert sg01["relay_mode"] == "custom"

    assert fb01["today"] == {"runs": 0, "seconds": 0}
    assert fb01["window"] == {"runs": 1, "seconds": 1200}
    assert fb01["daily"] == [0, 0, 0, 0, 0, 1, 0]
    assert fb01["platform"] == "facebook"

    assert sg02["window"] == {"runs": 0, "seconds": 0} and sg02["daily"] == [0] * 7
    assert sg02["last_run_at"] is None
    assert sg02["relay_mode"] == "none" and "exit" not in sg02

    assert all(row["space_id"] != seeded["spaces"]["old"]["id"] for row in rows)


def test_stats_windows_and_platform_filter(seeded):
    today = cloudspace.space_stats(seeded["db"], window="today")
    assert today["totals"] == {"accounts": 3, "runs": 2, "seconds": 2640, "abnormal": 0}
    assert [row["daily"] for row in today["rows"]] == [[2], [0], [0]]
    assert [row["window"] for row in today["rows"]] == [row["today"] for row in today["rows"]]

    month = cloudspace.space_stats(seeded["db"], window="30d")
    assert month["totals"] == {"accounts": 3, "runs": 6, "seconds": 6840, "abnormal": 1}
    sg01 = month["rows"][0]
    assert len(sg01["daily"]) == 30 and sum(sg01["daily"]) == 5
    assert sg01["daily"][29] == 2 and sg01["daily"][21] == 1

    facebook = cloudspace.space_stats(seeded["db"], window="7d", platform="facebook")
    assert facebook["totals"] == {"accounts": 1, "runs": 1, "seconds": 1200, "abnormal": 0}
    assert [row["name"] for row in facebook["rows"]] == ["FB-01"]


def test_api_stats_freezes_contract(api, monkeypatch):
    space = cloudspace.create_space(api["db"]["db"], name="SG-01", proxy={
        "type": "external", "server": "http://203.166.135.206:443", "username": "u", "password": "p"})
    with connect(api["db"]["db"]) as conn:
        conn.execute("UPDATE cloud_spaces SET account_handle = 'fqlrxbsadtfw' WHERE id = ?", (space["id"],))
    started = _local_moment(0, 9)
    _insert_run(api["db"]["db"], space["id"], "succeeded", started, 600)

    async def fake_locate(root, host):
        return {"address": "203.166.135.206", "country_code": "SG", "country": "新加坡"}

    monkeypatch.setattr("app.geoip.locate", fake_locate)
    payload = api["client"].get("/api/cloud-spaces/stats?window=today").json()
    assert payload["window"] == "today"
    assert payload["totals"] == {"accounts": 1, "runs": 1, "seconds": 600, "abnormal": 0}
    row = payload["rows"][0]
    assert row == {
        "space_id": space["id"], "name": "SG-01", "platform": "tiktok",
        "account_handle": "fqlrxbsadtfw", "exit": "203.166.135.206:443",
        "relay": "未配置中转", "relay_mode": "none", "exit_kind": "external",
        "exit_label": "203.166.135.206:443",
        "exit_country": "SG", "exit_country_name": "新加坡",
        "today": {"runs": 1, "seconds": 600}, "window": {"runs": 1, "seconds": 600},
        "last_run_at": started.isoformat(timespec="seconds"), "daily": [1],
    }
    assert api["client"].get("/api/cloud-spaces/stats?window=14d").status_code == 422


# --------------------------------------------------------------------------
# account handle backfill
# --------------------------------------------------------------------------
def test_backfill_names_cards_from_the_vault_once(db):
    empty = cloudspace.create_space(db["db"], name="SG-01")
    named = cloudspace.create_space(db["db"], name="HK-01")
    with connect(db["db"]) as conn:
        conn.execute("UPDATE cloud_spaces SET account_handle = 'keeper' WHERE id = ?", (named["id"],))
    vault = CredentialVault(db["dir"])
    vault.put("task-1", "fqlrxbsadtfw", "pw", workspace_id=empty["id"])
    vault.put("task-2", "another", "pw2", workspace_id=named["id"])

    assert cloudspace.backfill_account_handles(db["db"], vault) == 1
    assert cloudspace.get_space(db["db"], empty["id"])["account_handle"] == "fqlrxbsadtfw"
    assert cloudspace.get_space(db["db"], named["id"])["account_handle"] == "keeper"
    assert cloudspace.backfill_account_handles(db["db"], vault) == 0


def test_container_proxy_url_carries_credentials_and_strips_nothing_else():
    url = cloudspace._container_proxy_url(
        {"server": "http://1.2.3.4:8000", "username": "a b", "password": "p@ss:w"}
    )
    assert url == "http://a%20b:p%40ss%3Aw@1.2.3.4:8000"


def test_container_proxy_url_rejects_incomplete_server():
    with pytest.raises(ProxyRouteError):
        cloudspace._container_proxy_url({"server": "http://1.2.3.4"})


def test_container_surface_attaches_over_cdp_without_launching(monkeypatch):
    started: list[dict] = []
    closed: list[str] = []
    monkeypatch.setenv("OPS_CLOUD_CONTAINERS", "1")
    monkeypatch.setattr(cloud_container, "up", lambda spec: started.append(spec) or {"cdp": "http://127.0.0.1:39300"})
    monkeypatch.setattr(cloud_container, "down", lambda space_id: closed.append(space_id))
    space = {
        "id": "ws_0123456789abcdef",
        "platform": "tiktok",
        "home_url": "https://www.tiktok.com/foryou",
        "viewport": {"width": 1280, "height": 720},
        "proxy": {"type": "external", "server": "http://203.0.113.7:1080", "username": "u", "password": "p"},
    }
    surface = asyncio.run(cloudspace._open_surface(space, Path("/tmp/ops"), headless=True, manual=True))
    assert isinstance(surface, warming_runner.RemoteWarmingSurface)
    assert surface.url == "http://127.0.0.1:39300"
    assert started and started[0].space_id == "ws_0123456789abcdef"
    assert started[0].proxy_url == "http://u:p@203.0.113.7:1080"


def test_container_surface_requires_a_proxy(monkeypatch):
    monkeypatch.setenv("OPS_CLOUD_CONTAINERS", "1")
    space = {"id": "ws_0123456789abcdef", "platform": "tiktok", "proxy": {"type": "direct"}}
    with pytest.raises(ProxyRouteError) as excinfo:
        asyncio.run(cloudspace._open_surface(space, Path("/tmp/ops"), headless=True, manual=True))
    assert excinfo.value.code == "container_needs_proxy"


def test_flag_off_keeps_the_in_process_surface(monkeypatch):
    monkeypatch.delenv("OPS_CLOUD_CONTAINERS", raising=False)
    space = {"id": "ws_0123456789abcdef", "platform": "tiktok", "proxy": {"type": "direct"}}
    surface = cloudspace._surface_for(space, Path("/tmp/ops"), headless=True, manual=False)
    assert not isinstance(surface, warming_runner.RemoteWarmingSurface)


def test_batch_login_queues_valid_rows_and_fails_only_bad_ones(api, monkeypatch):
    from app import main as app_main

    queued: list[dict] = []
    monkeypatch.setattr(app_main, "queue_authorization_login", lambda **kw: queued.append(kw) or {"task_id": "t1"}, raising=True)
    monkeypatch.setattr(app_main, "schedule_auto_logins", lambda **kw: 0, raising=True)
    client = api["client"]
    body = {"rows": [
        {"account": "alice", "password": "p", "exit": "203.0.113.7:1080:u:p"},
        {"account": "bob", "password": "p", "exit": "1.2.3.4:8080:only"},
        {"account": "carol", "password": "p", "exit": ""},
        {"account": "dave", "password": "p", "exit": "203.0.113.9:1080:u:p", "protocol": "http"},
    ]}
    resp = client.post("/api/cloud-spaces/batch-login", json=body)
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert payload["queued"] == 2
    by_index = {item["index"]: item for item in payload["items"]}
    assert by_index[1]["status"] == "queued"
    assert by_index[2]["status"] == "failed" and "出口代理无效" in by_index[2]["error"]
    assert by_index[3]["status"] == "failed" and "缺少出口代理" in by_index[3]["error"]
    assert by_index[4]["status"] == "queued"
    assert [row["login"] for row in queued] == ["alice", "dave"]
    assert queued[1]["explicit_proxy"]["server"].startswith("http://")


def test_batch_login_binds_and_creates_workspaces(api, monkeypatch):
    from app import main as app_main

    queued: list[dict] = []
    monkeypatch.setattr(app_main, "queue_authorization_login", lambda **kw: queued.append(kw) or {"task_id": "t1"}, raising=True)
    monkeypatch.setattr(app_main, "schedule_auto_logins", lambda **kw: 0, raising=True)
    client = api["client"]
    resp = client.post("/api/cloud-spaces/batch-login", json={"rows": [
        {"account": "alice", "password": "p", "exit": "203.0.113.7:1080:u:p", "workspace_name": "SG-09"},
    ]})
    assert resp.status_code == 200, resp.text
    workspace_id = resp.json()["items"][0]["workspace_id"]
    space = cloudspace.get_space(api["db"]["db"], workspace_id)
    assert space["name"] == "SG-09"
    assert queued[0]["workspace_id"] == workspace_id
    assert queued[0]["profile_dir"].endswith(workspace_id)


def test_batch_login_accepts_a_configured_relay_name(api, monkeypatch):
    from app import cloudspace_api as api_module
    from app import main as app_main

    queued: list[dict] = []
    monkeypatch.setattr(app_main, "queue_authorization_login", lambda **kw: queued.append(kw) or {"task_id": "t1"}, raising=True)
    monkeypatch.setattr(app_main, "schedule_auto_logins", lambda **kw: 0, raising=True)
    monkeypatch.setattr(api_module, "resolve_proxy_node",
                        lambda name: {"server": "http://127.0.0.1:7901", "username": "", "password": ""}, raising=True)
    client = api["client"]
    resp = client.post("/api/cloud-spaces/batch-login", json={"rows": [
        {"account": "alice", "password": "p", "exit": "203.0.113.7:1080:u:p", "relay": "SG-Relay"},
    ]})
    assert resp.status_code == 200, resp.text
    assert resp.json()["items"][0]["status"] == "queued"
    assert queued[0]["explicit_proxy"]["relay"]["name"] == "SG-Relay"


def _cookie_db(data_dir, space_id, rows):
    import sqlite3

    profile = cloudspace.profile_dir(data_dir, space_id)
    (profile / "Default").mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(profile / "Default" / "Cookies")
    con.execute("CREATE TABLE cookies (host_key TEXT, name TEXT, expires_utc INTEGER)")
    con.executemany("INSERT INTO cookies VALUES (?,?,?)", rows)
    con.commit()
    con.close()
    return profile


def test_login_state_reads_real_session_cookie(tmp_path):
    data_dir = tmp_path
    space_id = "ws_" + "a" * 16
    future = int((__import__("datetime").datetime(2030, 1, 1, tzinfo=__import__("datetime").timezone.utc)
                  - __import__("datetime").datetime(1601, 1, 1, tzinfo=__import__("datetime").timezone.utc)).total_seconds() * 1_000_000)
    _cookie_db(data_dir, space_id, [(".tiktok.com", "sessionid", future)])
    state = cloudspace.login_state(data_dir, space_id, "tiktok")
    assert state["state"] == "logged_in"
    assert state["cookie"] == "sessionid"
    assert state["expires_at"].startswith("2030")


def test_login_state_is_logged_out_without_a_session_cookie(tmp_path):
    space_id = "ws_" + "b" * 16
    _cookie_db(tmp_path, space_id, [(".tiktok.com", "_gid", 0)])
    assert cloudspace.login_state(tmp_path, space_id, "tiktok")["state"] == "logged_out"


def test_login_state_treats_expired_session_as_logged_out(tmp_path):
    space_id = "ws_" + "c" * 16
    past = int((__import__("datetime").datetime(2020, 1, 1, tzinfo=__import__("datetime").timezone.utc)
                - __import__("datetime").datetime(1601, 1, 1, tzinfo=__import__("datetime").timezone.utc)).total_seconds() * 1_000_000)
    _cookie_db(tmp_path, space_id, [(".tiktok.com", "sessionid", past)])
    assert cloudspace.login_state(tmp_path, space_id, "tiktok")["state"] == "logged_out"


def test_login_state_unknown_before_the_profile_is_used(tmp_path):
    assert cloudspace.login_state(tmp_path, "ws_" + "d" * 16, "tiktok")["state"] == "unknown"


def test_login_state_picks_the_platform_cookie(tmp_path):
    space_id = "ws_" + "e" * 16
    _cookie_db(tmp_path, space_id, [(".facebook.com", "c_user", 0)])
    assert cloudspace.login_state(tmp_path, space_id, "tiktok")["state"] == "logged_out"
    assert cloudspace.login_state(tmp_path, space_id, "facebook")["state"] == "logged_in"


def test_workspace_payload_carries_login_state(api):
    space = cloudspace.create_space(api["db"]["db"], name="SG-07")
    data_dir = api["db"]["dir"]
    future = int((__import__("datetime").datetime(2030, 1, 1, tzinfo=__import__("datetime").timezone.utc)
                  - __import__("datetime").datetime(1601, 1, 1, tzinfo=__import__("datetime").timezone.utc)).total_seconds() * 1_000_000)
    _cookie_db(data_dir, space["id"], [(".tiktok.com", "sessionid", future)])
    payload = api["client"].get("/api/cloud-spaces").json()["spaces"]
    row = next(item for item in payload if item["id"] == space["id"])
    assert row["login"]["state"] == "logged_in"


def test_egress_ip_reads_the_browser(monkeypatch):
    class Page:
        async def evaluate(self, script):
            assert "ipify" in script
            return "61.13.170.93"

    class Surface:
        page = Page()

    monkeypatch.setitem(cloudspace.LIVE, "ws_x", Surface())
    result = asyncio.run(cloudspace.egress_ip("ws_x"))
    assert result == {"ip": "61.13.170.93", "error": ""}


def test_egress_ip_reports_a_blocked_probe(monkeypatch):
    class Page:
        async def evaluate(self, script):
            raise RuntimeError("net::ERR_PROXY_CONNECTION_FAILED")

    class Surface:
        page = Page()

    monkeypatch.setitem(cloudspace.LIVE, "ws_y", Surface())
    result = asyncio.run(cloudspace.egress_ip("ws_y"))
    assert result["ip"] == ""
    assert "ERR_PROXY_CONNECTION_FAILED" in result["error"]


def test_measured_egress_is_separate_from_pinned_endpoint(db, monkeypatch):
    monkeypatch.setattr("app.cloud_network.settings", replace(settings, proxy_config_dir=db["dir"]))
    space = cloudspace.create_space(db["db"], name="SG-02", proxy={
        "type": "pinned", "server": "http://aitoearn-auth-proxy:7901",
        "relay": {"name": "SG-Resi-2", "server": "http://172.18.0.10:7902"},
    })
    cloudspace.record_egress(db["db"], space["id"], "23.177.152.31")
    network = cloudspace.get_space(db["db"], space["id"])["network"]
    assert "exit_server" not in network
    assert network["exit_label"] == "出口配置未知"
    assert network["exit_kind"] == "external"
    assert network["measured_egress"]["ip"] == "23.177.152.31"
    assert network["measured_egress"]["at"]


BATCH_LOGIN = "/api/cloud-spaces/batch-login"


def _table_row(name: str, **overrides) -> dict:
    return {"row_id": uuid4().hex, "account": name, "password": "fixture-password",
            "exit": "192.0.2.10:443:fixture-user:fixture-proxy-secret", **overrides}


def test_batch_table_validates_entire_submission_before_queueing(api, monkeypatch):
    from app import main

    queued = []
    monkeypatch.setattr(main, "queue_authorization_login", lambda **kw: queued.append(kw) or {"task_id": kw["task_id"]})
    client = api["client"]
    good = _table_row("good")
    bad = _table_row("bad", exit="bad-format")
    response = client.post(BATCH_LOGIN, json={"submission_id": uuid4().hex, "rows": [good, bad]})
    assert response.status_code == 200
    result = response.json()
    items = {item["row_id"]: item for item in result["items"]}
    assert result["queued"] == 0 and queued == []
    assert items[good["row_id"]]["status"] == "failed"
    assert items[bad["row_id"]]["field"] == "exit"


def test_batch_table_replays_receipt_without_duplicating_tasks(api, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from app import main

    entered, release = Event(), Event()
    queued = []

    def queue(**kw):
        queued.append(kw)
        entered.set()
        assert release.wait(5)
        return {"task_id": kw["task_id"]}

    monkeypatch.setattr(main, "queue_authorization_login", queue)
    monkeypatch.setattr(main, "schedule_auto_logins", lambda: asyncio.get_running_loop())
    client = api["client"]
    first, missing = _table_row("accepted"), _table_row("missing", workspace_id="ws_missing")
    payload = {"submission_id": uuid4().hex, "rows": [first, missing]}
    receipt = BATCH_LOGIN + "/submissions/" + payload["submission_id"]
    assert client.get(receipt).status_code == 404
    with ThreadPoolExecutor(max_workers=1) as executor:
        original = executor.submit(client.post, BATCH_LOGIN, json=payload)
        try:
            assert entered.wait(5)
            replay = client.post(BATCH_LOGIN, json=payload)
            assert replay.status_code == 200
            assert replay.json()["queued"] == 0
            assert [item["status"] for item in client.get(receipt).json()["items"]] == ["pending", "pending"]
        finally:
            release.set()
        result = original.result(timeout=5)
    assert result.status_code == 200
    assert [item["status"] for item in result.json()["items"]] == ["queued", "failed"]
    assert client.get(receipt).json() == result.json()
    assert client.post(BATCH_LOGIN, json=payload).json() == result.json()
    assert client.post(BATCH_LOGIN, json={**payload, "rows": [missing]}).status_code == 409
    assert [item["login"] for item in queued] == ["accepted"]
    assert queued[0]["persist_credentials"] is False
    for secret in (first["password"], first["exit"]):
        assert secret not in client.get(receipt).text
        assert secret not in api["db"]["db"].read_bytes().decode(errors="ignore")


def test_batch_table_recovers_a_receipt_interrupted_before_and_after_task_creation(api, monkeypatch):
    from app import main
    from app.db import create_authorization_task, init_db, recover_authorization_tasks

    path = api["db"]["db"]
    init_db(path)
    queued = []

    class SimulatedShutdown(BaseException):
        pass

    def queue(**kw):
        queued.append(kw["task_id"])
        create_authorization_task(path, kw["task_id"], kw["note"], "", auto_stage="queued")
        raise SimulatedShutdown

    monkeypatch.setattr(main, "queue_authorization_login", queue)
    client = api["client"]
    payload = {"submission_id": uuid4().hex, "rows": [_table_row("created"), _table_row("never-created")]}
    with pytest.raises(SimulatedShutdown):
        client.post(BATCH_LOGIN, json=payload)
    recover_authorization_tasks(path)
    cloudspace.recover_batch_submissions(path)
    response = client.get(BATCH_LOGIN + "/submissions/" + payload["submission_id"])
    items = response.json()["items"]
    assert [(item["status"], item.get("task_id")) for item in items] == [("queued", queued[0]), ("failed", None)]
    assert client.post(BATCH_LOGIN, json=payload).json() == response.json()
    assert len(queued) == 1


def test_batch_workspace_creation_is_independent_and_idempotent(api):
    client = api["client"]
    names = [f"Acceptance {i:02d}" for i in range(10)]
    payload = {"request_id": uuid4().hex, "names": names}
    result = client.post("/api/cloud-spaces/batch-create", json=payload)
    assert result.status_code == 201
    spaces = result.json()["workspaces"]
    assert [space["name"] for space in spaces] == names
    ids = {space["id"] for space in spaces}
    assert len(ids) == 10
    assert all(space["status"] == "stopped" for space in cloudspace.list_spaces(api["db"]["db"]))
    assert len({cloudspace.profile_dir(api["db"]["dir"], sid) for sid in ids}) == 10
    assert client.post("/api/cloud-spaces/batch-create", json=payload).json() == result.json()
    assert client.post("/api/cloud-spaces/batch-create", json={**payload, "names": ["Changed"]}).status_code == 409
    assert {space["id"] for space in cloudspace.list_spaces(api["db"]["db"])} == ids


@pytest.mark.parametrize("names", [["First", " "], ["Test", "test"], ["x" * 81]])
def test_batch_workspace_creation_rejects_invalid_input_without_writing(api, names):
    result = api["client"].post("/api/cloud-spaces/batch-create", json={"request_id": uuid4().hex, "names": names})
    assert result.status_code == 422
    assert cloudspace.list_spaces(api["db"]["db"]) == []


def test_batch_create_carries_workspace_proxy(api):
    client = api["client"]
    proxy = {"type": "external", "server": "http://gate.example:8080", "username": "u", "password": "p"}
    result = client.post("/api/cloud-spaces/batch-create",
                         json={"request_id": uuid4().hex, "names": ["Carry 01", "Carry 02"], "proxy": proxy})
    assert result.status_code == 201
    spaces = result.json()["workspaces"]
    assert [space["name"] for space in spaces] == ["Carry 01", "Carry 02"]
    stored = {space["id"]: space for space in cloudspace.list_spaces(api["db"]["db"])}
    for space in spaces:
        assert stored[space["id"]]["proxy"]["type"] == "external"
        assert stored[space["id"]]["proxy"]["server"] == "http://gate.example:8080"


def test_batch_create_rejects_bad_proxy_without_writing(api):
    result = api["client"].post("/api/cloud-spaces/batch-create",
                                json={"request_id": uuid4().hex, "names": ["Bad"], "proxy": {"type": "external", "server": "nope"}})
    assert result.status_code == 400
    assert cloudspace.list_spaces(api["db"]["db"]) == []
