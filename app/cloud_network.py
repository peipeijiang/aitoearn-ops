"""Parse workspace network settings and keep proxy credentials server-side."""
from __future__ import annotations

import asyncio
import ipaddress
import json
import os
import re
import time
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.cloud_proxy_routes import (
    BATCH_ID, PinnedRoute, ProxyRouteError, Route, get_route, listener_nodes, read_routes,
)
from app.config import settings
from app.proxy_bridge import parse_proxy_config


_TEST_URL = "https://www.tiktok.com/favicon.ico"
_PIN_PORT = re.compile(r"SG-Resi-(\d{1,2})")
_TEST_SLOTS = asyncio.Semaphore(4)


def _system_proxies() -> dict[str, Any]:
    data = json.loads(os.getenv("OPS_CLOUD_SYSTEM_PROXIES", "{}"))
    if not isinstance(data, dict):
        raise ValueError("System proxies must be an object keyed by ID")
    return data


def is_batch_route(ref: Any) -> bool:
    return isinstance(ref, str) and BATCH_ID.fullmatch(ref) is not None


def _legacy_proxies() -> dict[str, dict[str, Any]]:
    return {key: proxy for key, proxy in _system_proxies().items()
            if isinstance(proxy, dict) and proxy.get("server")}


def _catalog_rows() -> tuple[list[dict[str, Any]], dict[str, Route], str | None]:
    routes = {route.id: route for route in read_routes(settings.proxy_config_dir)}
    rows = [route.public(None) for route in routes.values()]
    warning = None
    try:
        for key, config in _legacy_proxies().items():
            try:
                _external(config)
            except ValueError:
                warning = "Some configured System Proxy entries are invalid. Ask an Ops administrator to check the configuration."
                continue
            if is_batch_route(key):
                warning = "Some configured System Proxy IDs use the reserved batch-login ID format. Ask an Ops administrator to rename them."
                continue
            rows.append({
                "id": key, "name": str(config.get("name") or key), "source": "legacy",
                "profile_id": "legacy", "profile_name": "Configured proxies", "delay_ms": None, "testable": True,
            })
    except ValueError:
        warning = "Configured System Proxy entries could not be read. Ask an Ops administrator to check the configuration."
    if not rows and warning is None:
        warning = "No System Proxy nodes are available. Check the batch-login proxy profile or use an external proxy."
    return rows, routes, warning


def _history_delay(proxy: Any) -> int | None:
    history = proxy.get("history") if isinstance(proxy, dict) else None
    latest = history[-1] if isinstance(history, list) and history else None
    value = latest.get("delay") if isinstance(latest, dict) else None
    return value if type(value) is int and value > 0 else None


async def _controller_delays(*, include_providers: bool) -> tuple[dict[str, Any], dict[str, Any]]:
    base = settings.proxy_controller_base
    if not base:
        return {}, {}

    async def read(client: httpx.AsyncClient, endpoint: str, field: str) -> dict[str, Any]:
        try:
            response = await client.get(f"{base}/{endpoint}")
            response.raise_for_status()
            data = response.json()
            value = data.get(field) if isinstance(data, dict) else None
            return value if isinstance(value, dict) else {}
        except (httpx.HTTPError, ValueError):
            return {}

    async with httpx.AsyncClient(timeout=2.5, trust_env=False) as client:
        if include_providers:
            proxies, providers = await asyncio.gather(
                read(client, "proxies", "proxies"), read(client, "providers/proxies", "providers"),
            )
            return proxies, providers
        return await read(client, "proxies", "proxies"), {}


async def system_proxy_catalog() -> dict[str, Any]:
    rows, routes, warning = await asyncio.to_thread(_catalog_rows)
    active = [route for route in routes.values() if route.active]
    proxies, providers = {}, {}
    if active:
        proxies, providers = await _controller_delays(include_providers=any(route.provider for route in active))
    profiles: dict[str, dict[str, Any]] = {}
    for row in rows:
        route = routes.get(row["id"])
        active_route = route is not None and route.active
        profiles.setdefault(row["profile_id"], {
            "id": row["profile_id"], "name": row["profile_name"], "active": active_route,
        })
        if active_route:
            if route.provider:
                provider = providers.get(route.provider)
                candidates = provider.get("proxies") if isinstance(provider, dict) else None
                if isinstance(candidates, list):
                    node = next((node for node in candidates
                                 if isinstance(node, dict) and node.get("name") == route.name), None)
                    row["delay_ms"] = _history_delay(node)
            else:
                row["delay_ms"] = _history_delay(proxies.get(route.name))
    ordered_profiles = sorted(profiles.values(), key=lambda profile: not profile["active"])
    return {"proxies": rows, "profiles": ordered_profiles, "warning": warning}


async def test_system_proxy(proxy_id: str) -> dict[str, Any]:
    async with _TEST_SLOTS:
        binding = None
        try:
            if is_batch_route(proxy_id):
                binding = PinnedRoute(await asyncio.to_thread(get_route, proxy_id))
                proxy = await binding.start()
            else:
                try:
                    proxy = browser_proxy({"type": "proxy", "id": proxy_id})
                except ValueError:
                    raise ProxyRouteError("proxy_unavailable", "This proxy is unavailable. Refresh System Proxy and select another one.", 404) from None
            started = time.monotonic()
            auth = (proxy.get("username", ""), proxy.get("password", ""))
            upstream = httpx.Proxy(proxy["server"], auth=auth if any(auth) else None)
            async with httpx.AsyncClient(proxy=upstream, trust_env=False, timeout=8) as client:
                async def probe() -> None:
                    async with client.stream("GET", _TEST_URL) as response:
                        # A 4xx from TikTok still proves the TLS tunnel is reachable.
                        if response.status_code == 407 or response.status_code >= 500:
                            raise ProxyRouteError(
                                "proxy_test_failed", "The proxy test did not succeed. Try again or select another node.",
                            )

                await asyncio.wait_for(probe(), timeout=10)
            return {"id": proxy_id, "delay_ms": max(1, round((time.monotonic() - started) * 1000))}
        except (httpx.HTTPError, ValueError, asyncio.TimeoutError):
            raise ProxyRouteError("proxy_test_failed", "Could not reach TikTok through this proxy. Check the node or select another one.") from None
        finally:
            if binding is not None:
                await binding.close()


def _endpoint(data: dict[str, Any], *, allow_socks5: bool = False) -> dict[str, str]:
    server = data.get("server")
    if not isinstance(server, str) or len(server) > 300:
        raise ValueError("Enter an HTTP proxy host and port")
    if "\\" in server or any(c.isspace() for c in server):
        raise ValueError("Enter an HTTP proxy host and port without embedded credentials")
    try:
        url = urlsplit(server if "://" in server else f"http://{server}")
        port = url.port
    except ValueError:
        raise ValueError("Enter an HTTP proxy host and port without embedded credentials") from None
    scheme = (url.scheme or "").lower()
    if allow_socks5 and scheme == "socks5h":
        scheme = "socks5"
    allowed_schemes = {"http", "https", "socks5"} if allow_socks5 else {"http"}
    if (scheme not in allowed_schemes or not url.hostname or not port
            or not (1 <= port <= 65535) or url.path not in ("", "/")
            or url.query or url.fragment or url.username is not None):
        raise ValueError("Enter an HTTP proxy host and port without embedded credentials")
    host_fmt = f"[{url.hostname}]" if ":" in url.hostname else url.hostname
    network = {"server": f"{scheme}://{host_fmt}:{port}"}
    for field in ("username", "password"):
        if value := data.get(field):
            if not isinstance(value, str) or len(value) > 300:
                raise ValueError("Invalid proxy credentials")
            network[field] = value
    return network


def _external(data: dict[str, Any]) -> dict[str, str]:
    return _endpoint(data, allow_socks5=False)


def has_external_relay(data: dict[str, Any] | None) -> bool:
    if not isinstance(data, dict):
        return False
    kind = data.get("type", "external" if data.get("server") else "none")
    relay = data.get("relay")
    return kind == "external" and isinstance(relay, dict) and bool(relay.get("server"))


def normalize_proxy(data: dict[str, Any] | None, previous: dict[str, Any] | None = None) -> dict[str, Any]:
    data = data or {}
    kind = data.get("type", "external" if data.get("server") else "none")
    if kind == "none":
        return {"type": "none"}
    if kind == "pinned":
        # A pinned listener is created by Ops when a batch login provisions this
        # workspace. Saving the dialog must not erase it, and naming its relay
        # explicitly lets an operator attach it back after switching away.
        previous = previous or {}
        if previous.get("type") == "pinned":
            return dict(previous)
        relay = data.get("relay")
        if isinstance(relay, dict):
            name = str(relay.get("name") or "").strip()
            server = str(relay.get("server") or "").strip()
            match = _PIN_PORT.fullmatch(name)
            if not server and match:
                server = "aitoearn-auth-proxy:" + str(7900 + int(match.group(1)))
            host, _, port = server.partition(":")
            if name.startswith("SG-Resi-") and host == "aitoearn-auth-proxy" and port.isdigit():
                entry: dict[str, Any] = {"type": "pinned", "server": server,
                                         "relay": {"name": name, "server": server}}
                user = os.environ.get("OPS_AUTH_PROXY_USERNAME")
                password = os.environ.get("OPS_AUTH_PROXY_PASSWORD")
                if user:
                    entry["username"] = user
                if password:
                    entry["password"] = password
                return entry
        raise ValueError("This fixed exit is created by Ops and cannot be chosen here")
    if kind == "proxy":
        ref = data.get("id")
        if not isinstance(ref, str):
            raise ValueError("This system proxy is unavailable")
        if is_batch_route(ref):
            try:
                route = get_route(ref)
            except ProxyRouteError as exc:
                raise ValueError(str(exc)) from None
            return {"type": "proxy", "id": ref, "name": route.name}
        config = _legacy_proxies().get(ref)
        if config is None:
            raise ValueError("This system proxy is unavailable")
        _external(config)
        return {"type": "proxy", "id": ref}
    if kind != "external":
        raise ValueError("Unknown network type")
    previous = previous or {}
    if previous.get("type", "external" if previous.get("server") else "none") != "external":
        previous = {}
    result = _external_settings(data, previous)
    prev_relay = previous.get("relay")
    relay = data.get("relay", prev_relay)
    if "relay" not in data and isinstance(prev_relay, dict) and prev_relay.get("server"):
        result["relay"] = prev_relay
    elif isinstance(relay, dict) and str(relay.get("server") or "").strip():
        result["relay"] = _external_settings(relay, prev_relay if isinstance(prev_relay, dict) else {})
    elif relay is not None and not isinstance(relay, dict):
        raise ValueError("Invalid relay proxy configuration")
    return {"type": "external", **result}


def _external_settings(data: dict[str, Any], previous: dict[str, Any]) -> dict[str, Any]:
    endpoint = _endpoint(data, allow_socks5=True)
    if endpoint["server"] == _safe_server(previous.get("server")):
        if "username" not in data and previous.get("username"):
            endpoint["username"] = previous["username"]
        if data.get("password") is None and endpoint.get("username") == previous.get("username"):
            if previous.get("password"):
                endpoint["password"] = previous["password"]
        if previous.get("name"):
            endpoint["name"] = previous["name"]
    return endpoint


def _safe_server(server: Any) -> str:
    raw = str(server or "").strip()
    host_port = _host_port(raw)
    if not host_port:
        return ""
    scheme = raw.partition("://")[0].lower() if "://" in raw else "http"
    if scheme == "socks5h":
        scheme = "socks5"
    return f"{scheme}://{host_port}" if re.fullmatch(r"[a-z][a-z0-9+.-]*", scheme) else ""


def _public_endpoint(data: dict[str, Any]) -> dict[str, Any]:
    return {
        "server": _safe_server(data.get("server")),
        "has_auth": bool(data.get("username") or data.get("password")),
        "has_password": bool(data.get("password")),
    }


def public_workspace(space: dict[str, Any]) -> dict[str, Any]:
    data = space.get("proxy") or {}
    kind = data.get("type", "external" if data.get("server") else "none")
    if kind == "proxy":
        ref = data.get("id")
        name = data.get("name") or ref
        if not is_batch_route(ref):
            try:
                config = _legacy_proxies().get(ref, {})
                name = str(config.get("name") or name)
            except ValueError:
                pass
        network: dict[str, Any] = {"type": kind, "id": ref, "name": name}
    elif kind == "pinned":
        network = {"type": "external", "managed": True, **_public_endpoint(data)}
    elif kind == "external":
        network = {"type": kind, **_public_endpoint(data)}
        relay = data.get("relay")
        if isinstance(relay, dict) and relay.get("server"):
            network["relay"] = _public_endpoint(relay)
    else:
        network = {"type": "none"}
    return {key: value for key, value in {**space, "proxy": network}.items() if key not in {"home_url", "archived_at", "egress"}}


def browser_proxy(data: dict[str, Any] | None) -> dict[str, Any] | None:
    if not data or data.get("type") == "none":
        return None
    if data.get("type") == "proxy":
        if is_batch_route(data.get("id")):
            raise ProxyRouteError("proxy_start_failed", "This System Proxy needs an isolated Cloud route.")
        config = _legacy_proxies().get(data.get("id"))
        if not isinstance(config, dict):
            raise ValueError("This system proxy is unavailable")
        return _external(config)
    # Rows from the original Ops API already contain Playwright proxy options.
    return {key: data[key] for key in ("server", "username", "password", "bypass") if key in data} or None


def _host_port(server: Any) -> str:
    """Render `host:port` without credentials, or an empty string."""
    raw = str(server or "").strip()
    if not raw:
        return ""
    try:
        parsed = urlsplit(raw if "://" in raw else f"http://{raw}")
        host = parsed.hostname
        port = parsed.port
    except ValueError:
        return ""
    if not host or not port:
        return ""
    host_fmt = f"[{host}]" if ":" in host else host
    return f"{host_fmt}:{port}"


def _node_endpoint(node: dict[str, Any]) -> str:
    host, port = node.get("server"), node.get("port")
    if not isinstance(host, str) or type(port) is not int or not (1 <= port <= 65535):
        return ""
    try:
        address = ipaddress.ip_address(host.strip("[]"))
        host = f"[{address}]" if address.version == 6 else str(address)
    except ValueError:
        if not re.fullmatch(r"[a-zA-Z0-9._-]+", host):
            return ""
    return _safe_server(f"{node.get('type', '')}://{host}:{port}")


def _pinned_nodes(data: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None] | None:
    server = _safe_server(data.get("server"))
    if server:
        listener = urlsplit(server)
        if listener.hostname == "aitoearn-auth-proxy" and listener.port is not None:
            return listener_nodes(settings.proxy_config_dir, listener.port)
    return None


def _system_endpoint(ref: Any) -> str:
    try:
        if is_batch_route(ref):
            route = get_route(ref)
            return _node_endpoint(route.nodes[0]) if route.nodes else ""
        return _safe_server((_legacy_proxies().get(ref) or {}).get("server"))
    except (ProxyRouteError, ValueError):
        return ""


def network_summary(proxy: dict[str, Any] | None, *, egress: dict[str, Any] | None = None) -> dict[str, Any]:
    data = proxy or {}
    kind = data.get("type", "external" if data.get("server") else "none")
    exit_node = data
    relay_node = data.get("relay") or {}
    if kind == "pinned":
        exit_node, relay_node = _pinned_nodes(data) or ({}, None)
        exit_server = _node_endpoint(exit_node)
        exit_label = exit_node.get("name") or "出口配置未知"
        relay_server = _node_endpoint(relay_node) if relay_node else ""
        if relay_server:
            relay_mode = "delegated"
        elif exit_node and exit_node.get("dialer-proxy") in (None, "", "DIRECT"):
            relay_mode = "none"
        else:
            relay_mode = "unknown"
    else:
        exit_server = _system_endpoint(data.get("id")) if kind == "proxy" else _safe_server(data.get("server"))
        exit_label = data.get("name") or _host_port(exit_server)
        relay_server = _safe_server(relay_node.get("server")) if has_external_relay(data) else ""
        relay_mode = "custom" if relay_server else "none"
    relay_label = (relay_node.get("name") or "自定义中转") if relay_server else {
        "unknown": "中转配置未知", "none": "未配置中转",
    }[relay_mode]
    exit_kind = {"none": "direct", "proxy": "system"}.get(kind, "external")
    summary = {
        "exit_kind": exit_kind,
        "exit_label": exit_label or ("系统代理" if kind == "proxy" else "未配置出口代理"),
        "relay": relay_label,
        "relay_mode": relay_mode,
    }
    if kind == "pinned" and not exit_server:
        summary["binding_status"] = "unresolved"
        saved_listener = _safe_server(data.get("server"))
        if saved_listener:
            summary["saved_listener"] = saved_listener
    if exit_server:
        summary.update(exit=_host_port(exit_server), exit_server=exit_server)
        if exit_kind == "external":
            summary["exit_has_auth"] = _public_endpoint(exit_node)["has_auth"]
    if relay_server:
        summary.update(relay_server=relay_server, relay_host=urlsplit(relay_server).hostname,
                       relay_has_auth=_public_endpoint(relay_node)["has_auth"])
    if egress and egress.get("ip"):
        try:
            summary["measured_egress"] = {"ip": str(ipaddress.ip_address(egress["ip"])), "at": str(egress.get("at") or "")}
        except ValueError:
            pass
    return summary


def resolve_proxy_node(name: str) -> dict[str, Any] | None:
    """Resolve a configured System Proxy ID or display name to a dialable endpoint."""
    ref = (name or "").strip()
    if not ref:
        return None
    try:
        configs = _legacy_proxies()
    except ValueError:
        return None
    for key, config in configs.items():
        if ref not in (key, str(config.get("name") or key)):
            continue
        try:
            return _as_proxy_config(str(config.get("server") or ""), str(config.get("username") or ""), str(config.get("password") or ""))
        except ValueError:
            return None
    return None


def _as_proxy_config(server: str, username: str = "", password: str = "") -> dict[str, Any]:
    parsed = parse_proxy_config(server, username, password)
    if parsed is None:
        raise ValueError("代理地址为空")
    return parsed
