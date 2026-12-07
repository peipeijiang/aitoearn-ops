"""Parse workspace network settings and keep proxy credentials server-side."""
from __future__ import annotations

import json
import os
from typing import Any
from urllib.parse import urlsplit


DURATIONS = (900, 1800, 3600, 7200, 14400, 21600)


def _system_proxies() -> dict[str, Any]:
    data = json.loads(os.getenv("OPS_CLOUD_SYSTEM_PROXIES", "{}"))
    if not isinstance(data, dict):
        raise ValueError("System proxies must be an object keyed by ID")
    return data


def list_proxies() -> list[dict[str, str]]:
    return [{"id": key, "name": str(proxy.get("name", key))} for key, proxy in _system_proxies().items()
            if isinstance(proxy, dict) and proxy.get("server")]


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
        if not isinstance(ref, str) or ref not in _system_proxies():
            raise ValueError("This system proxy is unavailable")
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
        try:
            name = next((item["name"] for item in list_proxies() if item["id"] == ref), ref)
        except ValueError:
            name = ref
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
        config = _system_proxies().get(data.get("id"))
        if not isinstance(config, dict):
            raise ValueError("This system proxy is unavailable")
        return _external(config)
    # Rows from the original Ops API already contain Playwright proxy options.
    return {key: data[key] for key in ("server", "username", "password", "bypass") if key in data} or None
