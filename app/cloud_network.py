"""Parse workspace network settings and keep proxy credentials server-side."""
from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.cloud_proxy_routes import BATCH_ID, PinnedRoute, ProxyRouteError, Route, get_route, read_routes
from app.config import settings


_TEST_URL = "https://www.tiktok.com/favicon.ico"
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


def _external(data: dict[str, Any]) -> dict[str, str]:
    server = data.get("server")
    if not isinstance(server, str) or len(server) > 300:
        raise ValueError("Enter an HTTP proxy host and port")
    url = urlsplit(server if "://" in server else f"http://{server}")
    if (url.scheme != "http" or not url.hostname or not url.port or url.path not in ("", "/")
            or url.query or url.fragment or url.username is not None or "\\" in server
            or any(c.isspace() for c in server)):
        raise ValueError("Enter an HTTP proxy host and port without embedded credentials")
    network = {"server": f"http://{url.netloc}"}
    for field in ("username", "password"):
        if value := data.get(field):
            if not isinstance(value, str) or len(value) > 300:
                raise ValueError("Invalid proxy credentials")
            network[field] = value
    return network


def normalize_proxy(data: dict[str, Any] | None, previous: dict[str, Any] | None = None) -> dict[str, Any]:
    data = data or {}
    kind = data.get("type", "external" if data.get("server") else "none")
    if kind == "none":
        return {"type": "none"}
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
    result = _external(data)
    previous = previous or {}
    if result["server"] == previous.get("server") and data.get("password") is None:
        if result.get("username") == previous.get("username") and previous.get("password"):
            result["password"] = previous["password"]
    return {"type": "external", **result}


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
        network = {"type": kind, "id": ref, "name": name}
    elif kind == "external":
        try:
            server = urlsplit(str(data.get("server", ""))).netloc.rsplit("@", 1)[-1]
        except ValueError:
            server = ""
        network = {"type": kind, "server": f"http://{server}" if server else "", "has_auth": bool(data.get("username") or data.get("password"))}
    else:
        network = {"type": "none"}
    return {key: value for key, value in {**space, "proxy": network}.items() if key not in {"home_url", "archived_at"}}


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
