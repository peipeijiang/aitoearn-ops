from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import yaml

MAX_YAML_BYTES = 5 * 1024 * 1024

_LAN_DIRECT_RULES = [
    "IP-CIDR,127.0.0.0/8,DIRECT,no-resolve",
    "IP-CIDR,10.0.0.0/8,DIRECT,no-resolve",
    "IP-CIDR,172.16.0.0/12,DIRECT,no-resolve",
    "IP-CIDR,192.168.0.0/16,DIRECT,no-resolve",
    "IP-CIDR,100.64.0.0/10,DIRECT,no-resolve",
]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def mask_subscription_url(url: str) -> str:
    text = (url or "").strip()
    if not text:
        return ""
    parsed = urlsplit(text)
    if not parsed.scheme or not parsed.netloc:
        return ""
    path_head = (parsed.path or "").split("/")
    short_path = "/".join(path_head[:3]) if len(path_head) > 2 else parsed.path
    return f"{parsed.scheme}://{parsed.netloc}{short_path}…" if parsed.query else f"{parsed.scheme}://{parsed.netloc}{short_path}"


def validate_clash_yaml(raw_yaml: str) -> dict[str, Any]:
    if not raw_yaml or not raw_yaml.strip():
        raise ValueError("YAML 内容不能为空")
    if len(raw_yaml.encode("utf-8")) > MAX_YAML_BYTES:
        raise ValueError("YAML 文件过大，请控制在 5 MB 以内")
    try:
        data = yaml.safe_load(raw_yaml)
    except yaml.YAMLError as exc:
        raise ValueError(f"YAML 语法解析失败：{exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("YAML 顶层必须是键值对配置对象")
    has_proxies = isinstance(data.get("proxies"), list) and len(data["proxies"]) > 0
    has_providers = isinstance(data.get("proxy-providers"), dict) and len(data["proxy-providers"]) > 0
    if not has_proxies and not has_providers:
        raise ValueError("YAML 中未找到有效的 proxies 或 proxy-providers 节点配置")
    return data


def inspect_yaml_stats(data: dict[str, Any]) -> tuple[int, int]:
    proxies = data.get("proxies")
    node_count = len(proxies) if isinstance(proxies, list) else 0
    if node_count == 0 and isinstance(data.get("proxy-providers"), dict):
        node_count = len(data["proxy-providers"])
    rules = data.get("rules")
    rule_count = len(rules) if isinstance(rules, list) else 0
    return node_count, rule_count


def build_all_proxy_yaml(subscription_data: dict[str, Any]) -> str:
    proxies = subscription_data.get("proxies")
    if not isinstance(proxies, list) or not proxies:
        raise ValueError("订阅内容中未找到可用节点")
    names: list[str] = []
    for p in proxies:
        if isinstance(p, dict) and isinstance(p.get("name"), str) and p["name"].strip():
            names.append(p["name"].strip())
    if not names:
        raise ValueError("订阅节点缺少名称字段")

    # Order Singapore nodes near the top so default exit prefers SG when present.
    sg_nodes = [n for n in names if "新加坡" in n or "SG" in n.upper() or "SINGAPORE" in n.upper()]
    other_nodes = [n for n in names if n not in sg_nodes]
    ordered = sg_nodes + other_nodes

    doc: dict[str, Any] = {
        "mode": "rule",
        "unified-delay": True,
        "tcp-concurrent": True,
        "proxies": proxies,
        "proxy-groups": [
            {
                "name": "节点选择",
                "type": "select",
                "proxies": ordered,
            }
        ],
        "rules": [
            *_LAN_DIRECT_RULES,
            "MATCH,节点选择",
        ],
    }
    return yaml.safe_dump(doc, allow_unicode=True, sort_keys=False)


def _meta_path(proxy_dir: Path) -> Path:
    return proxy_dir / "profiles_meta.json"


def _profiles_dir(proxy_dir: Path) -> Path:
    return proxy_dir / "profiles"


def _profile_file(proxy_dir: Path, profile_id: str) -> Path:
    safe_id = re.sub(r"[^a-zA-Z0-9_-]", "", profile_id)
    if not safe_id or safe_id != profile_id:
        raise ValueError("无效的配置档案 ID")
    return _profiles_dir(proxy_dir) / f"{safe_id}.yaml"


def _write_private_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    tmp.replace(path)


def _extract_existing_auth(proxy_dir: Path) -> list[str]:
    cfg_path = proxy_dir / "config.yaml"
    if cfg_path.is_file():
        try:
            existing = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
            if isinstance(existing, dict) and isinstance(existing.get("authentication"), list):
                entries = [str(x) for x in existing["authentication"] if isinstance(x, str) and x.strip()]
                if entries:
                    return entries
        except Exception:
            pass
    user = os.getenv("OPS_AUTH_PROXY_USERNAME", "").strip()
    pwd = os.getenv("OPS_AUTH_PROXY_PASSWORD", "")
    if user or pwd:
        return [f"{user}:{pwd}"]
    return []


def _extract_existing_subscription_url(proxy_dir: Path) -> str:
    cfg_path = proxy_dir / "config.yaml"
    if not cfg_path.is_file():
        return ""
    try:
        existing = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
        if isinstance(existing, dict) and isinstance(existing.get("proxy-providers"), dict):
            for prov in existing["proxy-providers"].values():
                if isinstance(prov, dict) and isinstance(prov.get("url"), str) and prov["url"].startswith(("http://", "https://")):
                    return prov["url"].strip()
    except Exception:
        pass
    return ""


def _strip_runtime_secrets(raw_yaml: str) -> str:
    try:
        data = yaml.safe_load(raw_yaml)
        if isinstance(data, dict):
            data.pop("authentication", None)
            data.pop("tun", None)
            return yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
    except Exception:
        pass
    return raw_yaml


def _load_meta(proxy_dir: Path) -> dict[str, Any]:
    path = _meta_path(proxy_dir)
    if not path.is_file():
        return {"active_id": "", "profiles": []}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("profiles"), list):
            return data
    except Exception:
        pass
    return {"active_id": "", "profiles": []}


def _save_meta(proxy_dir: Path, meta: dict[str, Any]) -> None:
    _write_private_text(_meta_path(proxy_dir), json.dumps(meta, ensure_ascii=False, indent=2))


def ensure_bootstrapped(proxy_dir: Path) -> dict[str, Any]:
    if not proxy_dir.is_dir():
        return {"active_id": "", "profiles": []}
    meta_file = _meta_path(proxy_dir)
    if meta_file.is_file():
        return _load_meta(proxy_dir)

    profiles: list[dict[str, Any]] = []
    sub_url = _extract_existing_subscription_url(proxy_dir)
    sub_path = proxy_dir / "subscription.yaml"
    cfg_path = proxy_dir / "config.yaml"
    now = _utc_now()

    if sub_path.is_file():
        try:
            sub_raw = sub_path.read_text(encoding="utf-8")
            sub_data = validate_clash_yaml(sub_raw)
            nodes_n, rules_n = inspect_yaml_stats(sub_data)

            # 1. Full Clash rules synced from subscription
            p1_id = "sub-clash-full"
            _write_private_text(_profile_file(proxy_dir, p1_id), _strip_runtime_secrets(sub_raw))
            profiles.append({
                "id": p1_id,
                "name": "Clash 完整规则（订阅同步）",
                "kind": "subscription" if sub_url else "yaml",
                "route_mode": "full",
                "source_url": sub_url,
                "node_count": nodes_n,
                "rule_count": rules_n,
                "updated_at": now,
            })

            # 2. All-traffic proxy default profile using the subscription nodes
            all_proxy_raw = build_all_proxy_yaml(sub_data)
            all_data = validate_clash_yaml(all_proxy_raw)
            an, ar = inspect_yaml_stats(all_data)
            p2_id = "sub-all-proxy"
            _write_private_text(_profile_file(proxy_dir, p2_id), all_proxy_raw)
            profiles.append({
                "id": p2_id,
                "name": "默认全部走代理（订阅节点）",
                "kind": "subscription" if sub_url else "yaml",
                "route_mode": "all_proxy",
                "source_url": sub_url,
                "node_count": an,
                "rule_count": ar,
                "updated_at": now,
            })
        except Exception:
            pass

    if cfg_path.is_file():
        try:
            cfg_raw = cfg_path.read_text(encoding="utf-8")
            cfg_data = validate_clash_yaml(cfg_raw)
            cn, cr = inspect_yaml_stats(cfg_data)
            p3_id = "tiktok-rule-only"
            _write_private_text(_profile_file(proxy_dir, p3_id), _strip_runtime_secrets(cfg_raw))
            profiles.append({
                "id": p3_id,
                "name": "仅 TikTok 分流规则",
                "kind": "yaml",
                "route_mode": "full",
                "source_url": "",
                "node_count": cn,
                "rule_count": cr,
                "updated_at": now,
            })
        except Exception:
            pass

    active_id = profiles[-1]["id"] if profiles and profiles[-1]["id"] == "tiktok-rule-only" else (profiles[0]["id"] if profiles else "")
    meta = {"active_id": active_id, "profiles": profiles}
    _save_meta(proxy_dir, meta)
    return meta


def public_profile(item: dict[str, Any], active_id: str) -> dict[str, Any]:
    return {
        "id": item["id"],
        "name": item["name"],
        "kind": item.get("kind", "yaml"),
        "route_mode": item.get("route_mode", "full"),
        "source_url_masked": mask_subscription_url(item.get("source_url", "")),
        "has_subscription_url": bool(item.get("source_url")),
        "node_count": item.get("node_count", 0),
        "rule_count": item.get("rule_count", 0),
        "updated_at": item.get("updated_at", ""),
        "active": item["id"] == active_id,
    }


def list_profiles(proxy_dir: Path) -> dict[str, Any]:
    if not proxy_dir.is_dir():
        return {"available": False, "active_id": "", "items": []}
    meta = ensure_bootstrapped(proxy_dir)
    active_id = meta.get("active_id", "")
    return {
        "available": True,
        "active_id": active_id,
        "items": [public_profile(p, active_id) for p in meta.get("profiles", [])],
    }


def get_profile_yaml(proxy_dir: Path, profile_id: str) -> tuple[dict[str, Any], str]:
    meta = ensure_bootstrapped(proxy_dir)
    match = next((p for p in meta["profiles"] if p["id"] == profile_id), None)
    if match is None:
        raise KeyError("配置档案不存在")
    path = _profile_file(proxy_dir, profile_id)
    if not path.is_file():
        raise KeyError("配置档案文件不存在")
    return public_profile(match, meta.get("active_id", "")), path.read_text(encoding="utf-8")


def save_yaml_profile(
    proxy_dir: Path,
    name: str,
    raw_yaml: str,
    *,
    profile_id: str | None = None,
) -> dict[str, Any]:
    clean_name = (name or "").strip()[:120]
    if not clean_name:
        raise ValueError("请填写配置名称")
    data = validate_clash_yaml(raw_yaml)
    cleaned_yaml = _strip_runtime_secrets(raw_yaml)
    nodes_n, rules_n = inspect_yaml_stats(data)
    meta = ensure_bootstrapped(proxy_dir)
    now = _utc_now()

    if profile_id:
        match = next((p for p in meta["profiles"] if p["id"] == profile_id), None)
        if match is None:
            raise KeyError("配置档案不存在")
        match["name"] = clean_name
        match["node_count"] = nodes_n
        match["rule_count"] = rules_n
        match["updated_at"] = now
        _write_private_text(_profile_file(proxy_dir, profile_id), cleaned_yaml)
        _save_meta(proxy_dir, meta)
        return public_profile(match, meta.get("active_id", ""))

    new_id = f"yaml-{uuid4().hex[:10]}"
    entry = {
        "id": new_id,
        "name": clean_name,
        "kind": "yaml",
        "route_mode": "full",
        "source_url": "",
        "node_count": nodes_n,
        "rule_count": rules_n,
        "updated_at": now,
    }
    _write_private_text(_profile_file(proxy_dir, new_id), cleaned_yaml)
    meta["profiles"].insert(0, entry)
    _save_meta(proxy_dir, meta)
    return public_profile(entry, meta.get("active_id", ""))


async def fetch_subscription_yaml(url: str) -> str:
    clean_url = (url or "").strip()
    parsed = urlsplit(clean_url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("请输入有效的 http:// 或 https:// 订阅链接")
    try:
        async with httpx.AsyncClient(timeout=25.0, follow_redirects=True) as http:
            resp = await http.get(clean_url, headers={"User-Agent": "clash.meta"})
            if resp.is_error:
                raise ValueError(f"拉取订阅失败（HTTP {resp.status_code}）")
            text = resp.text
    except ValueError:
        raise
    except Exception as exc:
        raise ValueError(f"无法连接订阅地址：{type(exc).__name__}") from exc
    validate_clash_yaml(text)
    return text


async def create_subscription_profile(
    proxy_dir: Path,
    name: str,
    url: str,
    *,
    route_mode: str = "all_proxy",
) -> dict[str, Any]:
    clean_name = (name or "").strip()[:120] or (urlsplit(url.strip()).hostname or "新订阅")
    raw_sub = await fetch_subscription_yaml(url)
    sub_data = validate_clash_yaml(raw_sub)
    if route_mode == "all_proxy":
        final_yaml = build_all_proxy_yaml(sub_data)
    else:
        final_yaml = _strip_runtime_secrets(raw_sub)
    final_data = validate_clash_yaml(final_yaml)
    nodes_n, rules_n = inspect_yaml_stats(final_data)
    meta = ensure_bootstrapped(proxy_dir)
    new_id = f"sub-{uuid4().hex[:10]}"
    entry = {
        "id": new_id,
        "name": clean_name,
        "kind": "subscription",
        "route_mode": route_mode if route_mode in ("all_proxy", "full") else "all_proxy",
        "source_url": url.strip(),
        "node_count": nodes_n,
        "rule_count": rules_n,
        "updated_at": _utc_now(),
    }
    _write_private_text(_profile_file(proxy_dir, new_id), final_yaml)
    meta["profiles"].insert(0, entry)
    _save_meta(proxy_dir, meta)
    return public_profile(entry, meta.get("active_id", ""))


async def sync_subscription_profile(proxy_dir: Path, profile_id: str) -> tuple[dict[str, Any], bool]:
    meta = ensure_bootstrapped(proxy_dir)
    match = next((p for p in meta["profiles"] if p["id"] == profile_id), None)
    if match is None:
        raise KeyError("配置档案不存在")
    source_url = (match.get("source_url") or "").strip()
    if not source_url:
        raise ValueError("该配置档案没有关联订阅链接")
    raw_sub = await fetch_subscription_yaml(source_url)
    sub_data = validate_clash_yaml(raw_sub)
    if match.get("route_mode") == "all_proxy":
        final_yaml = build_all_proxy_yaml(sub_data)
    else:
        final_yaml = _strip_runtime_secrets(raw_sub)
    final_data = validate_clash_yaml(final_yaml)
    nodes_n, rules_n = inspect_yaml_stats(final_data)
    _write_private_text(_profile_file(proxy_dir, profile_id), final_yaml)
    match["node_count"] = nodes_n
    match["rule_count"] = rules_n
    match["updated_at"] = _utc_now()
    _save_meta(proxy_dir, meta)
    is_active = meta.get("active_id") == profile_id
    return public_profile(match, meta.get("active_id", "")), is_active


def delete_profile(proxy_dir: Path, profile_id: str) -> None:
    meta = ensure_bootstrapped(proxy_dir)
    if meta.get("active_id") == profile_id:
        raise ValueError("当前正在使用的配置无法直接删除，请先切换到其他配置")
    before = len(meta["profiles"])
    meta["profiles"] = [p for p in meta["profiles"] if p["id"] != profile_id]
    if len(meta["profiles"]) == before:
        raise KeyError("配置档案不存在")
    path = _profile_file(proxy_dir, profile_id)
    path.unlink(missing_ok=True)
    _save_meta(proxy_dir, meta)


_CLOUD_ROUTES_FILE = "cloud_routes.yaml"


def _extract_cloud_routes(data: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    listeners = [item for item in (data.get("listeners") or []) if isinstance(item, dict)]
    if not listeners:
        return [], []
    by_name: dict[str, dict[str, Any]] = {}
    for node in data.get("proxies") or []:
        if isinstance(node, dict) and node.get("name"):
            by_name[str(node["name"])] = node
    keep: dict[str, dict[str, Any]] = {}
    for listener in listeners:
        name = str(listener.get("proxy") or "")
        while name and name in by_name and name not in keep:
            node = by_name[name]
            keep[name] = node
            name = str(node.get("dialer-proxy") or "")
    return listeners, list(keep.values())


def _existing_cloud_routes(proxy_dir: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Cloud listeners and the proxy chain they dial survive a profile switch.

    Batch/cloud workspaces can be pinned to a shared mihomo listener (for
    example ``aitoearn-auth-proxy:7903`` -> ``SG-Resi-3`` -> ``SG-Relay``).
    Activating another subscription profile rewrites ``config.yaml``; dropping
    those listeners silently makes every pinned workspace fail to start and
    makes its card show an unresolved binding.  The first time listeners are
    seen they are snapshotted to ``cloud_routes.yaml`` so later switches cannot
    lose them even if a profile render happens without the previous config.
    """
    snapshot = proxy_dir / _CLOUD_ROUTES_FILE
    if snapshot.is_file():
        try:
            saved = yaml.safe_load(snapshot.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError):
            saved = None
        if isinstance(saved, dict):
            listeners, nodes = _extract_cloud_routes(saved)
            if listeners:
                return listeners, nodes
    cfg_path = proxy_dir / "config.yaml"
    if not cfg_path.is_file():
        return [], []
    try:
        old = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return [], []
    if not isinstance(old, dict):
        return [], []
    return _extract_cloud_routes(old)


def _save_cloud_routes(proxy_dir: Path, listeners: list[dict[str, Any]], nodes: list[dict[str, Any]]) -> None:
    snapshot = proxy_dir / _CLOUD_ROUTES_FILE
    snapshot.write_text(
        yaml.safe_dump({"listeners": listeners, "proxies": nodes}, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    try:
        os.chmod(snapshot, 0o600)
    except OSError:
        pass


def render_runtime_config(proxy_dir: Path, profile_id: str) -> tuple[dict[str, Any], Path]:
    meta = ensure_bootstrapped(proxy_dir)
    match = next((p for p in meta["profiles"] if p["id"] == profile_id), None)
    if match is None:
        raise KeyError("配置档案不存在")
    profile_path = _profile_file(proxy_dir, profile_id)
    if not profile_path.is_file():
        raise KeyError("配置档案文件不存在")
    data = validate_clash_yaml(profile_path.read_text(encoding="utf-8"))
    cloud_listeners, cloud_nodes = _existing_cloud_routes(proxy_dir)

    # Lock essential server-side runtime keys so proxy auth & UI never break.
    auth_entries = _extract_existing_auth(proxy_dir)
    data["mixed-port"] = 7890
    data["allow-lan"] = True
    data["bind-address"] = "*"
    data["external-controller"] = "0.0.0.0:9090"
    data.pop("external-ui", None)
    data.setdefault("mode", "rule")
    data.setdefault("log-level", "silent")
    data.pop("tun", None)
    if auth_entries:
        data["authentication"] = auth_entries
    if cloud_listeners:
        _save_cloud_routes(proxy_dir, cloud_listeners, cloud_nodes)
        proxies = list(data.get("proxies") or [])
        names = {str(node.get("name")) for node in proxies if isinstance(node, dict)}
        for node in cloud_nodes:
            if str(node.get("name")) not in names:
                proxies.append(node)
        if proxies:
            data["proxies"] = proxies
        data["listeners"] = cloud_listeners

    cfg_path = proxy_dir / "config.yaml"
    rendered = yaml.safe_dump(data, allow_unicode=True, sort_keys=False)
    _write_private_text(cfg_path, rendered)
    meta["active_id"] = profile_id
    _save_meta(proxy_dir, meta)
    return public_profile(match, profile_id), cfg_path
