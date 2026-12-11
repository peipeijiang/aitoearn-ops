from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from app import cloud_browser, cloud_container, cloudspace, cloudspace_api
from app.config import settings


class FakeSurface:
    def __init__(self, profile, *, on_open=None, on_close=None):
        self.profile = profile
        self.on_open = on_open
        self.on_close = on_close
        self.closed = False
        self.page = None

    async def open_session(self):
        if self.on_open:
            await self.on_open()
        self.profile.mkdir(parents=True, exist_ok=True)

    async def close(self):
        if self.on_close:
            await self.on_close()
        self.closed = True


@pytest.fixture
def cloud(tmp_path, monkeypatch):
    db = tmp_path / "ops.sqlite3"
    remember_egress = cloudspace._remember_egress
    cloudspace.init_cloud_schema(db)
    monkeypatch.setattr(cloudspace_api, "_paths", lambda: (db, tmp_path))
    monkeypatch.setattr(cloud_container, "enabled", lambda: False)
    monkeypatch.setattr("app.cloud_network.settings", replace(settings, proxy_config_dir=tmp_path))

    async def no_probe(*args, **kwargs):
        return None

    monkeypatch.setattr(cloudspace, "_remember_egress", no_probe)
    monkeypatch.setattr(cloudspace_api, "_country_of", no_probe)
    monkeypatch.setattr(cloud_browser, "attach_pinned_proxy", no_probe)
    monkeypatch.setenv("OPS_CLOUD_USERNAME", "synthetic-operator")
    monkeypatch.setenv("OPS_CLOUD_PASSWORD", "synthetic-password")
    app = FastAPI()
    app.include_router(cloudspace_api.router)
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://testserver",
                               auth=("synthetic-operator", "synthetic-password"))
    return SimpleNamespace(db=db, data=tmp_path, client=client, remember_egress=remember_egress)


def path(space):
    return f"/api/cloud-spaces/{space['id']}"


async def launch(client, space, action, request_id, **changes):
    return await client.post(path(space) + "/launch", json={"action": action, "request_id": request_id, "changes": changes})


@pytest.mark.parametrize("scheme,duration", [("http", None), ("socks5", 300), ("http", 21600)])
def test_launch_keeps_stored_proxy_and_sets_expiry_when_ready(cloud, monkeypatch, scheme, duration):
    before = datetime(2026, 12, 10, 0, 0, tzinfo=timezone.utc)
    ready = before + timedelta(minutes=3)
    now = before

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    monkeypatch.setattr(cloud_browser, "datetime", Clock)
    proxy = {
        "type": "external", "server": f"{scheme}://exit.example:1080", "username": "stored-exit-user",
        "password": "stored-exit-password", "relay": {"server": "socks5://relay.example:8080",
        "username": "stored-relay-user", "password": "stored-relay-password"},
    }
    space = cloudspace.create_space(cloud.db, name="Synthetic workspace", proxy=proxy)
    opening = asyncio.Event()
    finish_open = asyncio.Event()

    async def wait_for_open():
        opening.set()
        await finish_open.wait()

    def surface_factory(space, data_dir):
        assert space["proxy"] == proxy
        return FakeSurface(cloudspace.profile_dir(data_dir, space["id"]), on_open=wait_for_open)

    monkeypatch.setattr(cloudspace, "SURFACE_FACTORY", surface_factory)

    async def scenario():
        nonlocal now
        async with cloud.client as client:
            for invalid in (299, 305, 21660, 300.5, "300", None):
                response = await launch(client, space, "start", "invalid", timeout_seconds=invalid)
                assert response.status_code in (400, 422)
            assert cloudspace.get_space(cloud.db, space["id"])["status"] == "stopped"
            changes = {"timeout_seconds": duration} if duration else {}
            startup = asyncio.create_task(launch(client, space, "start", "initial", **changes))
            try:
                await opening.wait()
                starting = (await client.get(path(space))).json()
                assert starting["status"] == "starting"
                assert starting["expires_at"] is None
                assert starting["timeout_seconds"] == (duration or 3600)
                now = ready
                finish_open.set()
                response = await startup
                assert response.status_code == 200, response.text
                expiration = (ready + timedelta(seconds=duration or 3600)).isoformat()
                assert response.json()["expires_at"] == expiration
                now += timedelta(seconds=20)
                detail = (await client.get(path(space))).json()
                listing = (await client.get("/api/cloud-spaces")).json()["spaces"][0]
                session = (await client.get(path(space) + "/session")).json()
                assert detail == listing
                assert detail["expires_at"] == session["expires_at"] == expiration
                assert "stored-" not in str(detail)
                assert cloudspace.get_space(cloud.db, space["id"])["proxy"] == proxy
            finally:
                finish_open.set()
                await startup
                await cloudspace.stop_space(cloud.db, space["id"])

    asyncio.run(asyncio.wait_for(scenario(), timeout=5))


def test_restart_waits_for_start_and_stops_before_saving_with_idempotent_replay(cloud, monkeypatch):
    space = cloudspace.create_space(cloud.db, name="Synthetic workspace")
    first_opening, finish_first_open, first_closing, finish_first_close = (asyncio.Event() for _ in range(4))
    surfaces = []

    async def first_open():
        first_opening.set()
        await finish_first_open.wait()

    async def first_close():
        first_closing.set()
        assert cloudspace.get_space(cloud.db, space["id"])["timeout_seconds"] == 3600
        await finish_first_close.wait()

    def surface_factory(space, data_dir):
        profile = cloudspace.profile_dir(data_dir, space["id"])
        if surfaces:
            assert surfaces[0].closed
            assert space["timeout_seconds"] == 1800
            assert cloudspace.get_space(cloud.db, space["id"])["timeout_seconds"] == 1800
            assert (profile / "synthetic-profile").read_text() == "saved"
            surface = FakeSurface(profile)
        else:
            surface = FakeSurface(profile, on_open=first_open, on_close=first_close)
            profile.mkdir(parents=True)
            (profile / "synthetic-profile").write_text("saved")
        surfaces.append(surface)
        return surface

    monkeypatch.setattr(cloudspace, "SURFACE_FACTORY", surface_factory)

    async def scenario():
        async with cloud.client as client:
            initial = asyncio.create_task(launch(client, space, "start", "initial"))
            await first_opening.wait()
            queued = asyncio.create_task(launch(client, space, "restart", "restart", timeout_seconds=1800))
            await asyncio.sleep(0)
            assert not queued.done()
            assert len(surfaces) == 1
            finish_first_open.set()
            assert (await initial).status_code == 200
            await first_closing.wait()
            duplicate = asyncio.create_task(launch(client, space, "restart", "restart", timeout_seconds=1800))
            conflicting = await launch(client, space, "restart", "restart", timeout_seconds=1200)
            assert conflicting.status_code == 409
            assert not duplicate.done()
            waiter = asyncio.create_task(client.patch(path(space), json={"name": "Late edit"}))
            await asyncio.sleep(0)
            assert not waiter.done()
            finish_first_close.set()
            result, replay = await asyncio.gather(queued, duplicate)
            assert result.status_code == replay.status_code == 200
            assert result.json() == replay.json()
            assert (await waiter).status_code == 409
            assert (await launch(client, space, "restart", "restart", timeout_seconds=1800)).json() == result.json()
            assert len(surfaces) == 2
            assert not surfaces[1].closed
            await cloudspace.stop_space(cloud.db, space["id"])

    asyncio.run(asyncio.wait_for(scenario(), timeout=5))


def test_disconnected_restart_request_can_replay_without_restarting_again(cloud, monkeypatch):
    space = cloudspace.create_space(cloud.db, name="Synthetic workspace")
    replacing, ready = asyncio.Event(), asyncio.Event()
    surfaces = []

    async def wait_until_ready():
        replacing.set()
        await ready.wait()

    def surface_factory(space, data_dir):
        profile = cloudspace.profile_dir(data_dir, space["id"])
        surface = FakeSurface(profile, on_open=wait_until_ready if surfaces else None)
        surfaces.append(surface)
        return surface

    monkeypatch.setattr(cloudspace, "SURFACE_FACTORY", surface_factory)

    async def scenario():
        async with cloud.client as client:
            assert (await launch(client, space, "start", "initial")).status_code == 200
            first = asyncio.create_task(launch(client, space, "restart", "retry-id", timeout_seconds=1800))
            try:
                await replacing.wait()
                first.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await first
                assert (await client.get(path(space))).json()["status"] == "starting"
                replay = asyncio.create_task(launch(client, space, "restart", "retry-id", timeout_seconds=1800))
                ready.set()
                result = await replay
                assert result.status_code == 200, result.text
                assert len(surfaces) == 2
                assert surfaces[0].closed and not surfaces[1].closed
                assert result.json()["expires_at"] == (await client.get(path(space))).json()["expires_at"]
            finally:
                ready.set()
                await cloudspace.stop_space(cloud.db, space["id"])

    asyncio.run(asyncio.wait_for(scenario(), timeout=5))


def test_rejects_invalid_restart_then_retries_stop_failure_without_writing(cloud, monkeypatch):
    space = cloudspace.create_space(cloud.db, name="Synthetic workspace")
    close_attempts = 0
    surfaces = []

    async def fail_once():
        nonlocal close_attempts
        close_attempts += 1
        if close_attempts == 1:
            raise RuntimeError("synthetic-stop-secret")

    def surface_factory(space, data_dir):
        profile = cloudspace.profile_dir(data_dir, space["id"])
        surface = FakeSurface(profile, on_close=fail_once if not surfaces else None)
        surfaces.append(surface)
        return surface

    monkeypatch.setattr(cloudspace, "SURFACE_FACTORY", surface_factory)

    async def scenario():
        async with cloud.client as client:
            assert (await launch(client, space, "start", "initial")).status_code == 200
            invalid = await launch(client, space, "restart", "restart", timeout_seconds=301)
            assert invalid.status_code == 400
            assert close_attempts == 0
            malformed = await client.post(path(space) + "/launch", json={
                "action": "restart", "request_id": "x" * 65,
                "changes": {"proxy": {"password": "synthetic-validation-secret"}},
            })
            assert malformed.status_code == 422
            assert "synthetic-validation-secret" not in malformed.text
            failed = await launch(client, space, "restart", "restart", timeout_seconds=1800)
            assert failed.status_code == 502
            assert "synthetic-stop-secret" not in failed.text
            actual = (await client.get(path(space))).json()
            assert actual["status"] == "failed"
            assert actual["timeout_seconds"] == 3600
            assert actual["expires_at"] is None
            assert len(surfaces) == 1
            retry = await launch(client, space, "restart", "restart", timeout_seconds=1800)
            assert retry.status_code == 200, retry.text
            assert len(surfaces) == close_attempts == 2
            await cloudspace.stop_space(cloud.db, space["id"])

    asyncio.run(asyncio.wait_for(scenario(), timeout=5))


def test_late_execution_finalizer_expiry_and_egress_cannot_touch_replacement(cloud, monkeypatch):
    space = cloudspace.create_space(cloud.db, name="Synthetic workspace")
    space_id = space["id"]
    surfaces, expiry_stops = [], []
    opened = cloud_browser.opened
    driving, read_old_ip, finish_old_probe, closing, finish_close = (asyncio.Event() for _ in range(5))

    async def close_original():
        closing.set()
        await finish_close.wait()

    def capture_expiry(space, surface, stop, **kwargs):
        expiry_stops.append(stop)
        return opened(space, surface, stop, **kwargs)

    async def drive(*args, **kwargs):
        driving.set()
        await asyncio.Future()

    class OldPage:
        async def evaluate(self, script):
            read_old_ip.set()
            await finish_old_probe.wait()
            return "192.0.2.9"

    def surface_factory(space, data_dir):
        surface = FakeSurface(cloudspace.profile_dir(data_dir, space_id), on_close=close_original if not surfaces else None)
        if not surfaces:
            surface.page = OldPage()
        surfaces.append(surface)
        return surface

    monkeypatch.setattr(cloud_browser, "opened", capture_expiry)
    monkeypatch.setattr(cloudspace.cloud_execution, "drive", drive)
    monkeypatch.setattr(cloudspace, "SURFACE_FACTORY", surface_factory)

    async def scenario():
        async with cloud.client as client:
            execution = cloudspace.create_execution(cloud.db, space_id=space_id, script_id="tiktok-web-warmup", params={})
            cloudspace.launch_execution(cloud.db, cloud.data, execution["id"])
            await driving.wait()
            probe = asyncio.create_task(cloud.remember_egress(cloud.db, space_id, surfaces[0], delay=0))
            await read_old_ip.wait()
            restart = asyncio.create_task(launch(client, space, "restart", "replace", timeout_seconds=1800))
            await closing.wait()
            stale_expiry = asyncio.create_task(expiry_stops[0]())
            await asyncio.sleep(0)
            assert not stale_expiry.done()
            finish_close.set()
            result = await restart
            assert result.status_code == 200, result.text
            assert (await stale_expiry)["status"] == "unchanged"
            assert cloudspace.get_execution(cloud.db, execution["id"])["status"] == "stopped"
            cloudspace.record_egress(cloud.db, space_id, "198.51.100.11")
            finish_old_probe.set()
            await probe
            actual = (await client.get(path(space))).json()
            assert actual["status"] == "running"
            assert actual["network"]["measured_egress"]["ip"] == "198.51.100.11"
            assert len(surfaces) == 2 and surfaces[0].closed and not surfaces[1].closed
            await cloudspace.stop_space(cloud.db, space_id)

    asyncio.run(asyncio.wait_for(scenario(), timeout=5))


def test_current_proxy_wins_over_historical_pin_and_clears_old_measurement(cloud):
    pin = {"type": "pinned", "server": "http://bridge.example:7901", "username": "stored-pin-user",
           "password": "stored-pin-secret", "relay": {"name": "Synthetic historical binding"}}
    space = cloudspace.create_space(cloud.db, name="Synthetic workspace", proxy=pin)
    cloudspace.record_egress(cloud.db, space["id"], "192.0.2.9")

    async def scenario():
        async with cloud.client as client:
            original = (await client.get(path(space))).json()
            assert original["proxy"]["type"] == "external"
            assert original["proxy"]["managed"] is True
            assert original["network"]["relay"] == "中转配置未知"
            assert original["network"]["measured_egress"]["ip"] == "192.0.2.9"
            patched = await client.patch(path(space), json={"proxy": {
                "type": "external", "server": "socks5://exit.example:1080", "username": "stored-new-user",
                "password": "stored-new-secret", "relay": {"server": "http://relay.example:8080",
                "username": "stored-relay-user", "password": "stored-relay-secret"},
            }})
            assert patched.status_code == 200, patched.text
            actual = patched.json()
            assert actual["pin"] == original["pin"] == {"type": "pinned", "relay": {"name": "Synthetic historical binding"}}
            assert actual["network"]["exit_server"] == "socks5://exit.example:1080"
            assert actual["network"]["relay_server"] == "http://relay.example:8080"
            assert "measured_egress" not in actual["network"]
            assert "stored-" not in patched.text
            patched = await client.patch(path(space), json={"proxy": {
                "type": "external", "server": "http://replacement.example:8081",
            }})
            assert patched.status_code == 200, patched.text
            current = cloudspace.get_space(cloud.db, space["id"])["proxy"]
            assert current["relay"]["password"] == "stored-relay-secret"
            assert "password" not in current

    asyncio.run(asyncio.wait_for(scenario(), timeout=5))


@pytest.mark.parametrize("dialer,relay_mode", [("Synthetic relay", "delegated"), ("DIRECT", "none"), ("GLOBAL", "unknown")])
def test_legacy_pin_uses_active_listener_and_dialer_config(cloud, dialer, relay_mode):
    (cloud.data / "config.yaml").write_text(f"""
proxies:
  - name: Resolved exit
    type: http
    server: current-exit.example
    port: 4380
    username: stored-delegated-user
    password: stored-delegated-secret
    dialer-proxy: '{dialer}'
  - name: Synthetic relay
    type: socks5
    server: relay.example
    port: 1080
    username: stored-relay-user
    password: stored-relay-secret
listeners:
  - name: saved-listener
    type: http
    port: 7901
    proxy: Resolved exit
""")
    space = cloudspace.create_space(cloud.db, name="Synthetic workspace", proxy={
        "type": "pinned", "server": "http://aitoearn-auth-proxy:7901",
        "relay": {"name": "Historical name", "server": "http://stale-listener.example:7901"},
    })
    cloudspace.record_egress(cloud.db, space["id"], "192.0.2.10")

    async def scenario():
        async with cloud.client as client:
            response = await client.get(path(space))
            assert response.status_code == 200
            assert "stored-" not in response.text
            data = response.json()
            assert data["proxy"]["type"] == "external"
            assert data["proxy"]["server"] == "http://aitoearn-auth-proxy:7901"
            assert data["pin"]["relay"]["name"] == "Historical name"
            net = data["network"]
            assert net["exit_label"] == "Resolved exit"
            assert net["exit_server"] == "http://current-exit.example:4380"
            assert net["exit_has_auth"] is True
            assert net["measured_egress"]["ip"] == "192.0.2.10"
            assert net["relay_mode"] == relay_mode
            if relay_mode == "delegated":
                assert net["relay"] == "Synthetic relay"
                assert net["relay_server"] == "socks5://relay.example:1080"
                assert net["relay_has_auth"] is True
            else:
                assert "relay_server" not in net
                assert "relay_has_auth" not in net
                assert net["relay"] == ("未配置中转" if relay_mode == "none" else "中转配置未知")

            changed = await client.patch(path(space), json={"timeout_seconds": 1800})
            assert changed.status_code == 200
            reloaded = (await client.get(path(space))).json()
            assert reloaded["timeout_seconds"] == 1800
            assert reloaded["network"] == net
            assert reloaded["proxy"] == data["proxy"]

    asyncio.run(asyncio.wait_for(scenario(), timeout=5))
