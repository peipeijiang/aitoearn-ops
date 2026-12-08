from __future__ import annotations

import asyncio
import hashlib
import json
import os
import shutil
from contextlib import asynccontextmanager
from types import SimpleNamespace

import httpx
import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import cloud_browser, cloud_network, cloud_proxy_routes, cloudspace, cloudspace_api, proxy_profiles
from app.cloud_proxy_routes import PinnedRoute, ProxyRouteError


def _node(name, port=8080, **extra):
    return {"name": name, "type": "http", "server": "127.0.0.1", "port": port, **extra}


def _write(path, config):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(config, allow_unicode=True))


@pytest.fixture
def proxy_dir(tmp_path, monkeypatch):
    root = tmp_path / "batch"
    settings = SimpleNamespace(proxy_config_dir=root, proxy_controller_base="http://controller.test")
    for module in (cloud_network, cloud_proxy_routes):
        monkeypatch.setattr(module, "settings", settings)
    monkeypatch.delenv("OPS_CLOUD_SYSTEM_PROXIES", raising=False)
    return root


def test_catalog_groups_public_nodes_and_only_reads_controller(proxy_dir, monkeypatch):
    provider_url = "https://subscription.test/nodes?token=private"
    cache = hashlib.md5(provider_url.encode(), usedforsecurity=False).hexdigest()
    _write(proxy_dir / "proxies" / cache, {"proxies": [_node("Tokyo"), _node("Ignore")]})
    active = {
        "proxies": [_node("México", password="keep-this-server-side"), _node("DIRECT"),
                    _node("Dynamic", **{"dialer-proxy": "GLOBAL"})],
        "proxy-providers": {"remote": {"type": "http", "url": provider_url, "filter": "^Tokyo$",
                                       "override": {"additional-prefix": "JP "}}},
        "proxy-groups": [{"name": "GLOBAL", "type": "select", "proxies": ["DIRECT", "México"]}],
    }
    _write(proxy_dir / "config.yaml", active)
    _write(proxy_dir / "profiles" / "live.yaml", active)
    _write(proxy_dir / "profiles" / "saved.yaml", {"proxies": [_node("México"), _node("Other")]})
    (proxy_dir / "profiles_meta.json").write_text(json.dumps({
        "active_id": "live", "profiles": [{"id": "saved", "name": "Saved"}, {"id": "live", "name": "Live"}],
    }))
    monkeypatch.setenv("OPS_CLOUD_SYSTEM_PROXIES", json.dumps({
        "legacy": {"name": "Legacy", "server": "http://legacy.test:80", "username": "private-user"},
        "bad": {"server": "invalid"},
    }))
    calls = []
    original = httpx.AsyncClient

    def handle(request):
        calls.append((request.method, request.url.path))
        if request.url.path == "/proxies":
            return httpx.Response(200, json={"proxies": {"México": {"history": [{"delay": 71}]}}})
        return httpx.Response(200, json={"providers": {"remote": {
            "proxies": [{"name": "JP Tokyo", "history": [{"delay": 41}]}],
        }}})

    monkeypatch.setattr(cloud_network.httpx, "AsyncClient", lambda **kwargs: original(
        transport=httpx.MockTransport(handle), **kwargs,
    ))
    catalog = asyncio.run(cloud_network.system_proxy_catalog())
    assert catalog["profiles"] == [
        {"id": "live", "name": "Live", "active": True},
        {"id": "saved", "name": "Saved", "active": False},
        {"id": "legacy", "name": "Configured proxies", "active": False},
    ]
    rows = {(row["profile_id"], row["name"]): row for row in catalog["proxies"]}
    assert rows[("live", "México")]["delay_ms"] == 71
    assert rows[("live", "JP Tokyo")]["delay_ms"] == 41
    assert rows[("saved", "México")]["delay_ms"] is None
    assert rows[("saved", "México")]["id"] != rows[("live", "México")]["id"]
    assert rows[("legacy", "Legacy")]["testable"] is True
    assert len(rows) == 5
    assert set(calls) == {("GET", "/proxies"), ("GET", "/providers/proxies")}
    assert catalog["warning"]
    serialized = str(catalog)
    for private in ("keep-this-server-side", "token=private", "private-user", "legacy.test", "127.0.0.1"):
        assert private not in serialized


def test_route_ids_survive_bootstrap_and_switching_active_profile(proxy_dir):
    initial = {"proxies": [_node("Initial")]}
    _write(proxy_dir / "config.yaml", initial)
    [route] = cloud_proxy_routes.read_routes(proxy_dir)
    saved = cloud_network.normalize_proxy({"type": "proxy", "id": route.id, "server": "ignore", "password": "ignore"})
    assert saved == {"type": "proxy", "id": route.id, "name": "Initial"}
    assert cloud_network.public_workspace({"proxy": saved})["proxy"] == saved
    proxy_profiles.ensure_bootstrapped(proxy_dir)
    other = proxy_profiles.save_yaml_profile(proxy_dir, "Other", yaml.safe_dump({"proxies": [_node("Other")]}))
    proxy_profiles.render_runtime_config(proxy_dir, other["id"])
    assert cloud_proxy_routes.get_route(route.id).nodes == route.nodes
    assert cloud_proxy_routes.get_route(route.id).active is False
    (proxy_dir / "profiles" / f"{route.profile_id}.yaml").unlink()
    with pytest.raises(ProxyRouteError, match="Refresh System Proxy") as err:
        cloud_proxy_routes.get_route(route.id)
    assert (err.value.status_code, err.value.code) == (404, "proxy_unavailable")
    assert cloud_network.public_workspace({"proxy": saved})["proxy"] == saved


def test_existing_direct_external_and_configured_proxy_formats(monkeypatch):
    configured = {"name": "Legacy", "server": "legacy.test:8080", "username": "u", "password": "p"}
    monkeypatch.setenv("OPS_CLOUD_SYSTEM_PROXIES", json.dumps({"legacy": configured}))
    assert cloud_network.browser_proxy(cloud_network.normalize_proxy({"type": "none"})) is None
    external = cloud_network.normalize_proxy({"server": "legacy.test:8080", "username": "u", "password": "secret"})
    assert cloud_network.normalize_proxy({"server": "legacy.test:8080", "username": "u"}, external) == external
    assert cloud_network.public_workspace({"proxy": external})["proxy"] == {
        "type": "external", "server": "http://legacy.test:8080", "has_auth": True,
    }
    assert cloud_network.browser_proxy({"server": "socks5://old.test:8080", "bypass": ".example"}) == {
        "server": "socks5://old.test:8080", "bypass": ".example",
    }
    legacy = cloud_network.normalize_proxy({"type": "proxy", "id": "legacy"})
    assert cloud_network.browser_proxy(legacy) == {"server": "http://legacy.test:8080", "username": "u", "password": "p"}
    assert cloud_network.public_workspace({"proxy": legacy})["proxy"]["name"] == "Legacy"


def test_probe_uses_pinned_egress_and_returns_safe_failure(proxy_dir, monkeypatch):
    _write(proxy_dir / "config.yaml", {"proxies": [_node("Test")]})
    [route] = cloud_proxy_routes.read_routes(proxy_dir)
    events = []
    status = 200

    class Binding:
        def __init__(self, selected):
            assert selected == route

        async def start(self):
            events.append("start")
            return {"server": "http://127.0.0.1:54321", "username": "test", "password": "hidden"}

        async def close(self):
            events.append("close")

    class Client:
        def __init__(self, *, proxy, trust_env, timeout):
            assert proxy.url.port == 54321
            assert proxy.auth == ("test", "hidden")
            assert trust_env is False

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            pass

        @asynccontextmanager
        async def stream(self, method, target):
            assert (method, target) == ("GET", "https://www.tiktok.com/favicon.ico")
            yield httpx.Response(status)

    monkeypatch.setattr(cloud_network, "PinnedRoute", Binding)
    monkeypatch.setattr(cloud_network.httpx, "AsyncClient", Client)
    result = asyncio.run(cloud_network.test_system_proxy(route.id))
    assert result["id"] == route.id and result["delay_ms"] >= 1
    status = 407
    with pytest.raises(ProxyRouteError) as failure:
        asyncio.run(cloud_network.test_system_proxy(route.id))
    assert failure.value.code == "proxy_test_failed"
    assert "hidden" not in str(failure.value)
    assert events == ["start", "close", "start", "close"]


def test_proxy_api_lists_saves_and_reports_unavailable_nodes(proxy_dir, tmp_path, monkeypatch):
    monkeypatch.setenv("OPS_CLOUD_USERNAME", "operator")
    monkeypatch.setenv("OPS_CLOUD_PASSWORD", "test-password")
    monkeypatch.setattr(cloud_network.settings, "proxy_controller_base", "")
    path = tmp_path / "ops.sqlite3"
    cloudspace.init_cloud_schema(path)
    monkeypatch.setattr(cloudspace_api, "_paths", lambda: (path, tmp_path))
    config_path = proxy_dir / "config.yaml"
    _write(config_path, {"proxies": [_node("Pinned", password="private")]})
    app = FastAPI()
    app.include_router(cloudspace_api.router)
    base = "/api/cloud-spaces"
    with TestClient(app, base_url="https://testserver") as client:
        auth = ("operator", "test-password")
        catalog = client.get(f"{base}/proxies", auth=auth)
        assert catalog.status_code == 200 and "private" not in catalog.text
        assert catalog.headers["cache-control"] == "no-store"
        [node] = catalog.json()["proxies"]
        created = client.post(base, auth=auth, json={"name": "Pinned", "proxy": {"type": "proxy", "id": node["id"]}})
        assert created.status_code == 201
        assert created.json()["proxy"] == {"type": "proxy", "id": node["id"], "name": "Pinned"}
        _write(config_path, {"proxies": [_node("Replacement")]})
        test = client.post(f"{base}/proxies/{node['id']}/test", auth=auth)
        start = client.post(f"{base}/{created.json()['id']}/start", auth=auth)
        for response in (test, start):
            assert response.status_code == 404
            assert response.json()["detail"]["code"] == "proxy_unavailable"


def test_start_failure_and_stop_release_the_route(proxy_dir, tmp_path, monkeypatch):
    _write(proxy_dir / "config.yaml", {"proxies": [_node("Test")]})
    [route] = cloud_proxy_routes.read_routes(proxy_dir)
    path = tmp_path / "ops.sqlite3"
    cloudspace.init_cloud_schema(path)
    saved = cloud_network.normalize_proxy({"type": "proxy", "id": route.id})
    space = cloudspace.create_space(path, name="Test", proxy=saved)
    space_id = space["id"]
    events = []
    fail = False

    class Binding:
        def __init__(self, selected):
            assert selected == route

        async def start(self):
            events.append("bind")
            return {"server": "http://127.0.0.1:54321"}

        async def close(self):
            events.append("unbind")

    class Surface:
        async def open_session(self):
            assert self.proxy["server"] == "http://127.0.0.1:54321"
            events.append("open")
            if fail:
                raise ValueError("private browser error")

        async def close(self):
            events.append("close")

    monkeypatch.setattr(cloud_browser, "PinnedRoute", Binding)
    monkeypatch.setattr(cloudspace, "SURFACE_FACTORY", lambda **_: Surface())

    async def run():
        nonlocal fail
        await cloudspace.start_space(path, tmp_path, space_id)
        assert (await cloudspace.start_space(path, tmp_path, space_id))["reused"]
        await cloudspace.stop_space(path, space_id)
        fail = True
        with pytest.raises(ProxyRouteError) as error:
            await cloudspace.start_space(path, tmp_path, space_id)
        assert error.value.code == "proxy_browser_failed"
        assert "private browser error" not in cloudspace.get_space(path, space_id)["last_error"]
        assert space_id not in cloudspace.LIVE
        assert space_id not in cloudspace._PINNED_PROXIES

    asyncio.run(run())
    assert events == ["bind", "open", "close", "unbind"] * 2


@pytest.mark.skipif(not shutil.which(os.getenv("OPS_CLOUD_MIHOMO_BIN", "mihomo")), reason="Mihomo unavailable locally")
def test_two_real_routes_remain_independent_when_shared_config_changes(proxy_dir):
    async def run():
        seen = []

        async def upstream(reader, writer, label):
            try:
                head = await reader.readuntil(b"\r\n\r\n")
                assert head.startswith(b"CONNECT fixture.test:80 ")
                seen.append(label)
                writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                await writer.drain()
                await reader.readuntil(b"\r\n\r\n")
                writer.write(f"HTTP/1.1 200 OK\r\nContent-Length: 1\r\nConnection: close\r\n\r\n{label}".encode())
                await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        a = await asyncio.start_server(lambda r, w: upstream(r, w, "A"), "127.0.0.1", 0)
        b = await asyncio.start_server(lambda r, w: upstream(r, w, "B"), "127.0.0.1", 0)
        async with a, b:
            config_path = proxy_dir / "config.yaml"
            _write(config_path, {"mode": "direct", "proxies": [
                _node("México", a.sockets[0].getsockname()[1]), _node("Tokyo", b.sockets[0].getsockname()[1]),
            ]})
            left, right = [PinnedRoute(route) for route in cloud_proxy_routes.read_routes(proxy_dir)]
            try:
                options = await asyncio.gather(left.start(), right.start())
                assert len({option["server"] for option in options}) == 2
                _write(config_path, {"mode": "global", "proxies": [_node("New selection")]})
                original = config_path.read_bytes()

                async def request(option):
                    proxy = httpx.Proxy(option["server"], auth=(option["username"], option["password"]))
                    async with httpx.AsyncClient(proxy=proxy, trust_env=False, timeout=2) as client:
                        return (await client.get("http://fixture.test/test")).text

                assert await asyncio.gather(*(request(option) for option in options)) == ["A", "B"]
                async with httpx.AsyncClient(proxy=options[0]["server"], trust_env=False, timeout=2) as client:
                    assert (await client.get("http://fixture.test/test")).status_code == 407
                assert sorted(seen) == ["A", "B"]
                assert config_path.read_bytes() == original
            finally:
                await asyncio.gather(left.close(), right.close())

    asyncio.run(run())
