"""Read batch-login node definitions and run an isolated Mihomo ingress for Cloud."""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import os
import re
import secrets
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

from app.config import settings
from app.proxy_profiles import MAX_YAML_BYTES

BATCH_ID = re.compile(r"batch-[0-9a-f]{32}")
_NODE_TYPES = {
    "ss", "ssr", "socks5", "http", "vmess", "vless", "snell", "trojan", "hysteria",
    "hysteria2", "wireguard", "tuic", "ssh", "mieru", "anytls", "sudoku",
}
_RESERVED = {"DIRECT", "REJECT", "REJECT-DROP", "PASS", "COMPATIBLE", "GLOBAL"}
# Airport subscriptions inject their billing banner as fake proxies. They dial the
# same host as the landing node and their names carry quota text, so they read as
# nodes in a picker while being useless for browsing.
_PSEUDO_NODE = re.compile(r"剩余流量|距离下次重置|套餐到期|流量重置|官网|过期|优惠")
_PROVIDER_OVERRIDES = {
    "tfo", "mptcp", "udp", "udp-over-tcp", "up", "down", "dialer-proxy", "skip-cert-verify",
    "interface-name", "routing-mark", "ip-version", "additional-prefix", "additional-suffix",
}
_LISTENING = re.compile(rb"HTTP\[cloud\] proxy listening at: 127\.0\.0\.1:([0-9]+)")


class ProxyRouteError(RuntimeError):
    """An operator-facing failure. Never attach upstream config or process logs."""

    def __init__(self, code: str, message: str, status_code: int = 502):
        super().__init__(message)
        self.code = code
        self.status_code = status_code


@dataclass(frozen=True)
class Route:
    id: str
    name: str
    profile_id: str
    profile_name: str
    active: bool
    provider: str
    nodes: tuple[dict[str, Any], ...]

    def public(self, delay: int | None) -> dict[str, Any]:
        return {
            "id": self.id, "name": self.name, "source": "batch_login", "profile_id": self.profile_id,
            "profile_name": self.profile_name, "delay_ms": delay, "testable": True,
        }


def _read_object(path: Path, *, metadata: bool = False) -> dict[str, Any]:
    try:
        with path.open("rb") as file:
            contents = file.read(MAX_YAML_BYTES + 1)
        if len(contents) <= MAX_YAML_BYTES:
            obj = json.loads(contents) if metadata else yaml.safe_load(contents)
            if isinstance(obj, dict):
                return obj
    except (OSError, UnicodeError, ValueError, yaml.YAMLError, RecursionError):
        pass
    return {}


def _provider_nodes(root: Path, provider: dict[str, Any]) -> list[dict[str, Any]]:
    kind = provider.get("type")
    if kind == "inline":
        nodes = provider.get("payload")
    elif kind in ("http", "file"):
        path = provider.get("path")
        if not path and kind == "http" and isinstance(provider.get("url"), str):
            # Mihomo derives the default cache name from the URL. Never fetch it here.
            digest = hashlib.md5(provider["url"].encode(), usedforsecurity=False).hexdigest()
            path = f"proxies/{digest}"
        if not isinstance(path, str) or not path:
            return []
        prefix = PurePosixPath("/root/.config/mihomo")
        try:
            path = str(PurePosixPath(path).relative_to(prefix)) if path.startswith("/") else path
            cache = (root / path).resolve()
            if not cache.is_relative_to(root.resolve()):
                return []
        except (OSError, ValueError, RuntimeError):
            return []
        nodes = _read_object(cache).get("proxies")
    else:
        return []
    override = provider.get("override") or {}
    if not isinstance(nodes, list) or not isinstance(override, dict) or override.keys() - _PROVIDER_OVERRIDES:
        return []
    try:
        include = [re.compile(pattern) for pattern in provider.get("filter", "").split("`")] if provider.get("filter") else []
        exclude = [re.compile(pattern) for pattern in provider.get("exclude-filter", "").split("`")] if provider.get("exclude-filter") else []
        excluded_types = set(provider.get("exclude-type", "").lower().split("|"))
    except (AttributeError, re.error):
        return []
    prefix = override.get("additional-prefix", "")
    suffix = override.get("additional-suffix", "")
    if not isinstance(prefix, str) or not isinstance(suffix, str):
        return []
    overrides = {key: value for key, value in override.items() if key not in {"additional-prefix", "additional-suffix"}}
    result = []
    for node in nodes:
        if not isinstance(node, dict) or not isinstance(name := node.get("name"), str):
            continue
        if str(node.get("type", "")).lower() in excluded_types:
            continue
        if include and not any(pattern.search(name) for pattern in include):
            continue
        if any(pattern.search(name) for pattern in exclude):
            continue
        copied = dict(node)
        if provider.get("dialer-proxy"):
            copied["dialer-proxy"] = provider["dialer-proxy"]
        result.append({**copied, **overrides, "name": f"{prefix}{name}{suffix}"})
    return result


def _eligible(node: dict[str, Any]) -> bool:
    name, kind = node.get("name"), node.get("type")
    return (
        isinstance(name, str) and bool(name.strip()) and name not in _RESERVED
        and isinstance(kind, str) and kind in _NODE_TYPES
        and isinstance(node.get("server"), str) and bool(node["server"].strip())
    )


def _node_map(nodes: list[Any]) -> dict[str, dict[str, Any]]:
    by_name: dict[str, dict[str, Any]] = {}
    duplicates = set()
    for node in nodes:
        if isinstance(node, dict) and _eligible(node):
            name = node["name"]
            if name in by_name:
                duplicates.add(name)
            by_name[name] = node
    return {name: node for name, node in by_name.items() if name not in duplicates}


def _static_chain(node: dict[str, Any], static: dict[str, dict[str, Any]]) -> tuple[dict[str, Any], ...]:
    chain = []
    seen = set()
    while node["name"] not in seen:
        seen.add(node["name"])
        chain.append(node)
        dialer = node.get("dialer-proxy")
        if not dialer or dialer == "DIRECT":
            return tuple(chain)
        if not isinstance(dialer, str) or dialer not in static:
            break
        node = static[dialer]
    return ()


def read_routes(root: Path) -> list[Route]:
    """Read the active config, saved batch-login profiles, and materialized providers."""
    meta = _read_object(root / "profiles_meta.json", metadata=True)
    profiles = meta.get("profiles")
    active_id = meta.get("active_id")
    active_cfg = _read_object(root / "config.yaml")
    sources: list[tuple[str, str, bool, dict[str, Any]]] = []
    if isinstance(profiles, list):
        for profile in profiles:
            if not isinstance(profile, dict):
                continue
            ident, name = profile.get("id"), profile.get("name")
            if not isinstance(ident, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", ident):
                continue
            active = ident == active_id
            # Saved profiles supply the node definitions even while batch login is reloading.
            config = _read_object(root / "profiles" / f"{ident}.yaml")
            sources.append((ident, name if isinstance(name, str) else ident, active, config))
    if active_cfg and not any(source[2] for source in sources):
        # Use the same ID batch login assigns this config at its first bootstrap.
        sources.insert(0, ("tiktok-rule-only", "Batch login", True, active_cfg))

    routes: dict[str, Route] = {}
    for profile_id, profile_name, active, config in sources:
        inline = config.get("proxies")
        static = _node_map(inline if isinstance(inline, list) else [])
        origins = [("", static)]
        providers = config.get("proxy-providers")
        if isinstance(providers, dict):
            for provider, definition in providers.items():
                if isinstance(provider, str) and provider and isinstance(definition, dict):
                    origins.append((provider, _node_map(_provider_nodes(root, definition))))
        for provider, nodes in origins:
            for name, node in nodes.items():
                if _PSEUDO_NODE.search(name):
                    continue
                chain = _static_chain(node, static)
                if not chain:
                    continue
                identity = json.dumps([profile_id, provider, name], ensure_ascii=True).encode()
                route_id = "batch-" + hashlib.sha256(identity).hexdigest()[:32]
                routes[route_id] = Route(route_id, name, profile_id, profile_name, active, provider, chain)
    return list(routes.values())


def listener_nodes(root: Path, port: int) -> tuple[dict[str, Any], dict[str, Any] | None] | None:
    config = _read_object(root / "config.yaml")
    listeners = config.get("listeners")
    proxies = config.get("proxies")
    if not isinstance(listeners, list) or not isinstance(proxies, list):
        return None
    matches = [listener for listener in listeners if isinstance(listener, dict) and listener.get("port") == port]
    if len(matches) != 1 or not isinstance(target := matches[0].get("proxy"), str):
        return None
    nodes = _node_map(proxies)
    node = nodes.get(target)
    if node is None:
        return None
    dialer = node.get("dialer-proxy")
    relay = nodes.get(dialer) if isinstance(dialer, str) and dialer != target else None
    return node, relay


def get_route(route_id: str) -> Route:
    for route in read_routes(settings.proxy_config_dir):
        if route.id == route_id:
            return route
    raise ProxyRouteError("proxy_unavailable", "This node is unavailable. Refresh System Proxy and select another node.", 404)


class PinnedRoute:
    """Private loopback proxy. This process never reads or reloads the shared controller."""

    def __init__(self, route: Route):
        self.route = route
        self._directory: tempfile.TemporaryDirectory | None = None
        self._process: asyncio.subprocess.Process | None = None
        self._drain: asyncio.Task | None = None

    async def start(self) -> dict[str, str]:
        executable = shutil.which(os.getenv("OPS_CLOUD_MIHOMO_BIN", "mihomo"))
        if executable is None:
            raise ProxyRouteError("proxy_runtime_unavailable", "The Cloud proxy runtime is missing. Ask an Ops administrator to install Mihomo.", 503)
        username, password = secrets.token_urlsafe(18), secrets.token_urlsafe(24)
        try:
            self._directory = tempfile.TemporaryDirectory(prefix="ops-cloud-proxy-")
            path = Path(self._directory.name) / "config.yaml"
            fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                yaml.safe_dump({
                    "mode": "rule", "log-level": "info",
                    "profile": {"store-selected": False, "store-fake-ip": False},
                    "listeners": [{"name": "cloud", "type": "http", "listen": "127.0.0.1", "port": "0",
                                   "proxy": self.route.name, "users": [{"username": username, "password": password}]}],
                    "proxies": list(self.route.nodes), "rules": ["MATCH,REJECT"],
                }, file, allow_unicode=True)
            # Mihomo supports environment overrides for the controller. Clear them for the isolated core.
            env = {key: value for key, value in os.environ.items() if not key.startswith("CLASH_")}
            spawn = asyncio.create_task(asyncio.create_subprocess_exec(
                executable, "-d", self._directory.name, "-f", str(path),
                env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
            ))
            try:
                self._process = await asyncio.shield(spawn)
            except asyncio.CancelledError:
                with contextlib.suppress(OSError):
                    self._process = await spawn
                raise
            port = await asyncio.wait_for(self._port(), timeout=8)
            self._drain = asyncio.create_task(self._discard_logs())
            return {"server": f"http://127.0.0.1:{port}", "username": username, "password": password}
        except (OSError, ValueError, asyncio.TimeoutError, yaml.YAMLError):
            await self.close()
            raise ProxyRouteError("proxy_start_failed", "Cloud could not start this proxy. Test the node or select another one.") from None
        except BaseException:
            await self.close()
            raise

    async def _port(self) -> int:
        assert self._process is not None and self._process.stdout is not None
        while line := await self._process.stdout.readline():
            if match := _LISTENING.search(line):
                return int(match[1])
        raise OSError("Cloud proxy exited during startup")

    async def _discard_logs(self) -> None:
        assert self._process is not None and self._process.stdout is not None
        while await self._process.stdout.read(16_384):
            pass

    async def close(self) -> None:
        process = self._process
        if process is not None:
            if self._drain is None:
                self._drain = asyncio.create_task(self._discard_logs())
            with contextlib.suppress(ProcessLookupError):
                process.terminate()
            try:
                await asyncio.wait_for(process.wait(), timeout=2)
            except asyncio.TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
                await process.wait()
        if self._drain is not None:
            await self._drain
            self._drain = None
        self._process = None
        if self._directory is not None:
            self._directory.cleanup()
            self._directory = None
