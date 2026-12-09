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
        "type": "external",
        "server": "http://legacy.test:8080",
        "username": "u",
        "has_auth": True,
        "has_password": True,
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


def test_external_proxy_relay_persistence_password_retention_and_redaction(tmp_path, monkeypatch):
    saved = cloud_network.normalize_proxy({
        "type": "external",
        "server": "http://61.13.170.93:443",
        "username": "ext-user",
        "password": "ext-secret",
        "relay": {
            "server": "socks5h://172.18.0.10:1080",
            "username": "ops",
            "password": "relay-secret",
        },
    })
    assert saved == {
        "type": "external",
        "server": "http://61.13.170.93:443",
        "username": "ext-user",
        "password": "ext-secret",
        "relay": {
            "server": "socks5://172.18.0.10:1080",
            "username": "ops",
            "password": "relay-secret",
        },
    }

    # Editing without supplying passwords retains both main and relay passwords.
    retained = cloud_network.normalize_proxy({
        "type": "external",
        "server": "http://61.13.170.93:443",
        "username": "ext-user",
        "relay": {
            "server": "socks5://172.18.0.10:1080",
            "username": "ops",
        },
    }, saved)
    assert retained == saved

    # Changing relay server or username drops old relay password.
    changed_relay_user = cloud_network.normalize_proxy({
        "type": "external",
        "server": "http://61.13.170.93:443",
        "username": "ext-user",
        "relay": {
            "server": "socks5://172.18.0.10:1080",
            "username": "other-ops",
        },
    }, saved)
    assert "password" not in changed_relay_user["relay"]
    assert changed_relay_user["password"] == "ext-secret"

    # Clearing relay via None or empty server omits the relay key completely.
    cleared_none = cloud_network.normalize_proxy({
        "type": "external",
        "server": "http://61.13.170.93:443",
        "username": "ext-user",
        "relay": None,
    }, saved)
    assert "relay" not in cleared_none
    assert cleared_none["password"] == "ext-secret"

    cleared_empty = cloud_network.normalize_proxy({
        "type": "external",
        "server": "http://61.13.170.93:443",
        "username": "ext-user",
        "relay": {"server": "   "},
    }, saved)
    assert "relay" not in cleared_empty

    # Invalid relay payloads are rejected.
    for bad_relay in (
        "http://172.18.0.10:7890",
        {"server": "http://user:pass@172.18.0.10:7890"},
        {"server": "ftp://172.18.0.10:21"},
        {"server": "http://172.18.0.10:7890/path"},
    ):
        with pytest.raises(ValueError):
            cloud_network.normalize_proxy({
                "type": "external",
                "server": "http://61.13.170.93:443",
                "relay": bad_relay,
            })

    # public_workspace exposes server/username/has_auth/has_password and omits secrets.
    pub_with_relay = cloud_network.public_workspace({"id": "ws_1", "proxy": saved})["proxy"]
    assert pub_with_relay == {
        "type": "external",
        "server": "http://61.13.170.93:443",
        "username": "ext-user",
        "has_auth": True,
        "has_password": True,
        "relay": {
            "server": "socks5://172.18.0.10:1080",
            "username": "ops",
            "has_auth": True,
            "has_password": True,
        },
    }
    assert "ext-secret" not in json.dumps(pub_with_relay)
    assert "relay-secret" not in json.dumps(pub_with_relay)

    pub_without_relay = cloud_network.public_workspace({"id": "ws_2", "proxy": cleared_none})["proxy"]
    assert "relay" not in pub_without_relay
    assert pub_without_relay == {
        "type": "external",
        "server": "http://61.13.170.93:443",
        "username": "ext-user",
        "has_auth": True,
        "has_password": True,
    }

    # API roundtrip: create -> name-only PATCH preserves relay+secrets -> PATCH clearing relay.
    monkeypatch.setenv("OPS_CLOUD_USERNAME", "operator")
    monkeypatch.setenv("OPS_CLOUD_PASSWORD", "test-password")
    path = tmp_path / "ops.sqlite3"
    cloudspace.init_cloud_schema(path)
    monkeypatch.setattr(cloudspace_api, "_paths", lambda: (path, tmp_path))
    app = FastAPI()
    app.include_router(cloudspace_api.router)
    auth = ("operator", "test-password")
    with TestClient(app, base_url="https://testserver") as client:
        created = client.post("/api/cloud-spaces", auth=auth, json={
            "name": "Relayed",
            "proxy": {
                "type": "external",
                "server": "http://61.13.170.93:443",
                "username": "ext-user",
                "password": "ext-secret",
                "relay": {
                    "server": "http://172.18.0.10:7890",
                    "username": "ops",
                    "password": "relay-secret",
                },
            },
        })
        assert created.status_code == 201
        space_id = created.json()["id"]
        assert "ext-secret" not in created.text and "relay-secret" not in created.text
        assert created.json()["proxy"]["relay"] == {
            "server": "http://172.18.0.10:7890",
            "username": "ops",
            "has_auth": True,
            "has_password": True,
        }

        # Name-only PATCH leaves stored proxy and relay passwords intact.
        renamed = client.patch(f"/api/cloud-spaces/{space_id}", auth=auth, json={"name": "Relayed 2"})
        assert renamed.status_code == 200
        stored = cloudspace.get_space(path, space_id)["proxy"]
        assert stored["password"] == "ext-secret"
        assert stored["relay"]["password"] == "relay-secret"

        # PATCH clearing relay removes it while keeping external password.
        disabled = client.patch(f"/api/cloud-spaces/{space_id}", auth=auth, json={
            "proxy": {
                "type": "external",
                "server": "http://61.13.170.93:443",
                "username": "ext-user",
                "relay": None,
            },
        })
        assert disabled.status_code == 200
        assert "relay" not in disabled.json()["proxy"]
        stored_after = cloudspace.get_space(path, space_id)["proxy"]
        assert "relay" not in stored_after
        assert stored_after["password"] == "ext-secret"


def test_local_proxy_bridge_chains_http_and_socks5_relays():
    import base64
    import struct
    from app.proxy_bridge import LocalProxyBridge, _pipe, needs_local_bridge, parse_proxy_config

    async def run():
        # 1. Local echo target
        async def echo_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
            try:
                data = await reader.read(1024)
                writer.write(b"ECHO:" + data)
                await writer.drain()
            finally:
                writer.close()

        target_server = await asyncio.start_server(echo_handler, "127.0.0.1", 0)
        target_port = target_server.sockets[0].getsockname()[1]

        # 2. Local HTTP CONNECT external proxy (requires extuser:extpass)
        ext_seen = []

        async def http_proxy_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, expected_auth: str, log: list):
            up_w = None
            try:
                raw = await reader.readuntil(b"\r\n\r\n")
                lines = raw.decode("latin-1").split("\r\n")
                method, target, _ = lines[0].split()
                assert method == "CONNECT"
                auth_header = next((line.split(":", 1)[1].strip() for line in lines[1:] if line.lower().startswith("proxy-authorization:")), "")
                expected_header = "Basic " + base64.b64encode(expected_auth.encode()).decode("ascii")
                assert auth_header == expected_header
                host, _, port_s = target.rpartition(":")
                log.append((host, int(port_s), expected_auth))
                up_r, up_w = await asyncio.open_connection(host, int(port_s))
                writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                await writer.drain()
                await asyncio.gather(_pipe(reader, up_w), _pipe(up_r, writer))
            finally:
                if up_w is not None:
                    up_w.close()
                writer.close()

        ext_server = await asyncio.start_server(
            lambda r, w: http_proxy_handler(r, w, "extuser:extpass", ext_seen),
            "127.0.0.1", 0,
        )
        ext_port = ext_server.sockets[0].getsockname()[1]

        # 3a. HTTP CONNECT relay proxy (requires relayuser:relaypass)
        http_relay_seen = []
        http_relay_server = await asyncio.start_server(
            lambda r, w: http_proxy_handler(r, w, "relayuser:relaypass", http_relay_seen),
            "127.0.0.1", 0,
        )
        http_relay_port = http_relay_server.sockets[0].getsockname()[1]

        # 3b. SOCKS5 relay proxy (requires s5relay:s5pass)
        socks_relay_seen = []

        async def socks5_relay_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
            up_w = None
            try:
                ver, nmethods = await reader.readexactly(2)
                methods = await reader.readexactly(nmethods)
                assert ver == 5 and 2 in methods
                writer.write(b"\x05\x02")
                await writer.drain()
                _, ulen = await reader.readexactly(2)
                user = (await reader.readexactly(ulen)).decode()
                plen = (await reader.readexactly(1))[0]
                pwd = (await reader.readexactly(plen)).decode()
                assert (user, pwd) == ("s5relay", "s5pass")
                writer.write(b"\x01\x00")
                await writer.drain()
                head = await reader.readexactly(4)
                assert head[0] == 5 and head[1] == 1 and head[3] == 1
                ip_bytes = await reader.readexactly(4)
                port = struct.unpack("!H", await reader.readexactly(2))[0]
                host = ".".join(str(b) for b in ip_bytes)
                socks_relay_seen.append((host, port, f"{user}:{pwd}"))
                up_r, up_w = await asyncio.open_connection(host, port)
                writer.write(b"\x05\x00\x00\x01\x7f\x00\x00\x01\x00\x00")
                await writer.drain()
                await asyncio.gather(_pipe(reader, up_w), _pipe(up_r, writer))
            finally:
                if up_w is not None:
                    up_w.close()
                writer.close()

        socks_relay_server = await asyncio.start_server(socks5_relay_handler, "127.0.0.1", 0)
        socks_relay_port = socks_relay_server.sockets[0].getsockname()[1]

        ext_cfg = parse_proxy_config(f"http://127.0.0.1:{ext_port}", "extuser", "extpass")
        http_relay_cfg = parse_proxy_config(f"http://127.0.0.1:{http_relay_port}", "relayuser", "relaypass")
        socks_relay_cfg = parse_proxy_config(f"socks5://127.0.0.1:{socks_relay_port}", "s5relay", "s5pass")
        assert needs_local_bridge({**ext_cfg, "relay": http_relay_cfg}) is True

        async def probe_bridge(bridge: LocalProxyBridge, payload: bytes) -> bytes:
            await bridge.start()
            try:
                cr, cw = await asyncio.open_connection("127.0.0.1", bridge.port)
                cw.write(f"CONNECT 127.0.0.1:{target_port} HTTP/1.1\r\nHost: 127.0.0.1:{target_port}\r\n\r\n".encode())
                await cw.drain()
                resp = await cr.readuntil(b"\r\n\r\n")
                assert b"200 Connection Established" in resp
                cw.write(payload)
                await cw.drain()
                out = await cr.read(1024)
                cw.close()
                return out
            finally:
                await bridge.close()

        try:
            assert await probe_bridge(LocalProxyBridge(ext_cfg, relay=http_relay_cfg), b"via-http-relay") == b"ECHO:via-http-relay"
            assert await probe_bridge(LocalProxyBridge(ext_cfg, relay=socks_relay_cfg), b"via-socks5-relay") == b"ECHO:via-socks5-relay"
            assert http_relay_seen == [("127.0.0.1", ext_port, "relayuser:relaypass")]
            assert socks_relay_seen == [("127.0.0.1", ext_port, "s5relay:s5pass")]
            assert ext_seen == [
                ("127.0.0.1", target_port, "extuser:extpass"),
                ("127.0.0.1", target_port, "extuser:extpass"),
            ]
        finally:
            for srv in (target_server, ext_server, http_relay_server, socks_relay_server):
                srv.close()
                await srv.wait_closed()

    asyncio.run(run())


def test_start_space_with_external_relay_attaches_and_closes_bridge(tmp_path, monkeypatch):
    from urllib.parse import urlsplit

    path = tmp_path / "ops.sqlite3"
    cloudspace.init_cloud_schema(path)
    saved = cloud_network.normalize_proxy({
        "type": "external",
        "server": "http://61.13.170.93:443",
        "username": "ext",
        "password": "secret",
        "relay": {
            "server": "http://172.18.0.10:7890",
            "username": "ops",
            "password": "relay-secret",
        },
    })
    space = cloudspace.create_space(path, name="Relayed Space", proxy=saved)
    space_id = space["id"]
    fail = False
    seen_servers = []

    class Surface:
        def __init__(self):
            self.proxy = None

        async def open_session(self):
            assert self.proxy is not None
            assert self.proxy["server"].startswith("http://127.0.0.1:")
            seen_servers.append(self.proxy["server"])
            if fail:
                raise RuntimeError("boom")

        async def close(self):
            pass

    monkeypatch.setattr(cloudspace, "SURFACE_FACTORY", lambda **_: Surface())

    async def can_connect(server_url: str) -> bool:
        parsed = urlsplit(server_url)
        try:
            _, w = await asyncio.open_connection(parsed.hostname, parsed.port)
            w.close()
            await w.wait_closed()
            return True
        except OSError:
            return False

    async def run():
        nonlocal fail
        await cloudspace.start_space(path, tmp_path, space_id)
        assert space_id in cloudspace._PINNED_PROXIES
        first_server = seen_servers[-1]
        assert await can_connect(first_server) is True

        await cloudspace.stop_space(path, space_id)
        assert space_id not in cloudspace._PINNED_PROXIES
        assert await can_connect(first_server) is False

        fail = True
        with pytest.raises(RuntimeError):
            await cloudspace.start_space(path, tmp_path, space_id)
        assert space_id not in cloudspace.LIVE
        assert space_id not in cloudspace._PINNED_PROXIES
        assert await can_connect(seen_servers[-1]) is False

    asyncio.run(run())


def test_relayed_bridge_retries_a_raced_second_handshake(monkeypatch):
    """A relay that answers CONNECT before dialling makes the second hop race.

    The far proxy then answers 400.  The bridge must rebuild the chain once
    instead of surfacing that as a dead workspace.
    """
    from app.proxy_bridge import LocalProxyBridge, _pipe, parse_proxy_config
    from app import proxy_bridge

    monkeypatch.setattr(proxy_bridge, "_RELAY_SETTLE_SECONDS", 0.01)
    attempts = {"second_hop": 0}
    headers_seen: list[list[str]] = []

    async def run():
        async def echo_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
            try:
                data = await reader.read(1024)
                writer.write(b"ECHO:" + data)
                await writer.drain()
            finally:
                writer.close()

        target_server = await asyncio.start_server(echo_handler, "127.0.0.1", 0)
        target_port = target_server.sockets[0].getsockname()[1]

        async def ext_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
            up_w = None
            try:
                raw = await reader.readuntil(b"\r\n\r\n")
                headers_seen.append(raw.decode("latin-1").split("\r\n"))
                attempts["second_hop"] += 1
                if attempts["second_hop"] == 1:
                    writer.write(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n")
                    await writer.drain()
                    return
                up_r, up_w = await asyncio.open_connection("127.0.0.1", target_port)
                writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                await writer.drain()
                await asyncio.gather(_pipe(reader, up_w), _pipe(up_r, writer))
            finally:
                if up_w is not None:
                    up_w.close()
                writer.close()

        ext_server = await asyncio.start_server(ext_handler, "127.0.0.1", 0)
        ext_port = ext_server.sockets[0].getsockname()[1]

        async def relay_handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
            up_w = None
            try:
                await reader.readuntil(b"\r\n\r\n")
                up_r, up_w = await asyncio.open_connection("127.0.0.1", ext_port)
                writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                await writer.drain()
                await asyncio.gather(_pipe(reader, up_w), _pipe(up_r, writer))
            finally:
                if up_w is not None:
                    up_w.close()
                writer.close()

        relay_server = await asyncio.start_server(relay_handler, "127.0.0.1", 0)
        relay_port = relay_server.sockets[0].getsockname()[1]

        bridge = LocalProxyBridge(
            parse_proxy_config(f"http://127.0.0.1:{ext_port}", "extuser", "extpass"),
            relay=parse_proxy_config(f"http://127.0.0.1:{relay_port}", "relayuser", "relaypass"),
        )
        await bridge.start()
        try:
            cr, cw = await asyncio.open_connection("127.0.0.1", bridge.port)
            cw.write(f"CONNECT 127.0.0.1:{target_port} HTTP/1.1\r\nHost: 127.0.0.1:{target_port}\r\n\r\n".encode())
            await cw.drain()
            assert b"200 Connection Established" in await cr.readuntil(b"\r\n\r\n")
            cw.write(b"after-retry")
            await cw.drain()
            assert await cr.read(1024) == b"ECHO:after-retry"
            cw.close()
        finally:
            await bridge.close()
            for srv in (target_server, ext_server, relay_server):
                srv.close()
                await srv.wait_closed()

    asyncio.run(run())
    assert attempts["second_hop"] == 2
    assert not any(line.lower().startswith("proxy-connection") for line in headers_seen[0])
