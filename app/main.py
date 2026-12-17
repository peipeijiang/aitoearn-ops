from __future__ import annotations

import json
import asyncio
from difflib import SequenceMatcher
import os
import re
import time
import logging
import secrets
import unicodedata
from contextlib import asynccontextmanager, suppress
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import uuid4
from urllib.parse import quote, urlsplit

import httpx
from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, UploadFile, Header, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .aitoearn import AiToEarnClient, AiToEarnError, normalize_tags
from .authorization_vocab import describe
from .config import settings
from .credential_vault import CredentialVault
from .totp import parse_totp_secret
from .db import (
    create_authorization_task,
    delete_authorization_task,
    get_authorization_task,
    list_authorization_tasks,
    set_authorization_status,
    recover_authorization_tasks,
    retry_authorization_task,
    set_authorization_review,
    update_authorization_attention,
    delete_draft,
    get_draft,
    get_draft_by_hash,
    init_db,
    insert_draft,
    list_drafts,
    update_draft,
    utc_now,
)
from .auth_viewer import AuthorizationNavigationError, create_viewer_browser
from . import cloud_browser_checks, cloudspace, cloudspace_api, warming_api
from .warming_scheduler import scheduler_loop as warming_scheduler_loop
from .warming_store import init_warming_schema
from . import cloud_access
from .geoip import init_geo_schema
from .cloudspace import init_cloud_schema, recover_cloud, shutdown_cloud, scheduler_loop as cloud_scheduler_loop
from .batch_docs import MAX_BATCH_ROWS, compute_smart_concurrency, parse_account_document
from .cloud_network import resolve_proxy_node
from .proxy_bridge import mask_proxy_label, parse_exit_proxy, parse_proxy_config, parse_relay_proxy
from .proxy_profiles import (
    create_subscription_profile,
    delete_profile as delete_proxy_profile,
    get_profile_yaml,
    list_profiles as list_proxy_profiles,
    render_runtime_config,
    save_yaml_profile,
    sync_subscription_profile,
)
from .media import commit_media, extract_video_frames, inspect_media, stage_upload


logging.basicConfig(level=logging.INFO)
# HTTP request URLs can contain authorization session identifiers.
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger("aitoearn-ops")
client = AiToEarnClient(settings)
STATIC_DIR = Path(__file__).parent / "static"
viewer_capabilities: dict[str, str] = {}
viewer_sessions: dict[str, dict[str, Any]] = {}
viewer_issued: dict[str, float] = {}
operator_sessions: set[str] = set()
operator_seen: dict[str, float] = {}
viewer_owners: dict[str, str] = {}
pending_auto_credentials: dict[str, dict[str, str]] = {}
retryable_auto_credentials: dict[str, dict[str, Any]] = {}
task_proxy_configs: dict[str, dict[str, str]] = {}
default_proxy_state: dict[str, Any] = {
    "mode": "subscription",
    "clash_mode": "rule",
    "selected_node": "",
    "active_group": "",
    "custom_proxy": None,
    "delays": {},
}
auto_queue: list[str] = []
_last_auto_start_at: float = 0.0
# Per-exit start clock: exit label -> monotonic time of its last auto login start.
_last_exit_start_at: dict[str, float] = {}
auto_worker_tasks: dict[str, asyncio.Task] = {}
_publish_sync_locks: dict[int, asyncio.Lock] = {}
_auth_start_locks: dict[int, asyncio.Lock] = {}
_auth_start_last_at: float = 0.0
AUTH_START_MIN_INTERVAL_SECONDS = 0.6
AUTH_START_RETRY_DELAYS: tuple[float, ...] = (1.0, 2.0, 4.0)
AUTH_BINDING_SYNC_SECONDS = 180
AUTH_STATUS_CHECK_SECONDS = 12
AUTH_STATUS_POLL_SECONDS = 3
publish_sync_last_run: float = 0.0
PUBLISH_SYNC_COOLDOWN_SECONDS = 8.0
PUBLISH_SYNC_INTERVAL_SECONDS = 15.0
OPERATOR_COOKIE = "ops_operator_session"
VIEWER_LIMIT = 10


def _extract_delay(proxy_obj: Any) -> int | None:
    if not isinstance(proxy_obj, dict):
        return None
    history = proxy_obj.get("history")
    if isinstance(history, list) and history:
        last = history[-1]
        if isinstance(last, dict):
            delay = last.get("delay")
            if isinstance(delay, (int, float)) and delay > 0:
                return int(delay)
    return None


def _pick_primary_selector_group(proxies: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
    preferred_names = [
        settings.proxy_group_name,
        "节点选择",
        "PROXY",
        "Proxy",
        "三毛机场",
        "默认代理",
    ]
    for name in preferred_names:
        if name and isinstance(proxies.get(name), dict):
            obj = proxies[name]
            if isinstance(obj.get("all"), list) and obj["all"]:
                return name, obj
    candidates: list[tuple[int, str, dict[str, Any]]] = []
    for name, obj in proxies.items():
        if name == "GLOBAL" or not isinstance(obj, dict):
            continue
        if obj.get("type") != "Selector":
            continue
        all_nodes = obj.get("all")
        if not isinstance(all_nodes, list) or not all_nodes:
            continue
        non_builtin = [n for n in all_nodes if n not in {"DIRECT", "REJECT", "PASS"}]
        if not non_builtin:
            continue
        candidates.append((len(non_builtin), str(name), obj))
    if candidates:
        candidates.sort(key=lambda item: item[0], reverse=True)
        _, chosen_name, chosen_obj = candidates[0]
        return chosen_name, chosen_obj
    global_obj = proxies.get("GLOBAL")
    if isinstance(global_obj, dict) and isinstance(global_obj.get("all"), list) and global_obj["all"]:
        return "GLOBAL", global_obj
    return None


async def _fetch_proxy_controller_group() -> dict[str, Any] | None:
    base = settings.proxy_controller_base
    if not base:
        return None
    try:
        async with httpx.AsyncClient(timeout=4.0) as http:
            resp, cfg_resp = await asyncio.gather(
                http.get(f"{base}/proxies"),
                http.get(f"{base}/configs"),
            )
            if resp.status_code != 200:
                return None
            payload = resp.json()
            proxies = payload.get("proxies") if isinstance(payload, dict) else None
            if not isinstance(proxies, dict):
                return None
            clash_mode = "rule"
            if cfg_resp.status_code == 200:
                cfg_data = cfg_resp.json()
                if isinstance(cfg_data, dict):
                    raw_mode = str(cfg_data.get("mode") or "rule").lower()
                    if raw_mode in {"rule", "global", "direct"}:
                        clash_mode = raw_mode
            default_proxy_state["clash_mode"] = clash_mode
            picked = _pick_primary_selector_group(proxies)
            if picked is None:
                return None
            group_name, group_obj = picked
            default_proxy_state["active_group"] = group_name
            delays: dict[str, int] = {}
            group_now: dict[str, str] = {}
            for name in group_obj["all"]:
                obj = proxies.get(name)
                if not isinstance(obj, dict):
                    continue
                d = _extract_delay(obj)
                if d is not None:
                    delays[name] = d
                elif isinstance(obj.get("now"), str) and obj["now"]:
                    group_now[name] = obj["now"]
                    child_delay = _extract_delay(proxies.get(obj["now"]))
                    if child_delay is not None:
                        delays[name] = child_delay
            return {
                "group_name": group_name,
                "clash_mode": clash_mode,
                "now": group_obj.get("now", ""),
                "all": group_obj.get("all", []),
                "delays": delays,
                "group_now": group_now,
            }
    except Exception:
        return None


async def _resolve_active_controller_group() -> str:
    group = default_proxy_state.get("active_group") or ""
    if not group:
        fetched = await _fetch_proxy_controller_group()
        if fetched and fetched.get("group_name"):
            group = str(fetched["group_name"])
    return group or settings.proxy_group_name


async def _test_proxy_controller_delays() -> dict[str, int]:
    base = settings.proxy_controller_base
    group = await _resolve_active_controller_group()
    if not base or not group:
        raise HTTPException(status_code=503, detail="未配置内网代理控制器")
    try:
        async with httpx.AsyncClient(timeout=12.0) as http:
            resp = await http.get(
                f"{base}/group/{quote(group, safe='')}/delay",
                params={"url": "https://www.tiktok.com/favicon.ico", "timeout": "5000"},
            )
            if resp.status_code != 200:
                raise HTTPException(status_code=502, detail=f"节点测速失败（控制器返回 {resp.status_code}）")
            data = resp.json()
            if not isinstance(data, dict):
                return {}
            return {str(k): int(v) for k, v in data.items() if isinstance(v, (int, float)) and v > 0}
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail="无法连接内网代理控制器进行测速") from exc


async def _select_proxy_controller_node(node_name: str) -> None:
    base = settings.proxy_controller_base
    group = await _resolve_active_controller_group()
    if not base or not group:
        raise HTTPException(status_code=503, detail="未配置内网代理控制器")
    try:
        async with httpx.AsyncClient(timeout=5.0) as http:
            resp = await http.put(
                f"{base}/proxies/{quote(group, safe='')}",
                json={"name": node_name},
            )
            if resp.status_code not in (200, 204):
                raise HTTPException(status_code=422, detail=f"切换节点失败：代理控制器返回 {resp.status_code}")
            if group != "GLOBAL":
                # Keep GLOBAL group synced so switching to global mode uses the same selected node.
                try:
                    await http.put(f"{base}/proxies/GLOBAL", json={"name": node_name})
                except Exception:
                    pass
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail="无法连接内网代理控制器") from exc


async def _set_proxy_controller_mode(clash_mode: str) -> None:
    base = settings.proxy_controller_base
    if not base:
        raise HTTPException(status_code=503, detail="未配置内网代理控制器")
    clean = clash_mode.lower()
    if clean not in {"rule", "global", "direct"}:
        raise HTTPException(status_code=422, detail="不支持的代理模式")
    try:
        async with httpx.AsyncClient(timeout=5.0) as http:
            resp = await http.patch(f"{base}/configs", json={"mode": clean})
            if resp.status_code not in (200, 204):
                raise HTTPException(status_code=422, detail=f"切换代理模式失败（返回 {resp.status_code}）")
            if clean == "global":
                target = default_proxy_state.get("selected_node") or default_proxy_state.get("active_group") or ""
                if target:
                    try:
                        await http.put(f"{base}/proxies/GLOBAL", json={"name": target})
                    except Exception:
                        pass
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail="无法连接内网代理控制器") from exc
    default_proxy_state["clash_mode"] = clean


async def _reload_proxy_controller() -> None:
    base = settings.proxy_controller_base
    if not base:
        return
    try:
        async with httpx.AsyncClient(timeout=20.0) as http:
            resp = await http.put(
                f"{base}/configs",
                params={"force": "true"},
                json={"path": "/root/.config/mihomo/config.yaml"},
            )
            if resp.status_code not in (200, 204):
                detail = resp.text[:200] if resp.text else f"HTTP {resp.status_code}"
                raise HTTPException(status_code=502, detail=f"代理热重载失败：{detail}")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=502, detail="无法通知代理核心重载配置") from exc
    default_proxy_state["active_group"] = ""
    default_proxy_state["selected_node"] = ""
    default_proxy_state["delays"] = {}


def _resolve_effective_proxy(explicit_proxy: dict[str, str] | None) -> tuple[dict[str, str] | None, str]:
    """Priority: explicit per-task proxy > unified global proxy component."""
    if explicit_proxy is not None:
        return explicit_proxy, mask_proxy_label(explicit_proxy)
    if default_proxy_state["mode"] == "custom" and default_proxy_state.get("custom_proxy"):
        custom = dict(default_proxy_state["custom_proxy"])
        return custom, f"统一 · {mask_proxy_label(custom)}"
    selected = default_proxy_state.get("selected_node") or ""
    if selected:
        return None, f"统一 · {selected}"
    return None, ""


def scheduler_snapshot() -> dict[str, Any]:
    info = compute_smart_concurrency(settings.viewer_limit)
    info["active_browsers"] = len(viewer_sessions)
    info["queued_auto_tasks"] = len(auto_queue)
    return info


def _credential_vault() -> CredentialVault:
    """Resolve the vault from current settings so tests can isolate data_dir."""
    return CredentialVault(settings.data_dir)


def _save_task_credentials(
    task_id: str,
    login: str,
    password: str,
    explicit_proxy: dict[str, str] | None,
    two_factor_secret: str = "",
    workspace_id: str = "",
) -> None:
    try:
        _credential_vault().put(
            task_id, login, password, explicit_proxy, two_factor_secret, workspace_id,
        )
    except Exception as exc:
        # Never log the credential itself; a disk problem must not block the task.
        logger.warning("Could not persist credentials for task %s: %s", task_id, type(exc).__name__)


def _load_task_credentials(task_id: str) -> dict[str, Any] | None:
    try:
        return _credential_vault().get(task_id)
    except Exception as exc:
        logger.warning("Could not read credentials for task %s: %s", task_id, type(exc).__name__)
        return None


def _forget_task_credentials(task_id: str) -> None:
    try:
        _credential_vault().delete(task_id)
    except Exception as exc:
        logger.warning("Could not delete credentials for task %s: %s", task_id, type(exc).__name__)


def _stage_reporter(task_id: str, session: dict[str, Any]):
    async def report(stage: str, message: str) -> None:
        if viewer_sessions.get(task_id) is not session or session.get("closing"):
            return
        update_authorization_attention(
            settings.db_path,
            task_id,
            auto_stage=stage,
            attention_required=False,
            attention_reason=message,
        )
    return report


def _drop_auto_state(task_id: str, *, clear_retryable: bool = False) -> None:
    creds = pending_auto_credentials.pop(task_id, None)
    if creds:
        creds.clear()
    proxy_cfg = task_proxy_configs.pop(task_id, None)
    if proxy_cfg:
        proxy_cfg.clear()
    if clear_retryable:
        saved = retryable_auto_credentials.pop(task_id, None)
        if saved:
            ep = saved.get("explicit_proxy")
            if isinstance(ep, dict):
                ep.clear()
            saved.clear()
        _forget_task_credentials(task_id)
    if task_id in auto_queue:
        auto_queue[:] = [tid for tid in auto_queue if tid != task_id]


async def close_viewer(task_id: str, status: str, *, reason_code: str | None = None):
    session = viewer_sessions.get(task_id)
    # Claim the terminal transition before any await; late failures cannot overwrite it.
    if session and session["closing"]:
        return get_authorization_task(settings.db_path, task_id)
    if session:
        session["closing"] = True
        session["ready"] = False
    _drop_auto_state(task_id, clear_retryable=(status == "awaiting_review"))
    worker = auto_worker_tasks.pop(task_id, None)
    current = asyncio.current_task()
    if worker and worker is not current and not worker.done():
        worker.cancel()
    viewer_capabilities.pop(task_id, None)
    viewer_issued.pop(task_id, None)
    viewer_owners.pop(task_id, None)
    item = set_authorization_status(
        settings.db_path, task_id, status,
        reason_code="bound" if status == "completed" else reason_code,
    )
    if session:
        async with session["close_lock"]:
            if viewer_sessions.get(task_id) is session:
                try:
                    async with session["startup_lock"]:
                        async with session["input_lock"]:
                            await session["browser"].close()
                except Exception:
                    # Retain the slot: the browser may still be running.
                    logger.warning("Failed to close authorization browser")
                else:
                    viewer_sessions.pop(task_id, None)
    schedule_auto_logins()
    return item


async def sync_authorization_attempt(task_id: str, session: dict[str, Any]) -> bool:
    upstream_id = session.get("upstream_session_id")
    if not upstream_id or session["closing"] or session["finishing"] or not session["ready"]:
        return False
    item = get_authorization_task(settings.db_path, task_id)
    if not item or item["status"] != "waiting":
        return False

    session["finishing"] = True
    try:
        result = session.get("completed_auth_result")
        if result is None:
            try:
                result = await asyncio.wait_for(
                    client.account_auth_session_status(upstream_id), timeout=AUTH_STATUS_CHECK_SECONDS,
                )
            except (AiToEarnError, asyncio.TimeoutError):
                return False
        if not isinstance(result, dict) or result.get("status") not in ("completed", "failed"):
            return False
        if viewer_sessions.get(task_id) is not session or session["closing"]:
            return False
        if result.get("status") == "failed":
            if result.get("sessionId") != upstream_id:
                return False
            reason = "AiToEarn 报告本次授权失败"
            status = "failed"
        else:
            if result.get("sessionId") == upstream_id:
                session["completed_auth_result"] = result
            callback_at = session.setdefault("callback_at", time.monotonic())
            try:
                status, reason = await asyncio.wait_for(
                    review_authorization_evidence(result, upstream_id, item["expected_username"]),
                    timeout=AUTH_STATUS_CHECK_SECONDS,
                )
            except (AiToEarnError, asyncio.TimeoutError):
                status, reason = "syncing", "暂时无法读取本地账号授权状态"
            if viewer_sessions.get(task_id) is not session or session["closing"]:
                return False
            if status == "syncing":
                if time.monotonic() - callback_at < AUTH_BINDING_SYNC_SECONDS:
                    update_authorization_attention(
                        settings.db_path, task_id, auto_stage="binding",
                        attention_required=False, attention_reason=f"已收到授权回调，{reason}，正在等待同步…",
                    )
                    return True
                status = "awaiting_review"
        if not set_authorization_review(settings.db_path, task_id, item["attempt_count"], reason):
            return False
        if status == "failed":
            update_authorization_attention(settings.db_path, task_id, attention_reason=reason)
        await close_viewer(task_id, status)
        return True
    finally:
        session["finishing"] = False


def _get_auth_start_lock() -> asyncio.Lock:
    loop_id = id(asyncio.get_running_loop())
    lock = _auth_start_locks.get(loop_id)
    if lock is None:
        lock = asyncio.Lock()
        _auth_start_locks[loop_id] = lock
    return lock


def _is_retryable_auth_start_error(exc: Exception) -> bool:
    if not isinstance(exc, AiToEarnError):
        return False
    if exc.status_code in (429, 500, 502, 503, 504):
        return True
    msg = str(exc).lower()
    return any(marker in msg for marker in ("relay", "unavailable", "timeout", "timed out", "temporar", "连接 aitoearn 失败"))


async def _request_account_auth_with_retry(task_id: str, session: dict[str, Any]) -> dict[str, Any]:
    global _auth_start_last_at
    max_attempts = len(AUTH_START_RETRY_DELAYS) + 1
    last_exc: Exception | None = None
    for attempt in range(max_attempts):
        if viewer_sessions.get(task_id) is not session or session["closing"]:
            raise RuntimeError("session closed")
        async with _get_auth_start_lock():
            if viewer_sessions.get(task_id) is not session or session["closing"]:
                raise RuntimeError("session closed")
            wait = AUTH_START_MIN_INTERVAL_SECONDS - (time.monotonic() - _auth_start_last_at)
            if wait > 0:
                await asyncio.sleep(wait)
                if viewer_sessions.get(task_id) is not session or session["closing"]:
                    raise RuntimeError("session closed")
            _auth_start_last_at = time.monotonic()
            try:
                return await client.start_account_auth()
            except Exception as exc:
                last_exc = exc
                if attempt >= len(AUTH_START_RETRY_DELAYS) or not _is_retryable_auth_start_error(exc):
                    raise
        delay = AUTH_START_RETRY_DELAYS[attempt]
        logger.warning(
            "Auth start transient failure for task %s (attempt %d/%d): %s; retrying in %.1fs",
            task_id, attempt + 1, max_attempts, type(last_exc).__name__, delay,
        )
        await asyncio.sleep(delay)
    assert last_exc is not None
    raise last_exc



async def run_auto_login_worker(task_id: str, session: dict[str, Any]) -> None:
    creds = pending_auto_credentials.pop(task_id, None)
    try:
        if not creds or session["closing"] or viewer_sessions.get(task_id) is not session:
            if viewer_sessions.get(task_id) is session and not session["closing"]:
                await close_viewer(task_id, "canceled")
            return
        update_authorization_attention(
            settings.db_path,
            task_id,
            auto_stage="starting_browser",
            attention_required=False,
            attention_reason="正在向 AiToEarn Relay 申请授权链接…",
        )
        async with session["startup_lock"]:
            result = await _request_account_auth_with_retry(task_id, session)
            session["upstream_session_id"] = result["sessionId"]
            if viewer_sessions.get(task_id) is not session or session["closing"]:
                raise RuntimeError("session closed")
            update_authorization_attention(
                settings.db_path,
                task_id,
                auto_stage="starting_browser",
                attention_required=False,
                attention_reason="已获取授权链接，正在启动隔离浏览器…",
            )
            proxy_cfg = task_proxy_configs.get(task_id)
            task_row = get_authorization_task(settings.db_path, task_id) or {}
            workspace_id = str((creds or {}).get("workspace_id") or "")
            if workspace_id:
                # The session is handed to the workspace that owns the
                # profile, so the fingerprint must be the workspace's own.
                session["browser"].identity = workspace_id
                session["browser"].profile_dir = str(
                    cloudspace.profile_dir(settings.data_dir, workspace_id))
            else:
                identity = str(task_row.get('expected_username') or task_row.get('note') or '')
                session["browser"].identity = identity
            if proxy_cfg is not None:
                await session["browser"].start(result["url"], proxy=dict(proxy_cfg))
            else:
                await session["browser"].start(result["url"])
            if viewer_sessions.get(task_id) is not session or session["closing"] or time.monotonic() - session["activity"] >= settings.viewer_idle_seconds:
                raise RuntimeError("session expired")
            session["ready"] = True
            session["activity"] = time.monotonic()
            set_authorization_status(settings.db_path, task_id, "waiting")
        update_authorization_attention(
            settings.db_path,
            task_id,
            auto_stage="loading_login",
            attention_required=False,
            attention_reason="登录页已打开，正在识别登录表单…",
        )
        outcome: dict[str, str]
        if hasattr(session["browser"], "attempt_auto_login"):
            try:
                async with session["input_lock"]:
                    two_factor_secret = creds.get("two_factor_secret", "")
                    outcome = await asyncio.wait_for(
                        session["browser"].attempt_auto_login(
                            creds["login"], creds["password"], two_factor_secret=two_factor_secret,
                            on_stage=_stage_reporter(task_id, session),
                        ),
                        timeout=120,
                    )
            except Exception as exc:
                logger.warning("Auto login form fill interrupted for task %s: %s", task_id, type(exc).__name__)
                outcome = {"state": "needs_human", "reason": "自动填表遇到异常，已保留浏览器画面，请打开画面手动登录"}
        else:
            outcome = {"state": "needs_human", "reason": "请打开画面完成登录和授权"}
        creds.clear()
        if viewer_sessions.get(task_id) is not session or session["closing"]:
            return
        session["activity"] = time.monotonic()
        if await sync_authorization_attempt(task_id, session):
            return
        if outcome.get("state") == "syncing":
            session["syncing_since"] = time.monotonic()
            update_authorization_attention(
                settings.db_path,
                task_id,
                auto_stage="syncing",
                attention_required=False,
                attention_reason=outcome.get("reason") or "已提交登录并跳转，正在自动同步状态…",
            )
        else:
            session["human_since"] = time.monotonic()
            update_authorization_attention(
                settings.db_path,
                task_id,
                auto_stage="needs_human",
                attention_required=True,
                attention_reason=outcome.get("reason") or "需要人工处理验证码或确认授权",
            )
    except asyncio.CancelledError:
        if viewer_sessions.get(task_id) is session and not session["closing"]:
            await close_viewer(task_id, "canceled")
    except Exception as exc:
        logger.warning("Auto login worker failed for task %s: %s", task_id, type(exc).__name__)
        if viewer_sessions.get(task_id) is session and not session["closing"]:
            if session.get("ready"):
                session["human_since"] = time.monotonic()
                update_authorization_attention(
                    settings.db_path,
                    task_id,
                    auto_stage="needs_human",
                    attention_required=True,
                    attention_reason="自动登录执行异常，已保留画面，请打开画面手动操作",
                )
                return
            status = "expired" if time.monotonic() - session["activity"] >= settings.viewer_idle_seconds else "failed"
            if isinstance(exc, AiToEarnError):
                reason = "官方 Relay 服务短暂不可用，获取授权链接失败（已自动重试），请稍后重试"
            elif isinstance(exc, AuthorizationNavigationError):
                reason = str(exc)
            else:
                reason = "授权浏览器初始化失败，请重试"
            update_authorization_attention(
                settings.db_path,
                task_id,
                auto_stage="done",
                attention_required=False,
                attention_reason=reason,
            )
            await close_viewer(task_id, status)
    finally:
        if creds:
            creds.clear()
        if auto_worker_tasks.get(task_id) is asyncio.current_task():
            auto_worker_tasks.pop(task_id, None)


def _exit_label_in_use() -> set[str]:
    """Exit labels whose login browser currently holds a slot."""
    busy: set[str] = set()
    for task_id, session in list(viewer_sessions.items()):
        if session.get("closing") or session.get("slot_released"):
            continue
        label = session.get("exit_label")
        if label is None:
            item = get_authorization_task(settings.db_path, task_id)
            label = str((item or {}).get("proxy_label") or "") or "direct"
        busy.add(label)
    return busy


def schedule_auto_logins(*, force: bool = False) -> int:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return 0
    target = compute_smart_concurrency(settings.viewer_limit)["recommended"]
    started = 0
    active = sum(1 for s in viewer_sessions.values() if not s.get("slot_released"))
    if not auto_queue or active >= target:
        return 0
    global _last_auto_start_at
    now_mono = time.monotonic()
    stagger = settings.auto_stagger_seconds
    if not force and stagger > 0 and now_mono - _last_auto_start_at < stagger:
        return 0
    # One start per stagger interval: a 20-row CSV becomes a drip of real
    # sign-ins instead of ten simultaneous ones behind the same egress IP.
    budget = 1 if stagger > 0 else target
    # With pacing on, two accounts behind the same exit do not sign in at the
    # same time: wait until that exit is free and its gap since the last start
    # has passed.  stagger=0 keeps the unpaced behaviour tests rely on.
    paced = stagger > 0
    exit_gap = settings.auto_exit_gap_seconds if paced else 0.0
    busy_exits = _exit_label_in_use() if paced else set()
    while auto_queue and active < target and started < budget:
        picked: tuple[str, str] | None = None
        for _ in range(len(auto_queue)):
            task_id = auto_queue.pop(0)
            item = get_authorization_task(settings.db_path, task_id)
            if not item or item["status"] != "pending" or task_id in viewer_sessions or task_id not in pending_auto_credentials:
                _drop_auto_state(task_id)
                continue
            label = str(item.get("proxy_label") or "") or "direct"
            if paced and not force and (
                label in busy_exits
                or (exit_gap > 0 and now_mono - _last_exit_start_at.get(label, float("-inf")) < exit_gap)
            ):
                auto_queue.append(task_id)
                continue
            picked = (task_id, label)
            break
        if picked is None:
            break
        task_id, label = picked
        browser = create_viewer_browser()
        now = time.monotonic()
        viewer_issued[task_id] = now
        session = {
            "browser": browser,
            "activity": now,
            "ready": False,
            "startup_lock": asyncio.Lock(),
            "input_lock": asyncio.Lock(),
            "close_lock": asyncio.Lock(),
            "closing": False,
            "finishing": False,
            "auto_sync": True,
            "exit_label": label,
        }
        viewer_sessions[task_id] = session
        if paced:
            _last_exit_start_at[label] = now_mono
            busy_exits.add(label)
        auto_worker_tasks[task_id] = loop.create_task(run_auto_login_worker(task_id, session))
        started += 1
        active += 1
    if started:
        _last_auto_start_at = now_mono
    return started


async def _sync_active_viewer(task_id: str, session: dict[str, Any]) -> None:
    try:
        handled = await sync_authorization_attempt(task_id, session)
    except Exception as exc:
        logger.warning("Authorization check failed for task %s: %s", task_id, type(exc).__name__)
        return
    if handled or viewer_sessions.get(task_id) is not session or session["closing"] or session["finishing"]:
        return
    syncing_since = session.get("syncing_since")
    if syncing_since and time.monotonic() - syncing_since >= 20:
        session["syncing_since"] = None
        session["human_since"] = time.monotonic()
        update_authorization_attention(
            settings.db_path,
            task_id,
            auto_stage="needs_human",
            attention_required=True,
            attention_reason="尚未收到授权回调，请打开画面检查 TikTok 上的步骤",
        )


async def _sync_active_viewers_once() -> None:
    await asyncio.gather(*(
        _sync_active_viewer(task_id, session)
        for task_id, session in list(viewer_sessions.items())
        if session["ready"] and not session["closing"]
    ))
    if auto_queue:
        schedule_auto_logins()


async def sync_active_viewers():
    while True:
        await asyncio.sleep(AUTH_STATUS_POLL_SECONDS)
        await _sync_active_viewers_once()


async def _expire_idle_viewers_once() -> None:
    now = time.monotonic()
    for task_id, issued in list(viewer_issued.items()):
        if viewer_issued.get(task_id) != issued:
            continue
        if task_id in auto_queue:
            continue
        session = viewer_sessions.get(task_id)
        last = session["activity"] if session else issued
        human_since = session.get("human_since") if session else None
        if human_since:
            continue
        if now - last >= settings.viewer_idle_seconds:
            await close_viewer(task_id, "expired")


async def _release_parked_auto_once() -> int:
    """Give a batch slot back when an auto task is stuck on a human check.

    A parked browser holding a slot is the difference between a queue that
    drains and one that stops behind the first captcha.  The task keeps its
    credentials and its position; only the slot is returned.
    """
    now = time.monotonic()
    released = 0
    for task_id, session in list(viewer_sessions.items()):
        if not session.get("auto_sync") or session["closing"] or session.get("slot_released"):
            continue
        since = session.get("human_since")
        if not since or now - since < settings.auto_hold_seconds:
            continue
        if viewer_sessions.get(task_id) is not session:
            continue
        session["slot_released"] = True
        update_authorization_attention(
            settings.db_path,
            task_id,
            auto_stage="needs_human",
            attention_required=True,
            reason_code="awaiting_human",
        )
        released += 1
    return released


async def _expire_human_hold_once() -> int:
    """Close parked browsers only after the whole human window ran out."""
    now = time.monotonic()
    closed = 0
    for task_id, session in list(viewer_sessions.items()):
        if not session.get("auto_sync") or session["closing"]:
            continue
        since = session.get("human_since")
        if not since or now - since < settings.human_hold_seconds:
            continue
        if viewer_sessions.get(task_id) is not session:
            continue
        minutes = max(1, round(settings.human_hold_seconds / 60))
        update_authorization_attention(
            settings.db_path,
            task_id,
            auto_stage="needs_human",
            attention_required=True,
            reason_code="human_timeout",
            attention_reason=f"超过 {minutes} 分钟没有人处理，浏览器已关闭，可点重试重新发起",
        )
        await close_viewer(task_id, "expired", reason_code="human_timeout")
        closed += 1
    return closed


async def expire_viewers():
    while True:
        await asyncio.sleep(5)
        await _expire_idle_viewers_once()
        await _release_parked_auto_once()
        await _expire_human_hold_once()

def require_viewer_origin(request: Request):
    configured = urlsplit(settings.public_base_url)
    origin = request.headers.get("origin", "")
    expected = f"{configured.scheme}://{configured.netloc}"
    if ((configured.scheme != "https" or request.url.scheme != "https") and not settings.viewer_allow_insecure_test) or origin != expected:
        raise HTTPException(status_code=403, detail="授权画面需要可信 HTTPS 同源访问")

OPERATOR_IDLE_TAKEOVER_SECONDS = 600.0


def require_operator_session(request: Request) -> str:
    token = request.cookies.get(OPERATOR_COOKIE, "")
    if not token or token not in operator_sessions:
        # The cloud pages sign in with the device cookie instead of a viewer
        # session; same operator, so the proxy catalog is theirs to read too.
        try:
            cloud_access.require_cloud_operator(request)
        except HTTPException:
            raise HTTPException(status_code=403, detail="操作会话已失效，请重新建立会话") from None
        return "cloud:" + cloud_access.operator_name()
    operator_seen[token] = time.monotonic()
    return token


def _auth_viewer_expired(task_id: str, session: dict[str, Any] | None, last: float, now: float) -> bool:
    human_since = session.get("human_since") if session else None
    if human_since:
        return now - human_since >= settings.human_hold_seconds
    return task_id not in auto_queue and now - last >= settings.viewer_idle_seconds


def require_capability(task_id: str, capability: str, operator: str):
    expected = viewer_capabilities.get(task_id)
    session = viewer_sessions.get(task_id)
    last = session["activity"] if session else viewer_issued.get(task_id, 0)
    expired = _auth_viewer_expired(task_id, session, last, time.monotonic())
    if not expected or viewer_owners.get(task_id) != operator or expired or not secrets.compare_digest(expected, capability):
        raise HTTPException(status_code=403, detail="无权访问授权环境")



@asynccontextmanager
async def lifespan(_: FastAPI):
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    settings.media_dir.mkdir(parents=True, exist_ok=True)
    settings.thumbnail_dir.mkdir(parents=True, exist_ok=True)
    init_db(settings.db_path)
    init_warming_schema(settings.db_path)
    init_cloud_schema(settings.db_path)
    init_geo_schema(settings.db_path)
    recover_cloud(settings.db_path)
    if cloud_browser_checks.enabled():
        cloud_browser_checks.init(settings.db_path)
    cloudspace.backfill_account_handles(settings.db_path, _credential_vault())
    recover_authorization_tasks(settings.db_path)
    cloudspace.recover_batch_submissions(settings.db_path)
    viewer_capabilities.clear()
    viewer_issued.clear()
    viewer_owners.clear()
    operator_sessions.clear()
    operator_seen.clear()
    pending_auto_credentials.clear()
    retryable_auto_credentials.clear()
    task_proxy_configs.clear()
    default_proxy_state["mode"] = "subscription"
    default_proxy_state["selected_node"] = ""
    default_proxy_state["active_group"] = ""
    default_proxy_state["custom_proxy"] = None
    default_proxy_state["delays"] = {}
    auto_queue.clear()
    auto_worker_tasks.clear()
    _publish_sync_locks.clear()
    _auth_start_locks.clear()
    global publish_sync_last_run, _auth_start_last_at, _last_auto_start_at
    publish_sync_last_run = 0.0
    _auth_start_last_at = 0.0
    _last_auto_start_at = 0.0
    _last_exit_start_at.clear()
    cleanup = asyncio.create_task(expire_viewers())
    syncer = asyncio.create_task(sync_active_viewers())
    publish_syncer = asyncio.create_task(sync_publish_status_loop())
    cloud_stop = asyncio.Event()
    cloud_runner = asyncio.create_task(
        cloud_scheduler_loop(settings.db_path, settings.data_dir, stop=cloud_stop)
    )
    warming_stop = asyncio.Event()
    warmer = None
    if settings.warming_enabled:
        warmer = asyncio.create_task(
            warming_scheduler_loop(
                db_path=settings.db_path,
                data_dir=settings.data_dir,
                interval_seconds=settings.warming_interval_seconds,
                stop=warming_stop,
                max_sessions=settings.warming_max_sessions_per_tick,
            )
        )
    try:
        yield
    finally:
        cleanup.cancel()
        syncer.cancel()
        publish_syncer.cancel()
        for worker in list(auto_worker_tasks.values()):
            worker.cancel()
        auto_worker_tasks.clear()
        for creds in pending_auto_credentials.values():
            creds.clear()
        pending_auto_credentials.clear()
        for saved in retryable_auto_credentials.values():
            ep = saved.get("explicit_proxy")
            if isinstance(ep, dict):
                ep.clear()
            saved.clear()
        retryable_auto_credentials.clear()
        for proxy_cfg in task_proxy_configs.values():
            proxy_cfg.clear()
        task_proxy_configs.clear()
        if isinstance(default_proxy_state.get("custom_proxy"), dict):
            default_proxy_state["custom_proxy"].clear()
        default_proxy_state["custom_proxy"] = None
        auto_queue.clear()
        for task_id in list(viewer_sessions):
            await close_viewer(task_id, "expired")
        viewer_capabilities.clear()
        viewer_issued.clear()
        viewer_owners.clear()
        operator_sessions.clear()
        operator_seen.clear()
        cloud_stop.set()
        warming_stop.set()
        for task in (warmer, cloud_runner):
            if task is not None:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

        await cloud_browser_checks.shutdown(settings.db_path)
        await shutdown_cloud(settings.db_path)


app = FastAPI(title="AiToEarn Ops", version="0.1.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.middleware("http")
async def revalidate_static_assets(request: Request, call_next):
    """Make browsers revalidate the ops bundle after a deploy.

    Without this, Chrome heuristically caches cloud.js and keeps running the
    previous UI for hours after the container was rebuilt.
    """
    response = await call_next(request)
    if request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response
app.include_router(warming_api.router)
app.include_router(cloud_browser_checks.router)
app.include_router(cloudspace_api.router)


class AuthorizationTaskCreate(BaseModel):
    note: str = Field(default="", max_length=200)
    expected_username: str = Field(default="", max_length=24, pattern=r"^@?[A-Za-z0-9._]*$")
    proxy_server: str = Field(default="", max_length=300)
    proxy_username: str = Field(default="", max_length=160)
    proxy_password: str = Field(default="", max_length=200)
    proxy_domain: str = Field(default="", max_length=200)


class BatchAutoLoginEntry(BaseModel):
    login: str = Field(min_length=1, max_length=160)
    password: str = Field(min_length=1, max_length=200)
    note: str = Field(default="", max_length=200)
    expected_username: str = Field(default="", max_length=24, pattern=r"^@?[A-Za-z0-9._]*$")
    two_factor_secret: str = Field(default="", max_length=400)
    proxy: str = Field(default="", max_length=300)
    proxy_username: str = Field(default="", max_length=160)
    proxy_password: str = Field(default="", max_length=200)
    proxy_domain: str = Field(default="", max_length=200)
    proxy_relay: str = Field(default="", max_length=300)
    proxy_relay_username: str = Field(default="", max_length=160)
    proxy_relay_password: str = Field(default="", max_length=200)
    # Cloud v3 batch row: one exit address per line instead of a shared proxy
    # form. `exit` is `host:port:username:password`; `relay` is either the same
    # shape (optional credentials) or the name of a configured System Proxy.
    exit: str = Field(default="", max_length=320)
    relay: str = Field(default="", max_length=320)
    protocol: Literal["socks5", "http"] = "socks5"
    workspace_name: str = Field(default="", max_length=40)
    # Sign the created session into one cloud workspace's persistent profile
    # so a later warm-up run starts already logged in.
    workspace_id: str = Field(default="", max_length=80, pattern=r"^(ws_[0-9a-f]{16})?$")


class BatchAutoLoginRequest(BaseModel):
    entries: list[BatchAutoLoginEntry] = Field(min_length=1, max_length=MAX_BATCH_ROWS)


class DefaultProxyUpdate(BaseModel):
    mode: Literal["subscription", "custom"]
    node: str = Field(default="", max_length=160)
    clash_mode: Literal["", "rule", "global", "direct"] = ""
    proxy_server: str = Field(default="", max_length=300)
    proxy_username: str = Field(default="", max_length=160)
    proxy_password: str = Field(default="", max_length=200)
    proxy_domain: str = Field(default="", max_length=200)


class SubscriptionProfileCreate(BaseModel):
    name: str = Field(default="", max_length=120)
    url: str = Field(min_length=8, max_length=2000)
    route_mode: Literal["all_proxy", "full"] = "all_proxy"
    activate: bool = True


class YamlProfileSave(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    yaml: str = Field(min_length=1, max_length=5 * 1024 * 1024)
    activate: bool = False


class DraftPatch(BaseModel):
    title: str | None = Field(default=None, max_length=160)
    body: str | None = Field(default=None, max_length=1800)
    tags: list[str] | None = None
    notes: str | None = Field(default=None, max_length=3000)
    locale: Literal["es-MX", "zh-CN", "en-US"] | None = None


class AiRequest(BaseModel):
    notes: str = Field(default="", max_length=3000)
    locale: Literal["es-MX", "zh-CN", "en-US"] = "es-MX"
    tone: Literal["auto", "natural", "curiosity", "humor", "conversion"] = "auto"
    model: str | None = None
    tag_count: int = Field(default=5, ge=1, le=12)
    title: str = Field(default="", max_length=160)
    body: str = Field(default="", max_length=1800)
    tags: list[str] = Field(default_factory=list)


class PublishRequest(BaseModel):
    account_ids: list[str] = Field(min_length=1, max_length=20)
    publish_at: datetime | None = None
    privacy: Literal[
        "PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "FOLLOWER_OF_CREATOR", "SELF_ONLY"
    ] = "PUBLIC_TO_EVERYONE"
    title: str | None = Field(default=None, max_length=160)
    body: str | None = Field(default=None, max_length=1800)
    tags: list[str] | None = None


def public_draft(draft: dict[str, Any]) -> dict[str, Any]:
    item = dict(draft)
    item["media_url"] = f"{settings.public_base_url}/media/{draft['stored_filename']}"
    item["thumbnail_url"] = (
        f"{settings.public_base_url}/media/thumbnails/{draft['thumbnail_filename']}"
        if draft.get("thumbnail_filename")
        else None
    )
    return item


def require_draft(draft_id: str) -> dict[str, Any]:
    draft = get_draft(settings.db_path, draft_id)
    if draft is None:
        raise HTTPException(status_code=404, detail="素材不存在")
    return draft


def error_detail(exc: AiToEarnError) -> dict[str, Any]:
    return {
        "message": str(exc),
        "upstream": exc.payload if isinstance(exc.payload, dict) else None,
    }


def combined_caption(body: str, tags: list[str]) -> str:
    body_text = body.strip()
    tags_text = " ".join(normalize_tags(tags))
    return "\n".join(part for part in [body_text, tags_text] if part)


def aggregate_flow_status(tasks: list[dict[str, Any]]) -> str:
    if not tasks:
        return "queued"
    statuses = [int(task.get("status", 0) or 0) for task in tasks]
    if all(status == 1 for status in statuses):
        return "published"
    if all(status == 9 for status in statuses):
        return "canceled"
    if any(status == -1 for status in statuses) and all(
        status == -1 for status in statuses
    ):
        return "failed"
    if any(status in {2, 4, 7, 8} for status in statuses):
        return "publishing"
    return "queued"


def _get_publish_sync_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _publish_sync_locks.get(id(loop))
    if lock is None:
        lock = asyncio.Lock()
        _publish_sync_locks[id(loop)] = lock
    return lock


def _parse_iso_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.endswith("Z"):
        raw = f"{raw[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _normalize_match_text(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    decomposed = unicodedata.normalize("NFKD", value)
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    cleaned = re.sub(r"[^0-9a-zA-Z\u4e00-\u9fff#]+", " ", stripped.lower())
    return re.sub(r"\s+", " ", cleaned).strip()


def _build_draft_update_from_tasks(
    draft: dict[str, Any], flow_id: str, tasks: list[dict[str, Any]]
) -> dict[str, Any]:
    status = aggregate_flow_status(tasks)
    record_ids = [str(task["id"]) for task in tasks if task.get("id")]
    account_ids = list(
        dict.fromkeys(
            str(task["accountId"]) for task in tasks if task.get("accountId")
        )
    )
    work_links = [str(task["workLink"]) for task in tasks if task.get("workLink")]
    errors = [str(task["errorMsg"]) for task in tasks if task.get("errorMsg")]
    publish_times = [
        str(task["publishTime"]) for task in tasks if task.get("publishTime")
    ]
    titles = [
        str(task.get("title") or "").strip()
        for task in tasks
        if str(task.get("title") or "").strip()
    ]
    patch: dict[str, Any] = {
        "status": status,
        "publish_flow_id": flow_id,
        "work_link": work_links[0] if work_links else draft.get("work_link"),
        "publish_error": None if status == "published" else (errors[0] if errors else None),
    }
    if record_ids:
        patch["publish_record_id"] = record_ids[0]
    if account_ids and not draft.get("publish_account_ids"):
        patch["publish_account_ids_json"] = json.dumps(account_ids, ensure_ascii=False)
    if publish_times and (not draft.get("publish_at") or status == "published"):
        patch["publish_at"] = publish_times[0]
    if not (draft.get("title") or "").strip() and titles:
        patch["title"] = titles[0]
    return patch


def _draft_patch_has_changes(draft: dict[str, Any], patch: dict[str, Any]) -> bool:
    for key, value in patch.items():
        if key == "publish_account_ids_json":
            current = json.dumps(draft.get("publish_account_ids") or [], ensure_ascii=False)
            if current != value:
                return True
        elif draft.get(key) != value:
            return True
    return False


def _match_unlinked_flow_to_draft(
    flow_id: str,
    flow_records: list[dict[str, Any]],
    candidates: list[dict[str, Any]],
) -> dict[str, Any] | None:
    if not flow_records or not candidates:
        return None
    if all(int(record.get("status", 0) or 0) == 9 for record in flow_records):
        return None
    primary = flow_records[0]
    flow_type = "image" if primary.get("type") == "image" else "video"
    record_times = [
        dt
        for record in flow_records
        for field in ("createdAt", "publishTime")
        if (dt := _parse_iso_datetime(record.get(field))) is not None
    ]
    record_time = min(record_times) if record_times else None

    eligible: list[dict[str, Any]] = []
    for draft in candidates:
        if draft.get("media_type") != flow_type:
            continue
        draft_time = _parse_iso_datetime(draft.get("created_at"))
        if record_time and draft_time and record_time < draft_time - timedelta(minutes=5):
            continue
        eligible.append(draft)
    if not eligible:
        return None

    record_urls: set[str] = set()
    for record in flow_records:
        for field in ("videoUrl", "coverUrl"):
            url = str(record.get(field) or "").strip()
            if url:
                record_urls.add(url)
        for img_url in record.get("imgUrlList") or []:
            if isinstance(img_url, str) and img_url.strip():
                record_urls.add(img_url.strip())

    base = settings.public_base_url.rstrip("/")
    tier1: list[dict[str, Any]] = []
    for draft in eligible:
        draft_urls = {
            str(draft.get("publish_asset_url") or "").strip(),
            f"{base}/media/{draft['stored_filename']}",
        }
        draft_urls.discard("")
        stored_stem = Path(str(draft.get("stored_filename") or "")).stem
        draft_id_prefix = str(draft.get("id") or "")[:10]
        if (
            (draft_urls & record_urls)
            or (len(draft_id_prefix) >= 10 and draft_id_prefix in flow_id)
            or (len(stored_stem) >= 12 and stored_stem[:12] in flow_id)
        ):
            tier1.append(draft)
    if len(tier1) == 1:
        return tier1[0]
    if len(tier1) > 1:
        return None

    record_title = _normalize_match_text(primary.get("title"))
    record_desc = _normalize_match_text(primary.get("desc"))
    record_combined = f"{record_title} {record_desc}".strip()

    tier2: list[dict[str, Any]] = []
    for draft in eligible:
        draft_title = _normalize_match_text(draft.get("title"))
        draft_body = _normalize_match_text(draft.get("body"))
        title_exact = len(draft_title) >= 8 and bool(record_title) and draft_title == record_title
        body_exact = (
            len(draft_body) >= 20
            and bool(record_desc)
            and (draft_body in record_desc or (len(record_desc) >= 20 and record_desc in draft_body))
        )
        if title_exact or body_exact:
            tier2.append(draft)
    if len(tier2) == 1:
        return tier2[0]
    if len(tier2) > 1:
        return None

    scored: list[tuple[float, dict[str, Any]]] = []
    for draft in eligible:
        draft_time = _parse_iso_datetime(draft.get("created_at"))
        if record_time and draft_time and abs((record_time - draft_time).total_seconds()) > 86400:
            continue
        draft_title = _normalize_match_text(draft.get("title"))
        draft_body = _normalize_match_text(draft.get("body"))
        draft_tags = _normalize_match_text(" ".join(draft.get("tags") or []))
        draft_combined = " ".join(part for part in (draft_title, draft_body, draft_tags) if part).strip()
        title_sim = (
            SequenceMatcher(None, draft_title, record_title).ratio()
            if len(draft_title) >= 8 and len(record_title) >= 8
            else 0.0
        )
        combined_sim = (
            SequenceMatcher(None, draft_combined, record_combined).ratio()
            if len(draft_combined) >= 20 and len(record_combined) >= 20
            else 0.0
        )
        if combined_sim < 0.65:
            continue
        score = max(title_sim, combined_sim)
        if score >= 0.72:
            scored.append((score, draft))
    if not scored:
        return None
    scored.sort(key=lambda item: item[0], reverse=True)
    if len(scored) == 1 or scored[0][0] - scored[1][0] >= 0.12:
        return scored[0][1]
    return None


def _list_all_drafts() -> list[dict[str, Any]]:
    all_items: list[dict[str, Any]] = []
    offset = 0
    while True:
        items, total = list_drafts(settings.db_path, limit=200, offset=offset)
        all_items.extend(items)
        offset += len(items)
        if not items or offset >= total:
            break
    return all_items


async def sync_draft_publish_statuses(*, force: bool = False) -> int:
    """Sync in-flight draft flows and reconcile MCP-initiated publish records."""
    global publish_sync_last_run
    lock = _get_publish_sync_lock()
    async with lock:
        now = time.monotonic()
        if not force and publish_sync_last_run > 0 and (now - publish_sync_last_run) < PUBLISH_SYNC_COOLDOWN_SECONDS:
            return 0
        all_drafts = _list_all_drafts()
        in_flight = [
            draft
            for draft in all_drafts
            if draft.get("publish_flow_id") and draft.get("status") in {"queued", "publishing"}
        ]
        unlinked = [
            draft
            for draft in all_drafts
            if draft.get("status") == "draft" and not draft.get("publish_flow_id")
        ]
        if not in_flight and not unlinked:
            publish_sync_last_run = time.monotonic()
            return 0

        records: list[dict[str, Any]] = []
        try:
            records = await client.list_publish_records()
        except AiToEarnError as exc:
            logger.warning("Failed to list publish records during sync: %s", exc)

        records_by_flow: dict[str, list[dict[str, Any]]] = {}
        for record in records:
            flow_id = str(record.get("flowId") or "").strip()
            if flow_id:
                records_by_flow.setdefault(flow_id, []).append(record)

        updated_count = 0
        for draft in in_flight:
            flow_id = str(draft["publish_flow_id"])
            tasks: list[dict[str, Any]] = []
            try:
                result = await client.get_publish_flow(flow_id)
                tasks = result.get("tasks", [])
            except AiToEarnError:
                tasks = records_by_flow.get(flow_id, [])
            if not tasks:
                tasks = records_by_flow.get(flow_id, [])
            if not tasks:
                continue
            patch = _build_draft_update_from_tasks(draft, flow_id, tasks)
            if _draft_patch_has_changes(draft, patch):
                update_draft(settings.db_path, draft["id"], patch)
                updated_count += 1

        if unlinked and records_by_flow:
            claimed_flows = {
                str(draft["publish_flow_id"])
                for draft in all_drafts
                if draft.get("publish_flow_id")
            }
            claimed_records = {
                str(draft["publish_record_id"])
                for draft in all_drafts
                if draft.get("publish_record_id")
            }
            remaining_unlinked = list(unlinked)
            for flow_id, flow_records in records_by_flow.items():
                if not remaining_unlinked:
                    break
                if flow_id in claimed_flows:
                    continue
                if any(str(rec.get("id") or "") in claimed_records for rec in flow_records):
                    continue
                matched = _match_unlinked_flow_to_draft(flow_id, flow_records, remaining_unlinked)
                if matched is None:
                    continue
                patch = _build_draft_update_from_tasks(matched, flow_id, flow_records)
                if _draft_patch_has_changes(matched, patch):
                    update_draft(settings.db_path, matched["id"], patch)
                    updated_count += 1
                remaining_unlinked = [d for d in remaining_unlinked if d["id"] != matched["id"]]
                claimed_flows.add(flow_id)
                for rec in flow_records:
                    if rec.get("id"):
                        claimed_records.add(str(rec["id"]))

        publish_sync_last_run = time.monotonic()
        return updated_count


async def sync_publish_status_loop() -> None:
    """Refresh known in-flight flows and reconcile MCP publishes in background."""
    await asyncio.sleep(2)
    while True:
        try:
            await sync_draft_publish_statuses(force=True)
        except Exception as exc:
            logger.warning("Publish sync cycle failed: %s", type(exc).__name__)
        await asyncio.sleep(PUBLISH_SYNC_INTERVAL_SECONDS)


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


def _cloud_base(request: Request) -> str:
    root = request.scope.get("root_path", "").rstrip("/")
    prefix = request.headers.get("x-forwarded-prefix", "")
    if root == "/ops" or prefix == "/ops" or request.url.path.startswith("/ops/"):
        return "/ops"
    configured = urlsplit(settings.public_base_url)
    return "/ops" if request.url.netloc == configured.netloc and configured.path == "/ops" else ""


@app.get("/cloud", include_in_schema=False)
@app.get("/cloud/{space_id}", include_in_schema=False)
async def legacy_cloud(request: Request, space_id: str = "") -> RedirectResponse:
    from urllib.parse import quote

    suffix = "/" + quote(space_id, safe="") if space_id else ""
    query = "?" + request.url.query if request.url.query else ""
    return RedirectResponse(f"{_cloud_base(request)}/cloud-space{suffix}{query}")


CLOUD_PAGE_HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "frame-ancestors 'self'; object-src 'none'; base-uri 'self'",
    "Referrer-Policy": "no-referrer",
}


class CloudLoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    code: str = Field("", max_length=100)


@app.post("/api/cloud-login", status_code=204, include_in_schema=False)
def cloud_login(request: Request, body: CloudLoginIn) -> Response:
    cookies = cloud_access.device_login(request, body.username, body.code)
    response = Response(status_code=204, headers={"Cache-Control": "no-store"})
    for name, (value, lifetime) in cookies.items():
        response.set_cookie(name, value, max_age=lifetime, path=_cloud_base(request) or "/",
                            secure=True, httponly=True, samesite="strict")
    return response


@app.get("/cloud-space", include_in_schema=False)
@app.get("/cloud-space/{space_id}", include_in_schema=False)
async def cloud_page(request: Request, space_id: str = "") -> HTMLResponse:
    try:
        cloud_access.require_cloud_operator(request)
    except HTTPException as exc:
        if exc.status_code != 401 or not cloud_access.device_login_enabled():
            raise
        trusted = cloud_access.device_is_trusted(request)
        account = cloud_access.operator_name()
        passwordless = cloud_access.passwordless_login(account)
        html = (STATIC_DIR / "cloud-login.html").read_text(encoding="utf-8")
        html = html.replace("__PAIRING_HIDDEN__", "hidden" if (trusted or passwordless) else "")
        html = html.replace("__LOGIN_HINT__",
                            "输入账号即可进入，无需密码。" if passwordless else "请输入部署账号。")
        html = html.replace("__USERNAME_VALUE__", account if passwordless else "")
        return HTMLResponse(html.replace("__OPS_BASE__", _cloud_base(request)), headers=CLOUD_PAGE_HEADERS)
    html = (STATIC_DIR / "cloud.html").read_text(encoding="utf-8").replace("__OPS_BASE__", _cloud_base(request))
    return HTMLResponse(html, headers=CLOUD_PAGE_HEADERS)


@app.get("/api/health")
async def health() -> dict[str, Any]:
    return {
        "ok": True,
        "service": "aitoearn-ops",
        "data_dir": str(settings.data_dir),
        "public_base_url": settings.public_base_url,
        "ai_model": settings.ai_model,
    }


@app.get("/api/meta")
async def meta() -> dict[str, Any]:
    return {
        "ai_model": settings.ai_model,
        "max_upload_mb": round(settings.max_upload_bytes / 1024 / 1024),
        "locales": [
            {"value": "es-MX", "label": "墨西哥西语"},
            {"value": "zh-CN", "label": "简体中文"},
            {"value": "en-US", "label": "英语"},
        ],
    }


@app.post("/api/authorization-session")
async def authorization_session(request: Request, response: Response):
    require_viewer_origin(request)
    token = request.cookies.get(OPERATOR_COOKIE, "")
    if not token or token not in operator_sessions:
        token = secrets.token_urlsafe(32)
        operator_sessions.add(token)
        response.set_cookie(OPERATOR_COOKIE, token, path=urlsplit(settings.public_base_url).path.rstrip("/") or "/", secure=True, httponly=True, samesite="strict")
    response.headers["Cache-Control"] = "no-store"
    return {"ok": True}


@app.post("/api/authorization-session/capabilities")
async def authorization_session_capabilities(request: Request, response: Response) -> dict[str, Any]:
    require_viewer_origin(request)
    operator = require_operator_session(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    now = time.monotonic()
    owned: dict[str, str] = {}
    for task_id, owner in list(viewer_owners.items()):
        if owner != operator:
            continue
        cap = viewer_capabilities.get(task_id)
        if not cap:
            continue
        session = viewer_sessions.get(task_id)
        last = session["activity"] if session else viewer_issued.get(task_id, 0)
        if not _auth_viewer_expired(task_id, session, last, now):
            owned[task_id] = cap
    return {"capabilities": owned}


@app.get("/api/authorization-proxy")
async def get_authorization_proxy() -> dict[str, Any]:
    group = await _fetch_proxy_controller_group()
    nodes = [str(n) for n in group.get("all", [])] if group else []
    controller_now = str(group.get("now") or "") if group else ""
    active_group = str(group.get("group_name") or "") if group else ""
    clash_mode = str((group.get("clash_mode") if group else "") or default_proxy_state.get("clash_mode") or "rule").lower()
    group_now = dict(group.get("group_now") or {}) if group else {}
    delays: dict[str, int] = dict(default_proxy_state.get("delays") or {})
    if group and isinstance(group.get("delays"), dict):
        for k, v in group["delays"].items():
            if isinstance(v, (int, float)) and v > 0:
                delays[str(k)] = int(v)
    for grp_name, child_name in group_now.items():
        if grp_name not in delays and child_name in delays:
            delays[grp_name] = delays[child_name]
    if controller_now:
        default_proxy_state["selected_node"] = controller_now
    custom = default_proxy_state.get("custom_proxy")
    custom_label = mask_proxy_label(custom) if isinstance(custom, dict) else ""
    selected_name = controller_now or default_proxy_state.get("selected_node") or ""
    selected_delay = delays.get(selected_name) if default_proxy_state["mode"] == "subscription" else None
    profiles_snap = list_proxy_profiles(settings.proxy_config_dir)
    active_profile = next((p for p in profiles_snap["items"] if p.get("active")), None)
    mode_zh = {"rule": "规则", "global": "全局", "direct": "直连"}.get(clash_mode, "规则")
    active_label = (
        f"自定义 · {custom_label}"
        if default_proxy_state["mode"] == "custom" and custom_label
        else (f"直连模式" if clash_mode == "direct" else (f"{mode_zh} · {selected_name}" if selected_name else "默认规则代理"))
    )
    return {
        "mode": default_proxy_state["mode"],
        "clash_mode": clash_mode,
        "controller_available": group is not None,
        "active_group": active_group,
        "selected_node": selected_name,
        "selected_delay_ms": selected_delay,
        "nodes": nodes,
        "delays": delays,
        "group_now": group_now,
        "profiles_available": profiles_snap["available"],
        "active_profile_id": profiles_snap["active_id"],
        "active_profile_name": active_profile["name"] if active_profile else "",
        "profiles": profiles_snap["items"],
        "custom_proxy_label": custom_label,
        "custom_proxy_server": custom.get("server", "") if isinstance(custom, dict) else "",
        "custom_proxy_domain": custom.get("domain_pattern", "") if isinstance(custom, dict) else "",
        "custom_proxy_has_auth": bool(custom.get("username") or custom.get("password")) if isinstance(custom, dict) else False,
        "active_label": active_label,
    }


def _require_proxy_dir() -> Path:
    if not settings.proxy_config_dir.is_dir():
        raise HTTPException(status_code=503, detail="未挂载代理配置目录，无法管理 YAML 档案")
    return settings.proxy_config_dir


@app.get("/api/proxy-profiles")
async def api_list_proxy_profiles() -> dict[str, Any]:
    return list_proxy_profiles(settings.proxy_config_dir)


@app.post("/api/proxy-profiles/{profile_id}/raw")
async def api_get_proxy_profile_raw(profile_id: str, request: Request, response: Response) -> dict[str, Any]:
    require_viewer_origin(request)
    require_operator_session(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    proxy_dir = _require_proxy_dir()
    try:
        item, content = get_profile_yaml(proxy_dir, profile_id)
    except (KeyError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"item": item, "yaml": content}


@app.post("/api/proxy-profiles/subscription", status_code=201)
async def api_create_subscription_profile(
    payload: SubscriptionProfileCreate,
    request: Request,
    response: Response,
) -> dict[str, Any]:
    require_viewer_origin(request)
    require_operator_session(request)
    response.headers["Cache-Control"] = "no-store"
    proxy_dir = _require_proxy_dir()
    try:
        item = await create_subscription_profile(
            proxy_dir,
            payload.name,
            payload.url,
            route_mode=payload.route_mode,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if payload.activate:
        item, _ = render_runtime_config(proxy_dir, item["id"])
        await _reload_proxy_controller()
        default_proxy_state["mode"] = "subscription"
    return {
        "item": item,
        "profiles": list_proxy_profiles(proxy_dir),
        "proxy": await get_authorization_proxy(),
    }


@app.post("/api/proxy-profiles/yaml", status_code=201)
async def api_create_yaml_profile(
    payload: YamlProfileSave,
    request: Request,
    response: Response,
) -> dict[str, Any]:
    require_viewer_origin(request)
    require_operator_session(request)
    response.headers["Cache-Control"] = "no-store"
    proxy_dir = _require_proxy_dir()
    try:
        item = save_yaml_profile(proxy_dir, payload.name, payload.yaml)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if payload.activate:
        item, _ = render_runtime_config(proxy_dir, item["id"])
        await _reload_proxy_controller()
        default_proxy_state["mode"] = "subscription"
    return {
        "item": item,
        "profiles": list_proxy_profiles(proxy_dir),
        "proxy": await get_authorization_proxy(),
    }


@app.put("/api/proxy-profiles/{profile_id}")
async def api_update_yaml_profile(
    profile_id: str,
    payload: YamlProfileSave,
    request: Request,
    response: Response,
) -> dict[str, Any]:
    require_viewer_origin(request)
    require_operator_session(request)
    response.headers["Cache-Control"] = "no-store"
    proxy_dir = _require_proxy_dir()
    try:
        item = save_yaml_profile(proxy_dir, payload.name, payload.yaml, profile_id=profile_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if item.get("active") or payload.activate:
        item, _ = render_runtime_config(proxy_dir, item["id"])
        await _reload_proxy_controller()
        default_proxy_state["mode"] = "subscription"
    return {
        "item": item,
        "profiles": list_proxy_profiles(proxy_dir),
        "proxy": await get_authorization_proxy(),
    }


@app.post("/api/proxy-profiles/{profile_id}/sync")
async def api_sync_subscription_profile(
    profile_id: str,
    request: Request,
    response: Response,
) -> dict[str, Any]:
    require_viewer_origin(request)
    require_operator_session(request)
    response.headers["Cache-Control"] = "no-store"
    proxy_dir = _require_proxy_dir()
    try:
        item, is_active = await sync_subscription_profile(proxy_dir, profile_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if is_active:
        item, _ = render_runtime_config(proxy_dir, profile_id)
        await _reload_proxy_controller()
    return {
        "item": item,
        "profiles": list_proxy_profiles(proxy_dir),
        "proxy": await get_authorization_proxy(),
    }


@app.post("/api/proxy-profiles/{profile_id}/activate")
async def api_activate_proxy_profile(
    profile_id: str,
    request: Request,
    response: Response,
) -> dict[str, Any]:
    require_viewer_origin(request)
    require_operator_session(request)
    response.headers["Cache-Control"] = "no-store"
    proxy_dir = _require_proxy_dir()
    try:
        item, _ = render_runtime_config(proxy_dir, profile_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    await _reload_proxy_controller()
    default_proxy_state["mode"] = "subscription"
    return {
        "item": item,
        "profiles": list_proxy_profiles(proxy_dir),
        "proxy": await get_authorization_proxy(),
    }


@app.delete("/api/proxy-profiles/{profile_id}")
async def api_delete_proxy_profile(
    profile_id: str,
    request: Request,
    response: Response,
) -> dict[str, Any]:
    require_viewer_origin(request)
    require_operator_session(request)
    response.headers["Cache-Control"] = "no-store"
    proxy_dir = _require_proxy_dir()
    try:
        delete_proxy_profile(proxy_dir, profile_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"ok": True, "profiles": list_proxy_profiles(proxy_dir)}


@app.post("/api/authorization-proxy/test")
async def test_authorization_proxy_delays(request: Request, response: Response) -> dict[str, Any]:
    require_viewer_origin(request)
    require_operator_session(request)
    response.headers["Cache-Control"] = "no-store"
    delays = await _test_proxy_controller_delays()
    default_proxy_state["delays"] = delays
    payload = await get_authorization_proxy()
    payload["tested_count"] = len(delays)
    return payload


@app.put("/api/authorization-proxy")
async def update_authorization_proxy(
    payload: DefaultProxyUpdate,
    request: Request,
    response: Response,
) -> dict[str, Any]:
    require_viewer_origin(request)
    require_operator_session(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    if payload.mode == "subscription":
        if payload.node.strip():
            await _select_proxy_controller_node(payload.node.strip())
            default_proxy_state["selected_node"] = payload.node.strip()
        if payload.clash_mode:
            await _set_proxy_controller_mode(payload.clash_mode)
        if isinstance(default_proxy_state.get("custom_proxy"), dict):
            default_proxy_state["custom_proxy"].clear()
        default_proxy_state["custom_proxy"] = None
        default_proxy_state["mode"] = "subscription"
    else:
        try:
            cfg = parse_proxy_config(
                payload.proxy_server,
                payload.proxy_username,
                payload.proxy_password,
                payload.proxy_domain,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if cfg is None:
            raise HTTPException(status_code=422, detail="请填写自定义代理地址")
        if isinstance(default_proxy_state.get("custom_proxy"), dict):
            default_proxy_state["custom_proxy"].clear()
        default_proxy_state["custom_proxy"] = cfg
        default_proxy_state["mode"] = "custom"
    return await get_authorization_proxy()


@app.post("/api/authorization-tasks", status_code=201)
async def create_auth_task(payload: AuthorizationTaskCreate, request: Request, response: Response) -> dict[str, Any]:
    require_viewer_origin(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    operator = require_operator_session(request)
    try:
        explicit_proxy = parse_proxy_config(
            payload.proxy_server,
            payload.proxy_username,
            payload.proxy_password,
            payload.proxy_domain,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    effective_proxy, proxy_label = _resolve_effective_proxy(explicit_proxy)
    task_id = str(uuid4())
    item = create_authorization_task(
        settings.db_path,
        task_id,
        payload.note.strip(),
        payload.expected_username.lstrip("@"),
        proxy_label=proxy_label,
    )
    if effective_proxy is not None:
        task_proxy_configs[task_id] = effective_proxy
    capability = secrets.token_urlsafe(32)
    viewer_capabilities[item["id"]] = capability
    viewer_owners[item["id"]] = operator
    viewer_issued[item["id"]] = time.monotonic()
    return {"item": _decorate_auth_task(item), "viewer_capability": capability}


@app.post("/api/authorization-tasks/parse-document")
async def parse_auth_document(
    request: Request,
    response: Response,
    file: Annotated[UploadFile, File()],
) -> dict[str, Any]:
    require_viewer_origin(request)
    require_operator_session(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    content = await file.read()
    try:
        rows = parse_account_document(file.filename or "accounts.csv", content)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"rows": rows}


def _batch_relay(text: str) -> dict[str, Any]:
    """Resolve a batch relay line: an endpoint, or a configured System Proxy node."""
    raw = (text or "").strip()
    if "://" in raw or ":" in raw:
        relay = parse_relay_proxy(raw)
    else:
        relay = resolve_proxy_node(raw)
        if relay is None:
            raise ValueError(f"找不到已配置的中转节点 {raw}")
    if relay is None:
        raise ValueError("缺少中转地址")
    return relay


def _batch_rows_detail(errors: list[dict[str, Any]], items: list[dict[str, Any]]) -> dict[str, Any]:
    detail: dict[str, Any] = {"message": errors[0]["error"], "errors": errors}
    if items:
        detail["items"] = items
    return detail


def queue_authorization_login(
    *,
    login: str,
    password: str,
    note: str,
    expected: str = "",
    explicit_proxy: dict[str, Any] | None = None,
    two_factor_secret: str = "",
    workspace_id: str = "",
    profile_dir: str = "",
    operator: str,
    schedule: bool = True,
    persist_credentials: bool = True,
    task_id: str | None = None,
) -> dict[str, Any]:
    """Queue one auto login and return its task plus viewer capability.

    Shared by the operator batch form and the Cloud batch table so both go
    through the same queue, credential store and workspace binding.  Credentials
    stay in RAM unless the caller also enables encrypted vault storage.
    """
    effective_proxy, proxy_label = _resolve_effective_proxy(explicit_proxy)
    task_id = task_id or str(uuid4())
    item = create_authorization_task(
        settings.db_path,
        task_id,
        note,
        expected,
        auto_stage="queued",
        attention_reason="排队等待空闲并发槽位…",
        proxy_label=proxy_label,
    )
    capability = secrets.token_urlsafe(32)
    viewer_capabilities[task_id] = capability
    viewer_owners[task_id] = operator
    viewer_issued[task_id] = time.monotonic()
    pending_auto_credentials[task_id] = {
        "login": login,
        "password": password,
        "two_factor_secret": two_factor_secret,
        "workspace_id": workspace_id,
        "profile_dir": profile_dir,
    }
    retryable_auto_credentials[task_id] = {
        "login": login,
        "password": password,
        "explicit_proxy": dict(explicit_proxy) if explicit_proxy is not None else None,
        "two_factor_secret": two_factor_secret,
        "workspace_id": workspace_id,
        "profile_dir": profile_dir,
    }
    if persist_credentials:
        _save_task_credentials(task_id, login, password, explicit_proxy, two_factor_secret, workspace_id)
    if effective_proxy is not None:
        task_proxy_configs[task_id] = effective_proxy
    auto_queue.append(task_id)
    if schedule:
        schedule_auto_logins()
    return {"item": item, "viewer_capability": capability, "task_id": task_id}


@app.post("/api/authorization-tasks/batch-auto", status_code=201)
async def batch_auto_authorization(
    payload: BatchAutoLoginRequest,
    request: Request,
    response: Response,
) -> dict[str, Any]:
    require_viewer_origin(request)
    operator = require_operator_session(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    created_items: list[dict[str, Any]] = []
    row_errors: list[dict[str, Any]] = []
    parsed_entries: list[tuple[str, str, str, str, dict[str, str] | None, str]] = []
    for idx, entry in enumerate(payload.entries, start=1):
        login = entry.login.strip()
        password = entry.password
        if not login or not password:
            continue
        two_factor_secret = entry.two_factor_secret.strip()
        if two_factor_secret:
            try:
                parse_totp_secret(two_factor_secret)
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=f"第 {idx} 行 2FA 密钥无效：{exc}") from exc
        if entry.exit.strip():
            # A bad exit only fails its own line; the rest of the batch still runs.
            try:
                explicit_proxy = parse_exit_proxy(entry.exit, entry.protocol)
            except ValueError as exc:
                row_errors.append({"index": idx, "error": f"第 {idx} 行出口代理无效：{exc}"})
                continue
            if entry.relay.strip():
                try:
                    explicit_proxy["relay"] = _batch_relay(entry.relay)
                except ValueError as exc:
                    row_errors.append({"index": idx, "error": f"第 {idx} 行中转代理无效：{exc}"})
                    continue
        else:
            if entry.relay.strip():
                row_errors.append({"index": idx, "error": f"第 {idx} 行填写了中转代理但没有出口代理"})
                continue
            try:
                explicit_proxy = parse_proxy_config(
                    entry.proxy,
                    entry.proxy_username,
                    entry.proxy_password,
                    entry.proxy_domain,
                )
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=f"第 {idx} 行代理配置无效：{exc}") from exc
            relay = parse_proxy_config(
                entry.proxy_relay,
                entry.proxy_relay_username,
                entry.proxy_relay_password,
            )
            if relay is not None:
                if explicit_proxy is None:
                    raise HTTPException(status_code=422, detail=f"第 {idx} 行填写了中转代理但没有外部代理")
                explicit_proxy['relay'] = relay
        note = entry.note.strip() or login[:200]
        expected = entry.expected_username.strip().lstrip("@")
        workspace_id = entry.workspace_id.strip()
        workspace_name = entry.workspace_name.strip()
        profile_dir = ""
        if workspace_name or workspace_id:
            if workspace_name:
                # A spreadsheet row that names a workspace creates it (or reuses
                # the one with that name) and carries its external proxy with it,
                # so a later one-click start uses the same exit chain as the login.
                try:
                    workspace_id = cloudspace.find_or_create_workspace(
                        settings.db_path, name=workspace_name, platform="tiktok",
                        proxy={"type": "external", **explicit_proxy} if explicit_proxy else None,
                    )
                except ValueError as exc:
                    raise HTTPException(status_code=422, detail=f"第 {idx} 行工作区无效：{exc}") from exc
            space = cloudspace.get_space(settings.db_path, workspace_id)
            if not space:
                raise HTTPException(status_code=422, detail=f"第 {idx} 行工作区不存在：{workspace_id}")
            if space.get("status") == "running":
                raise HTTPException(
                    status_code=409,
                    detail=f"第 {idx} 行工作区 {space.get('name') or workspace_id} 正在运行，请先停止再登录",
                )
            if explicit_proxy:
                try:
                    cloudspace.update_space(settings.db_path, workspace_id, {"proxy": {"type": "external", **explicit_proxy}})
                except (ValueError, RuntimeError) as exc:
                    raise HTTPException(status_code=422, detail=f"第 {idx} 行工作区代理保存失败：{exc}") from exc
            profile_dir = str(cloudspace.profile_dir(settings.data_dir, workspace_id))
        parsed_entries.append(
            (login, password, note, expected, explicit_proxy, two_factor_secret, workspace_id, profile_dir))
    if not parsed_entries:
        if row_errors:
            raise HTTPException(status_code=400, detail=_batch_rows_detail(row_errors, []))
        raise HTTPException(status_code=422, detail="请至少填写一行有效的账号和密码")
    for (login, password, note, expected, explicit_proxy,
         two_factor_secret, workspace_id, profile_dir) in parsed_entries:
        created_items.append(queue_authorization_login(
            login=login,
            password=password,
            note=note,
            expected=expected,
            explicit_proxy=explicit_proxy,
            two_factor_secret=two_factor_secret,
            workspace_id=workspace_id,
            profile_dir=profile_dir,
            operator=operator,
            schedule=False,
        ))
    schedule_auto_logins()
    items = [{**e, "item": _decorate_auth_task(e["item"])} for e in created_items]
    if row_errors:
        # Valid rows are already queued; the 400 reports the lines that were not.
        raise HTTPException(status_code=400, detail=_batch_rows_detail(row_errors, items))
    return {"items": items, "scheduler": scheduler_snapshot()}


@app.post("/api/authorization-tasks/{task_id}/start")
async def start_authorization(task_id: str, request: Request, x_viewer_capability: str = Header(default="")) -> dict[str, Any]:
    require_viewer_origin(request)
    require_capability(task_id, x_viewer_capability, require_operator_session(request))
    item = get_authorization_task(settings.db_path, task_id)
    if (
        not item
        or item["status"] != "pending"
        or task_id in viewer_sessions
        or item.get("auto_stage") not in (None, "manual")
    ):
        raise HTTPException(status_code=409, detail="任务不可启动")
    if len(viewer_sessions) >= settings.viewer_limit:
        raise HTTPException(status_code=429, detail="授权环境已达并发上限")
    browser = create_viewer_browser()
    saved_creds = _load_task_credentials(task_id) or {}
    workspace_id = str(saved_creds.get("workspace_id") or "")
    if workspace_id:
        browser.identity = workspace_id
        browser.profile_dir = str(cloudspace.profile_dir(settings.data_dir, workspace_id))
    session = {"browser": browser, "activity": time.monotonic(), "ready": False, "startup_lock": asyncio.Lock(), "input_lock": asyncio.Lock(), "close_lock": asyncio.Lock(), "closing": False, "finishing": False, "auto_sync": False}
    viewer_sessions[task_id] = session
    try:
        async with session["startup_lock"]:
            result = await _request_account_auth_with_retry(task_id, session)
            session["upstream_session_id"] = result["sessionId"]
            if viewer_sessions.get(task_id) is not session or session["closing"]:
                raise RuntimeError("session closed")
            proxy_cfg = task_proxy_configs.get(task_id)
            if proxy_cfg is not None:
                await browser.start(result["url"], proxy=dict(proxy_cfg))
            else:
                await browser.start(result["url"])
            if viewer_sessions.get(task_id) is not session or session["closing"] or time.monotonic() - session["activity"] >= settings.viewer_idle_seconds:
                raise RuntimeError("session expired")
            session["ready"] = True
            item = set_authorization_status(settings.db_path, task_id, "waiting")
    except asyncio.CancelledError:
        if viewer_sessions.get(task_id) is session:
            await close_viewer(task_id, "failed")
        raise
    except Exception as exc:
        if viewer_sessions.get(task_id) is session:
            status = "expired" if time.monotonic() - session["activity"] >= settings.viewer_idle_seconds else "failed"
            await close_viewer(task_id, status)
        if isinstance(exc, AiToEarnError):
            detail = "官方 Relay 服务短暂不可用，获取授权链接失败（已自动重试），请稍后重试"
        elif isinstance(exc, AuthorizationNavigationError):
            detail = str(exc)
        else:
            detail = "授权浏览器初始化失败，请重试"
        raise HTTPException(status_code=502, detail=detail) from None
    return {"item": _decorate_auth_task(item)}


@app.post("/api/authorization-tasks/{task_id}/auto-login")
async def auto_login_authorization(
    task_id: str,
    request: Request,
    x_viewer_capability: str = Header(default=""),
) -> dict[str, Any]:
    """Run the auto-login pass against an already-open viewer session.

    This is the button in the remote viewer.  It reuses the same credential
    store and the same non-bypassing login routine as the batch worker.
    """
    require_viewer_origin(request)
    session = require_viewer(task_id, x_viewer_capability, require_operator_session(request))
    item = get_authorization_task(settings.db_path, task_id)
    if item is None or item["status"] != "waiting":
        raise HTTPException(status_code=409, detail="任务当前不在等待授权状态")
    if session.get("auto_login_running"):
        raise HTTPException(status_code=409, detail="自动登录正在执行")
    saved = pending_auto_credentials.get(task_id) or _load_task_credentials(task_id)
    session["auto_login_running"] = True
    try:
        update_authorization_attention(
            settings.db_path,
            task_id,
            auto_stage="opening_login_form",
            attention_required=False,
            attention_reason="正在检测当前页面并打开登录表单…",
        )
        async with session["input_lock"]:
            require_viewer(task_id, x_viewer_capability, require_operator_session(request))
            if viewer_sessions.get(task_id) is not session or session["closing"]:
                raise HTTPException(status_code=409, detail="授权环境已关闭")
            if saved:
                outcome = await session["browser"].attempt_auto_login(
                    saved["login"], saved["password"],
                    two_factor_secret=saved.get("two_factor_secret", ""),
                    on_stage=_stage_reporter(task_id, session),
                )
            else:
                outcome = await session["browser"].attempt_auto_login(
                    "", "", fill_credentials=False, on_stage=_stage_reporter(task_id, session)
                )
        if viewer_sessions.get(task_id) is not session or session["closing"]:
            raise HTTPException(status_code=409, detail="授权环境已关闭")
        session["activity"] = time.monotonic()
        if await sync_authorization_attempt(task_id, session):
            return {"outcome": outcome, "item": get_authorization_task(settings.db_path, task_id)}
        if outcome.get("state") == "syncing":
            update_authorization_attention(
                settings.db_path,
                task_id,
                auto_stage="syncing",
                attention_required=False,
                attention_reason=outcome.get("reason") or "已提交登录并跳转，正在自动同步状态…",
            )
        else:
            update_authorization_attention(
                settings.db_path,
                task_id,
                auto_stage="needs_human",
                attention_required=True,
                attention_reason=outcome.get("reason") or "需要人工处理验证码或确认授权",
            )
        return {"outcome": outcome, "item": get_authorization_task(settings.db_path, task_id)}
    except HTTPException:
        raise
    except Exception as exc:
        logger.warning("Manual auto-login failed for task %s: %s", task_id, type(exc).__name__)
        if viewer_sessions.get(task_id) is session and not session["closing"]:
            update_authorization_attention(
                settings.db_path,
                task_id,
                auto_stage="needs_human",
                attention_required=True,
                attention_reason="自动登录执行异常，请打开画面手动操作",
            )
        raise HTTPException(status_code=502, detail="自动登录执行异常，请查看授权画面") from None
    finally:
        session["auto_login_running"] = False
        if saved:
            saved.clear()


@app.post("/api/authorization-tasks/{task_id}/retry")
async def retry_authorization(task_id: str, request: Request, response: Response):
    require_viewer_origin(request)
    operator = require_operator_session(request)
    owner = viewer_owners.get(task_id)
    if owner is not None and owner != operator:
        raise HTTPException(status_code=403, detail="无权访问授权环境")
    # A previous attempt can leave a stuck viewer/worker behind.  For a task
    # that is already expired/failed/canceled, retry should reclaim it instead
    # of refusing with "授权环境尚未关闭".  An actively waiting viewer stays
    # protected: the operator must close it first.
    if task_id in viewer_sessions:
        current = get_authorization_task(settings.db_path, task_id)
        if current and (
            current["status"] in ("expired", "failed", "canceled")
            or current.get("attention_required")
        ):
            try:
                await asyncio.wait_for(close_viewer(task_id, "canceled"), timeout=25)
            except asyncio.TimeoutError:
                raise HTTPException(status_code=409, detail="授权环境关闭超时，请稍后再试") from None
        if task_id in viewer_sessions:
            raise HTTPException(status_code=409, detail="授权环境尚未关闭")
    saved = retryable_auto_credentials.get(task_id) or _load_task_credentials(task_id)
    auto_restarted = False
    if saved:
        # Rehydrate the in-memory cache so repeated retries avoid another
        # decrypt, while the encrypted vault remains the source of truth.
        saved_workspace = str(saved.get("workspace_id") or "")
        saved_profile_dir = (
            str(cloudspace.profile_dir(settings.data_dir, saved_workspace)) if saved_workspace else "")
        retryable_auto_credentials[task_id] = {
            "login": saved["login"],
            "password": saved["password"],
            "explicit_proxy": dict(saved["explicit_proxy"]) if isinstance(saved.get("explicit_proxy"), dict) else None,
            "two_factor_secret": saved.get("two_factor_secret", ""),
            "workspace_id": saved_workspace,
            "profile_dir": saved_profile_dir,
        }
        explicit_proxy = dict(saved["explicit_proxy"]) if isinstance(saved.get("explicit_proxy"), dict) else None
        effective_proxy, proxy_label = _resolve_effective_proxy(explicit_proxy)
        item = retry_authorization_task(
            settings.db_path,
            task_id,
            auto_stage="queued",
            attention_reason="排队等待空闲并发槽位…",
            proxy_label=proxy_label,
        )
        if item is None:
            raise HTTPException(status_code=409, detail="任务不可重试")
        pending_auto_credentials[task_id] = {
            "login": saved["login"],
            "password": saved["password"],
            "two_factor_secret": saved.get("two_factor_secret", ""),
            "workspace_id": saved_workspace,
            "profile_dir": saved_profile_dir,
        }
        if effective_proxy is not None:
            task_proxy_configs[task_id] = effective_proxy
        else:
            task_proxy_configs.pop(task_id, None)
        if task_id not in auto_queue:
            auto_queue.append(task_id)
        auto_restarted = True
    else:
        effective_proxy, proxy_label = _resolve_effective_proxy(None)
        item = retry_authorization_task(settings.db_path, task_id, proxy_label=proxy_label)
        if item is None:
            raise HTTPException(status_code=409, detail="任务不可重试")
        if effective_proxy is not None:
            task_proxy_configs[task_id] = effective_proxy
        else:
            task_proxy_configs.pop(task_id, None)
    capability = secrets.token_urlsafe(32)
    viewer_capabilities[task_id] = capability
    viewer_owners[task_id] = operator
    viewer_issued[task_id] = time.monotonic()
    if auto_restarted:
        # An operator pressing retry asked for this row now, not in 4 seconds.
        schedule_auto_logins(force=True)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return {"item": _decorate_auth_task(item), "viewer_capability": capability, "auto_restarted": auto_restarted}


def require_viewer(task_id: str, capability: str, operator: str):
    require_capability(task_id, capability, operator)
    session = viewer_sessions.get(task_id)
    if not session or not session["ready"]:
        raise HTTPException(status_code=403, detail="授权环境不可用")
    return session


@app.post("/api/authorization-tasks/{task_id}/viewer/attach")
async def attach_viewer(task_id: str, request: Request, response: Response):
    """Re-attach a window left open across a retry.

    A retry closes the old browser and issues a new capability; the window
    still holds the old token and would otherwise stay black forever.
    """
    require_viewer_origin(request)
    operator = require_operator_session(request)
    owner = viewer_owners.get(task_id)
    if owner != operator:
        idle = time.monotonic() - operator_seen.get(owner or "", 0.0)
        if owner and owner in operator_sessions and idle < OPERATOR_IDLE_TAKEOVER_SECONDS:
            raise HTTPException(status_code=403, detail="无权访问授权环境")
        # Single-operator deployment: a restart or a lost cookie drops the
        # owning token, and the waiting window would otherwise be
        # unreachable. Claim it only when that token is gone for good.
        viewer_owners[task_id] = operator
    session = viewer_sessions.get(task_id)
    capability = viewer_capabilities.get(task_id)
    if session is None or not capability or session.get("closing"):
        raise HTTPException(status_code=409, detail="画面已关闭或不可访问")
    require_capability(task_id, capability, operator)
    response.headers["Cache-Control"] = "no-store"
    return {"viewer_capability": capability}


@app.post("/api/authorization-tasks/{task_id}/viewer/frame")
async def viewer_frame(task_id: str, request: Request, x_viewer_capability: str = Header(default="")):
    require_viewer_origin(request)
    session = require_viewer(task_id, x_viewer_capability, require_operator_session(request))
    try:
        frame = await session["browser"].screenshot()
    except Exception:
        if viewer_sessions.get(task_id) is session:
            await close_viewer(task_id, "failed")
        raise HTTPException(status_code=502, detail="授权画面不可用") from None
    require_viewer(task_id, x_viewer_capability, require_operator_session(request))
    if viewer_sessions.get(task_id) is not session or session["closing"]:
        raise HTTPException(status_code=403, detail="授权环境不可用")
    return Response(frame, media_type="image/jpeg", headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Content-Type-Options": "nosniff"})


@app.post("/api/authorization-tasks/{task_id}/viewer/input")
async def viewer_input(task_id: str, request: Request, action: dict[str, Any], x_viewer_capability: str = Header(default="")):
    require_viewer_origin(request)
    session = require_viewer(task_id, x_viewer_capability, require_operator_session(request))
    try:
        async with session["input_lock"]:
            require_viewer(task_id, x_viewer_capability, require_operator_session(request))
            result = await session["browser"].input(action)
    except HTTPException:
        raise
    except ValueError:
        raise HTTPException(status_code=422, detail="无效操作") from None
    except Exception:
        if viewer_sessions.get(task_id) is session:
            await close_viewer(task_id, "failed")
        raise HTTPException(status_code=502, detail="授权环境不可用") from None
    require_viewer(task_id, x_viewer_capability, require_operator_session(request))
    session["activity"] = time.monotonic()
    hit = (result or {}).get("hit")
    return {"ok": True, "hit": hit} if hit else {"ok": True}


@app.post("/api/authorization-tasks/{task_id}/finish")
async def finish_authorization(task_id: str, request: Request, x_viewer_capability: str = Header(default="")):
    require_viewer_origin(request)
    session = require_viewer(task_id, x_viewer_capability, require_operator_session(request))
    async with session["input_lock"]:
        require_viewer(task_id, x_viewer_capability, require_operator_session(request))
    # Older tabs can still request an immediate check. Pending sessions stay open.
    item = get_authorization_task(settings.db_path, task_id)
    await sync_authorization_attempt(task_id, session)
    current = get_authorization_task(settings.db_path, task_id)
    if not current or current["attempt_count"] != item["attempt_count"] or current["status"] in ("canceled", "expired"):
        raise HTTPException(status_code=409, detail="授权尝试已结束")
    return {"item": _decorate_auth_task(current)}


def _account_identity(account: dict[str, Any]) -> str:
    username = account.get("account")
    identity = f"@{username[:64]}" if isinstance(username, str) and username else "用户名未知"
    uid = account.get("uid")
    if isinstance(uid, str) and uid:
        identity += f"，平台 UID：{uid[:128]}"
    return identity


async def review_authorization_evidence(
    result: dict[str, Any], session_id: str, expected: str,
) -> tuple[Literal["syncing", "awaiting_review", "completed"], str]:
    # The self-hosted status route forwards the official session result. Its
    # account IDs are official IDs, which correspond to local relayAccountRef.
    if result.get("sessionId") != session_id or result.get("status") != "completed" or result.get("requiresSelection", False) is not False:
        return "awaiting_review", "授权会话状态或格式无法确认"
    ids = []
    if "accountId" in result:
        ids.append(result["accountId"])
    if "accountIds" in result:
        if not isinstance(result["accountIds"], list):
            return "awaiting_review", "授权账号信息格式无法确认"
        ids.extend(result["accountIds"])
    if "accounts" in result:
        if not isinstance(result["accounts"], list) or any(not isinstance(row, dict) for row in result["accounts"]):
            return "awaiting_review", "授权账号信息格式无法确认"
        ids.extend(row.get("accountId") for row in result["accounts"])
    if not ids or any(not isinstance(ref, str) or not ref for ref in ids) or len(set(ids)) != 1:
        return "awaiting_review", "授权账号缺失或存在多个结果"
    accounts = await client.list_accounts()
    matches = [account for account in accounts if account.get("relayAccountRef") == ids[0]]
    if not matches:
        return "syncing", "本地账号映射尚未出现"
    if len(matches) != 1 or matches[0].get("type") != "tiktok" or not isinstance(matches[0].get("id"), str) or not matches[0]["id"]:
        return "awaiting_review", "本地账号映射不唯一或平台不符"
    account = matches[0]
    username = account.get("account")
    if type(account.get("status")) is not int or account["status"] != 1 or not isinstance(username, str) or not username:
        return "syncing", "本地账号信息或授权状态暂不可用"
    if expected and username.casefold() != expected.casefold():
        return "awaiting_review", "本次授权的账号与预期用户名不符"
    auth_status = await client.account_auth_status(account["id"])
    if not isinstance(auth_status, dict) or type(auth_status.get("status")) is not int or auth_status["status"] != 1:
        return "syncing", "本地账号授权状态不可用或无法确认"
    return "completed", f"绑定成功：{_account_identity(account)}，本地授权状态正常"


@app.post("/api/authorization-tasks/{task_id}/cancel")
async def cancel_authorization(task_id: str, request: Request, x_viewer_capability: str = Header(default="")):
    require_viewer_origin(request)
    operator = require_operator_session(request)
    if x_viewer_capability:
        require_capability(task_id, x_viewer_capability, operator)
    elif task_id in viewer_owners and viewer_owners.get(task_id) != operator:
        # Allow terminating orphaned sessions from a closed tab, while keeping
        # active viewer screens protected by capability + session binding.
        pass
    item = get_authorization_task(settings.db_path, task_id)
    if item is None:
        raise HTTPException(status_code=404, detail="授权任务不存在")
    if task_id in viewer_sessions and not viewer_sessions[task_id]["ready"] and not viewer_sessions[task_id].get("auto_sync"):
        raise HTTPException(status_code=409, detail="授权环境正在启动")
    return {"item": await close_viewer(task_id, "canceled")}


@app.delete("/api/authorization-tasks/{task_id}")
async def remove_authorization_task(task_id: str, request: Request):
    require_viewer_origin(request)
    require_operator_session(request)
    item = get_authorization_task(settings.db_path, task_id)
    if item is None:
        raise HTTPException(status_code=404, detail="授权任务不存在")
    if task_id in viewer_sessions or item["status"] in ("pending", "waiting"):
        await close_viewer(task_id, "canceled")
    _drop_auto_state(task_id, clear_retryable=True)
    delete_authorization_task(settings.db_path, task_id)
    return {"ok": True}



def _decorate_auth_task(item: dict[str, Any]) -> dict[str, Any]:
    session = viewer_sessions.get(item["id"])
    left = None
    if session and session.get("human_since"):
        left = max(0, int(settings.human_hold_seconds - (time.monotonic() - session["human_since"])))
    item["human_seconds_left"] = left
    item["outcome"] = describe(item, left)
    return item


@app.get("/api/authorization-tasks")
async def authorization_tasks() -> dict[str, Any]:
    queue_positions = {tid: idx for idx, tid in enumerate(auto_queue, start=1)}
    items = list_authorization_tasks(settings.db_path)
    for item in items:
        pos = queue_positions.get(item["id"])
        if pos is not None:
            item["queue_position"] = pos
        _decorate_auth_task(item)
    return {"items": items, "scheduler": scheduler_snapshot()}


@app.get("/api/authorization-tasks/{task_id}")
async def authorization_task(task_id: str) -> dict[str, Any]:
    item = get_authorization_task(settings.db_path, task_id)
    if item is None:
        raise HTTPException(status_code=404, detail="授权任务不存在")
    return {"item": _decorate_auth_task(item)}


@app.get("/api/accounts")
async def accounts() -> dict[str, Any]:
    try:
        items = await client.list_accounts()
    except AiToEarnError as exc:
        raise HTTPException(status_code=exc.status_code, detail=error_detail(exc)) from exc
    return {
        "items": [item for item in items if item.get("type") == "tiktok"],
        "unsupported": [item for item in items if item.get("type") != "tiktok"],
    }


@app.get("/api/drafts")
async def drafts(
    q: str = Query(default="", max_length=200),
    type: Literal["", "video", "image"] = "",
    status: Literal[
        "", "draft", "queued", "publishing", "published", "failed", "canceled"
    ] = "",
    limit: int = Query(default=60, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> dict[str, Any]:
    try:
        await sync_draft_publish_statuses(force=False)
    except Exception as exc:
        logger.warning("On-read draft publish sync failed: %s", type(exc).__name__)
    items, total = list_drafts(
        settings.db_path,
        query=q.strip(),
        media_type=type,
        status=status,
        limit=limit,
        offset=offset,
    )
    return {"items": [public_draft(item) for item in items], "total": total}


@app.get("/api/drafts/{draft_id}")
async def draft_detail(draft_id: str) -> dict[str, Any]:
    draft = require_draft(draft_id)
    if draft.get("status") in {"queued", "publishing"} or (
        draft.get("status") == "draft" and not draft.get("publish_flow_id")
    ):
        try:
            await sync_draft_publish_statuses(force=False)
            draft = require_draft(draft_id)
        except Exception as exc:
            logger.warning("On-read draft detail sync failed: %s", type(exc).__name__)
    return public_draft(draft)


@app.post("/api/drafts", status_code=201)
async def upload_draft(
    file: Annotated[UploadFile, File()],
    title: Annotated[str, Form()] = "",
    notes: Annotated[str, Form()] = "",
    locale: Annotated[str, Form()] = "es-MX",
) -> dict[str, Any]:
    if locale not in {"es-MX", "zh-CN", "en-US"}:
        raise HTTPException(status_code=422, detail="不支持的语言")
    try:
        staged = await stage_upload(
            file.file,
            file.filename or "upload",
            file.content_type,
            settings.data_dir,
            settings.max_upload_bytes,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    duplicate = get_draft_by_hash(settings.db_path, staged.sha256)
    if duplicate is not None:
        staged.temp_path.unlink(missing_ok=True)
        return {"item": public_draft(duplicate), "duplicate": True}

    draft_id = uuid4().hex
    stored_filename, thumbnail_filename = commit_media(
        staged, settings.media_dir, settings.thumbnail_dir
    )
    media_path = settings.media_dir / stored_filename
    thumbnail_path = settings.thumbnail_dir / f"{draft_id}.jpg"
    width, height, duration = await inspect_media(
        media_path, staged.media_type, thumbnail_path
    )
    if staged.media_type == "video" and thumbnail_path.exists():
        final_thumb = settings.thumbnail_dir / f"{staged.sha256[:24]}.jpg"
        thumbnail_path.replace(final_thumb)
        thumbnail_filename = final_thumb.name

    clean_title = title.strip()[:160] or Path(staged.original_filename).stem[:160]
    item = insert_draft(
        settings.db_path,
        {
            "id": draft_id,
            "original_filename": staged.original_filename,
            "stored_filename": stored_filename,
            "thumbnail_filename": thumbnail_filename,
            "mime_type": staged.mime_type,
            "media_type": staged.media_type,
            "size_bytes": staged.size_bytes,
            "sha256": staged.sha256,
            "width": width,
            "height": height,
            "duration_seconds": duration,
            "title": clean_title,
            "notes": notes.strip()[:3000],
            "locale": locale,
        },
    )
    return {"item": public_draft(item), "duplicate": False}


@app.patch("/api/drafts/{draft_id}")
async def patch_draft(draft_id: str, payload: DraftPatch) -> dict[str, Any]:
    require_draft(draft_id)
    values: dict[str, Any] = {}
    data = payload.model_dump(exclude_unset=True)
    for key in ("title", "body", "notes", "locale"):
        if key in data:
            values[key] = (data[key] or "").strip()
    if "tags" in data:
        values["tags_json"] = json.dumps(
            normalize_tags(data["tags"] or []), ensure_ascii=False
        )
    item = update_draft(settings.db_path, draft_id, values)
    if item is None:
        raise HTTPException(status_code=404, detail="素材不存在")
    return public_draft(item)


@app.delete("/api/drafts/{draft_id}")
async def remove_draft(draft_id: str) -> dict[str, Any]:
    item = delete_draft(settings.db_path, draft_id)
    if item is None:
        raise HTTPException(status_code=404, detail="素材不存在")
    return {"deleted": True, "id": draft_id}


@app.post("/api/drafts/{draft_id}/ai")
async def generate_copy(draft_id: str, payload: AiRequest) -> dict[str, Any]:
    draft = require_draft(draft_id)
    model = payload.model or settings.ai_model
    image_urls: list[str] = []
    if draft["media_type"] == "video":
        media_path = settings.media_dir / draft["stored_filename"]
        if media_path.is_file():
            frames = await extract_video_frames(
                media_path,
                settings.thumbnail_dir,
                draft["sha256"][:24],
                draft.get("duration_seconds"),
            )
            image_urls = [
                f"{settings.public_base_url}/media/thumbnails/{frame.name}"
                for frame in frames
            ]
    if not image_urls and draft.get("thumbnail_filename"):
        image_urls = [
            f"{settings.public_base_url}/media/thumbnails/{draft['thumbnail_filename']}"
        ]
    if not image_urls and draft["media_type"] == "image":
        image_urls = [
            f"{settings.public_base_url}/media/{draft['stored_filename']}"
        ]
    try:
        result = await client.generate_copy(
            model=model,
            filename=draft["original_filename"],
            media_type=draft["media_type"],
            image_urls=image_urls,
            duration_seconds=draft.get("duration_seconds"),
            width=draft.get("width"),
            height=draft.get("height"),
            notes=payload.notes or draft.get("notes", ""),
            locale=payload.locale,
            tone=payload.tone,
            tag_count=payload.tag_count,
            existing_title=payload.title or draft.get("title", ""),
            existing_body=payload.body or draft.get("body", ""),
            existing_tags=payload.tags or draft.get("tags", []),
        )
    except AiToEarnError as exc:
        raise HTTPException(status_code=exc.status_code, detail=error_detail(exc)) from exc
    update_draft(
        settings.db_path,
        draft_id,
        {
            "last_ai_model": model,
            "notes": payload.notes[:3000],
            "locale": payload.locale,
            "ai_visual_summary": result.get("visual_summary", ""),
            "ai_title_options_json": json.dumps(
                result.get("titles", []), ensure_ascii=False
            ),
            "ai_frame_count": result.get("frame_count", 0),
        },
    )
    return result


@app.post("/api/drafts/{draft_id}/publish")
async def publish_draft(draft_id: str, payload: PublishRequest) -> dict[str, Any]:
    draft = require_draft(draft_id)
    if draft.get("status") in {"queued", "publishing"}:
        raise HTTPException(status_code=409, detail="该素材已有发布任务正在处理中")

    title = payload.title if payload.title is not None else draft.get("title", "")
    body = payload.body if payload.body is not None else draft.get("body", "")
    tags = payload.tags if payload.tags is not None else draft.get("tags", [])
    title = title.strip()
    body = body.strip()
    tags = normalize_tags(tags)
    if not title and not body:
        raise HTTPException(status_code=422, detail="请先填写标题或正文")

    try:
        available = await client.list_accounts()
    except AiToEarnError as exc:
        raise HTTPException(status_code=exc.status_code, detail=error_detail(exc)) from exc
    account_map = {item["id"]: item for item in available}
    selected = []
    for account_id in dict.fromkeys(payload.account_ids):
        account = account_map.get(account_id)
        if account is None:
            raise HTTPException(status_code=422, detail=f"账号不存在：{account_id}")
        if account.get("type") != "tiktok":
            raise HTTPException(status_code=422, detail="当前版本只开放 TikTok 账号")
        selected.append(account)
    if draft["media_type"] == "image" and len(payload.account_ids) > 0:
        raise HTTPException(
            status_code=422,
            detail="TikTok 图文发布至少需要 2 张图片；当前版本先支持视频发布",
        )

    media_url = draft.get("publish_asset_url")
    if not media_url:
        media_path = settings.media_dir / draft["stored_filename"]
        if not media_path.is_file():
            raise HTTPException(status_code=422, detail="素材文件不存在，请重新上传")
        try:
            asset = await client.upload_publish_asset(
                media_path,
                draft["original_filename"],
                draft.get("mime_type"),
            )
        except AiToEarnError as exc:
            update_draft(
                settings.db_path,
                draft_id,
                {"status": "failed", "publish_error": str(exc)},
            )
            raise HTTPException(
                status_code=exc.status_code, detail=error_detail(exc)
            ) from exc
        media_url = asset["url"]
        update_draft(
            settings.db_path,
            draft_id,
            {"publish_asset_id": asset["id"], "publish_asset_url": media_url},
        )

    flow_id = f"ops-{draft_id[:10]}-{uuid4().hex[:12]}"
    publish_at = payload.publish_at or datetime.now(timezone.utc)
    if publish_at.tzinfo is None:
        publish_at = publish_at.replace(tzinfo=timezone.utc)
    caption_body = combined_caption(body, tags)
    items = []
    for account in selected:
        items.append(
            {
                "platform": "tiktok",
                "accountId": account["id"],
                "option": {
                    "privacy_level": payload.privacy,
                    "source": "FILE_UPLOAD",
                    "is_aigc": False,
                },
            }
        )
    flow_body = {
        "flowId": flow_id,
        "content": {
            "title": title,
            "body": caption_body,
            "media": [{"url": media_url, "options": {}}],
        },
        "publishAt": publish_at.isoformat(),
        "items": items,
    }
    update_draft(
        settings.db_path,
        draft_id,
        {
            "title": title,
            "body": body,
            "tags_json": json.dumps(tags, ensure_ascii=False),
            "publish_flow_id": flow_id,
            "publish_account_ids_json": json.dumps([a["id"] for a in selected]),
            "publish_at": publish_at.isoformat(),
            "publish_error": None,
            "work_link": None,
            "status": "queued",
            "updated_at": utc_now(),
        },
    )
    try:
        result = await client.create_publish_flow(flow_body)
    except AiToEarnError as exc:
        update_draft(
            settings.db_path,
            draft_id,
            {"status": "failed", "publish_error": str(exc)},
        )
        raise HTTPException(status_code=exc.status_code, detail=error_detail(exc)) from exc
    returned_flow_id = str(result.get("flowId") or flow_id)
    item = update_draft(
        settings.db_path,
        draft_id,
        {
            "publish_flow_id": returned_flow_id,
            "status": aggregate_flow_status(result.get("tasks", [])),
        },
    )
    assert item is not None
    return {"item": public_draft(item), "flow": result}


@app.post("/api/drafts/{draft_id}/refresh")
async def refresh_publish_status(draft_id: str) -> dict[str, Any]:
    draft = require_draft(draft_id)
    flow_id = draft.get("publish_flow_id")
    if not flow_id:
        try:
            await sync_draft_publish_statuses(force=True)
        except Exception as exc:
            logger.warning("Forced reconcile during refresh failed: %s", type(exc).__name__)
        draft = require_draft(draft_id)
        flow_id = draft.get("publish_flow_id")
    if not flow_id:
        raise HTTPException(status_code=409, detail="该素材还没有发布任务")
    try:
        result = await client.get_publish_flow(flow_id)
    except AiToEarnError as flow_error:
        try:
            records = await client.list_publish_records()
        except AiToEarnError:
            raise HTTPException(
                status_code=flow_error.status_code,
                detail=error_detail(flow_error),
            ) from flow_error
        matching_records = [
            record for record in records if record.get("flowId") == flow_id
        ]
        if not matching_records:
            raise HTTPException(
                status_code=flow_error.status_code,
                detail=error_detail(flow_error),
            ) from flow_error
        result = {"tasks": matching_records, "records": matching_records}
    tasks = result.get("tasks", [])
    patch = _build_draft_update_from_tasks(draft, str(flow_id), tasks)
    item = update_draft(
        settings.db_path,
        draft_id,
        patch,
    )
    assert item is not None
    return {"item": public_draft(item), "flow": result}


@app.api_route("/media/thumbnails/{filename}", methods=["GET", "HEAD"])
async def thumbnail(filename: str) -> FileResponse:
    if "/" in filename or "\\" in filename:
        raise HTTPException(status_code=404)
    path = settings.thumbnail_dir / filename
    if not path.is_file():
        raise HTTPException(status_code=404)
    return FileResponse(path, headers={"Cache-Control": "public, max-age=31536000, immutable"})


@app.api_route("/media/{filename}", methods=["GET", "HEAD"])
async def media(filename: str) -> FileResponse:
    if "/" in filename or "\\" in filename:
        raise HTTPException(status_code=404)
    path = settings.media_dir / filename
    if not path.is_file():
        raise HTTPException(status_code=404)
    return FileResponse(path, headers={"Cache-Control": "public, max-age=31536000"})

