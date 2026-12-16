"""Authenticated workspace, remote browser and script endpoints."""
from __future__ import annotations

import asyncio
import json
import os
import re
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import AliasChoices, BaseModel, Field, ValidationError
from playwright.async_api import Error as BrowserError
from starlette.concurrency import run_in_threadpool

from app import cloud_browser, cloudspace, geoip, rpa_schema
from app.automations import platform_of, runnable
from app.cloud_access import require_cloud_operator
from app.cloud_network import (
    normalize_proxy,
    public_workspace,
    resolve_proxy_node,
    system_proxy_catalog,
    test_system_proxy,
)
from app.cloud_proxy_routes import ProxyRouteError
from app.db import connect, get_authorization_task

router = APIRouter(prefix="/api/cloud-spaces", tags=["cloud-spaces"], dependencies=[Depends(require_cloud_operator)])
NO_CACHE = {"Cache-Control": "no-store"}


def _paths() -> tuple[Path, Path]:
    from app.config import settings
    return settings.db_path, settings.data_dir


def _public(space: dict[str, Any]) -> dict[str, Any]:
    """Workspace payload plus the live session state of its saved profile."""
    data = public_workspace(space)
    data["expires_at"] = cloud_browser.session_expires_at(space["id"])
    data["login"] = cloudspace.login_state(_paths()[1], space["id"], space["platform"])
    return data


def _space_or_404(space_id: str) -> dict[str, Any]:
    space = cloudspace.get_space(_paths()[0], space_id)
    if space is None:
        raise HTTPException(404, "workspace not found")
    return space


class SpaceIn(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=80)
    platform: Literal["tiktok", "facebook"] | None = None
    proxy: dict[str, Any] | None = None
    viewport: dict[str, int] | None = None
    timeout_seconds: int | None = Field(None, strict=True, validation_alias=AliasChoices("timeout_seconds", "timeoutSeconds"))


def _changes(body: SpaceIn, previous: dict[str, Any] | None = None) -> dict[str, Any]:
    changes = body.model_dump(exclude_unset=True)
    if "name" in changes or previous is None:
        name = (changes.get("name") or "").strip()
        if not name:
            raise HTTPException(400, "Enter a workspace name")
        changes["name"] = name
    if "platform" in changes and changes["platform"] is None:
        raise HTTPException(400, "Select a platform")
    if "timeout_seconds" in changes:
        timeout = changes["timeout_seconds"]
        if not (timeout is not None and 300 <= timeout <= 21600 and timeout % 60 == 0):
            if not previous or timeout != previous["timeout_seconds"]:
                raise HTTPException(400, "Session duration must be a whole number from 5 to 360 minutes")
    if "viewport" in changes:
        view = changes["viewport"] or {}
        if set(view) != {"width", "height"} or not (320 <= view["width"] <= 3840 and 240 <= view["height"] <= 2160):
            raise HTTPException(400, "Invalid browser viewport")
    if "proxy" in changes:
        try:
            changes["proxy"] = normalize_proxy(changes["proxy"], previous.get("proxy") if previous else None)
        except ValueError:
            raise HTTPException(400, "Invalid or unavailable workspace proxy. Check the network settings.") from None
    return changes


class LaunchIn(BaseModel, extra="forbid"):
    action: Literal["start", "restart"]
    request_id: str = Field(min_length=1, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")
    changes: SpaceIn


class ExecutionIn(BaseModel):
    script_id: str = Field(min_length=1, validation_alias=AliasChoices("script_id", "scriptKey"))
    params: dict[str, Any] = Field(default_factory=dict, validation_alias=AliasChoices("params", "input"))

    def validated(self, space: dict[str, Any]) -> dict[str, Any]:
        try:
            params = rpa_schema.validate_cloud_input(self.script_id, self.params)
        except rpa_schema.SchemaError as exc:
            raise HTTPException(400, str(exc)) from None
        if platform_of(self.script_id) != space["platform"]:
            raise HTTPException(400, "This script requires a workspace for the same platform")
        return params


class ScheduleIn(ExecutionIn):
    name: str | None = Field(None, max_length=80)
    kind: Literal["one_time", "once", "cron"] = "one_time"
    at: str = Field("", max_length=64, validation_alias=AliasChoices("at", "runAt"))
    cron: str = Field("", max_length=100, validation_alias=AliasChoices("cron", "expression"))
    timezone: str = Field("UTC", max_length=100)

    def fields(self, space: dict[str, Any]) -> dict[str, Any]:
        name = self.name.strip() if self.name is not None else None
        if name == "":
            raise HTTPException(400, "Enter a schedule name")
        fields = dict(script_id=self.script_id, params=self.validated(space), kind="one_time" if self.kind == "once" else self.kind,
                      at=self.at, cron=self.cron, timezone_name=self.timezone)
        if name is not None:
            fields["name"] = name
        return fields


class TabIn(BaseModel):
    session_id: str = Field(max_length=64)
    action: str = Field(max_length=20)
    page_id: str = Field("", max_length=64)
    url: str = Field("", max_length=4096)


class InputIn(BaseModel, extra="allow"):
    session_id: str = Field(max_length=64)
    page_id: str = Field(max_length=64)
    type: str = Field(max_length=12)


@router.get("/rpa/scripts")
def list_scripts() -> dict[str, Any]:
    return {"scripts": [{
        "script_id": script_id, "version": record.get("version", ""), "name": record.get("name", ""),
        "description": record.get("description", ""), "platform": platform_of(script_id), "runnable": runnable(script_id),
        "defaults": rpa_schema.cloud_defaults(script_id), "input_schema": record.get("inputSchema", {}),
    } for script_id, record in rpa_schema.scripts().items()]}


@router.get("/rpa/executions")
def list_all_executions(page: int = Query(1, ge=1), pageSize: int = Query(20, ge=1, le=100)) -> dict[str, Any]:
    return cloudspace.list_executions(_paths()[0], page=page, page_size=pageSize)


@router.get("/proxies")
async def system_proxies(response: Response) -> dict[str, Any]:
    response.headers.update(NO_CACHE)
    return await system_proxy_catalog()


@router.post("/proxies/{proxy_id}/test")
async def system_proxy_test(proxy_id: str, response: Response) -> dict[str, Any]:
    response.headers.update(NO_CACHE)
    try:
        return await test_system_proxy(proxy_id)
    except ProxyRouteError as exc:
        raise _route_error(exc) from None


def _route_error(exc: ProxyRouteError) -> HTTPException:
    return HTTPException(exc.status_code, {"code": exc.code, "message": str(exc)})


_GEO_SLOTS = asyncio.Semaphore(4)


async def _country_of(host: str) -> dict[str, Any] | None:
    async with _GEO_SLOTS:
        return await geoip.locate(_paths()[0], host)


async def _attach_countries(spaces: list[dict[str, Any]]) -> None:
    """Add country to the exit and relay hops, so a card reads `SG · 23.177.152.31`."""
    jobs: list[tuple[dict[str, Any], str, str]] = []
    for space in spaces:
        network = space.get("network")
        if not isinstance(network, dict):
            continue
        exit_value = str(network.get("exit") or "").split("/")[0]
        host = exit_value.rsplit(":", 1)[0] if exit_value.count(":") == 1 else exit_value
        if host:
            jobs.append((network, "exit", host))
        relay_host = str(network.get("relay_host") or "")
        if relay_host:
            jobs.append((network, "relay", relay_host))
    if not jobs:
        return
    found = await asyncio.gather(*(_country_of(host) for _, _, host in jobs))
    for (network, kind, _host), result in zip(jobs, found):
        if not isinstance(result, dict):
            continue
        if kind == "exit":
            network["exit_country"] = result.get("country_code") or ""
            network["exit_country_name"] = result.get("country") or ""
        else:
            network["relay_ip"] = result.get("address") or ""
            network["relay_country"] = result.get("country_code") or ""
            network["relay_country_name"] = result.get("country") or ""


@router.get("")
async def list_workspaces() -> dict[str, Any]:
    spaces = [_public(space) for space in cloudspace.list_spaces(_paths()[0])]
    await _attach_countries(spaces)
    return {"spaces": spaces}


@router.post("", status_code=201)
def create_workspace(body: SpaceIn) -> dict[str, Any]:
    return _public(cloudspace.create_space(_paths()[0], **_changes(body)))


class WorkspaceBatchIn(BaseModel, extra="forbid", hide_input_in_errors=True):
    request_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    names: list[str] = Field(min_length=1, max_length=50)
    proxy: dict[str, Any] | None = None


@router.post("/batch-create", status_code=201)
def batch_create_workspaces(response: Response, payload: Any = Body(None)) -> dict[str, Any]:
    response.headers.update(NO_CACHE)
    try:
        body = WorkspaceBatchIn.model_validate(payload)
    except ValidationError:
        raise HTTPException(422, "请求应包含 1–50 个工作区名称", headers=NO_CACHE) from None
    names = [name.strip() for name in body.names]
    if any(not 1 <= len(name) <= 80 for name in names):
        raise HTTPException(422, "每个工作区名称需要 1–80 个字符", headers=NO_CACHE)
    if len({name.casefold() for name in names}) != len(names):
        raise HTTPException(422, "同一批次的工作区名称不能重复", headers=NO_CACHE)
    proxy = None
    if body.proxy is not None:
        try:
            proxy = normalize_proxy(body.proxy)
        except ValueError:
            raise HTTPException(400, "Invalid or unavailable workspace proxy. Check the network settings.", headers=NO_CACHE) from None
    try:
        ids = cloudspace.create_workspace_batch(_paths()[0], body.request_id, names, proxy=proxy)
    except cloudspace.WorkspaceBatchConflict:
        raise HTTPException(409, "请求标识已用于另一批工作区", headers=NO_CACHE) from None
    return {"workspaces": [
        {"id": space_id, "name": name} for space_id, name in zip(ids, names)
    ]}


@router.get("/stats")
async def workspace_stats(
    response: Response,
    window: Literal["today", "7d", "30d"] = "7d",
    platform: Literal["tiktok", "facebook"] | None = None,
) -> dict[str, Any]:
    response.headers.update(NO_CACHE)
    stats = cloudspace.space_stats(_paths()[0], window=window, platform=platform)
    await _attach_row_countries(stats.get("rows") or [])
    return stats


async def _attach_row_countries(rows: list[dict[str, Any]]) -> None:
    """Put the country on each table row's exit, same lookup as the cards."""
    jobs: list[tuple[dict[str, Any], str]] = []
    for row in rows:
        exit_value = str(row.get("exit") or "").split("/")[0]
        host = exit_value.rsplit(":", 1)[0] if exit_value.count(":") == 1 else exit_value
        if host and row.get("exit_country") is None:
            jobs.append((row, host))
    if not jobs:
        return
    found = await asyncio.gather(*(_country_of(host) for _, host in jobs))
    for (row, _host), result in zip(jobs, found):
        if isinstance(result, dict):
            row["exit_country"] = result.get("country_code") or ""
            row["exit_country_name"] = result.get("country") or ""


@router.get("/{space_id}")
def get_workspace(space_id: str) -> dict[str, Any]:
    return _public(_space_or_404(space_id))


@router.patch("/{space_id}")
async def update_workspace(space_id: str, body: SpaceIn) -> dict[str, Any]:
    async with cloudspace._space_lock(space_id):
        previous = _space_or_404(space_id)
        changes = _changes(body, previous)
        try:
            return _public(cloudspace.update_space(_paths()[0], space_id, changes))
        except KeyError:
            raise HTTPException(404, "workspace not found") from None
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from None


@router.delete("/{space_id}")
async def delete_workspace(space_id: str) -> dict[str, str]:
    async with cloudspace._space_lock(space_id):
        try:
            cloudspace.archive_space(_paths()[0], space_id)
        except KeyError:
            raise HTTPException(404, "workspace not found") from None
        except RuntimeError as exc:
            raise HTTPException(409, str(exc)) from None
    return {"deleted": space_id}


@router.post("/{space_id}/start")
async def start_workspace(space_id: str) -> dict[str, Any]:
    db_path, data_dir = _paths()
    try:
        return await cloudspace.start_space(db_path, data_dir, space_id)
    except KeyError:
        raise HTTPException(404, "workspace not found") from None
    except ProxyRouteError as exc:
        raise _route_error(exc) from None
    except RuntimeError as exc:
        raise HTTPException(502, str(exc)) from None


@router.post("/{space_id}/launch")
async def launch_workspace(space_id: str, request: Request) -> dict[str, Any]:
    try:
        body = LaunchIn.model_validate(await request.json())
    except ValueError:
        raise HTTPException(422, "Invalid workspace launch request") from None
    path, data_dir = _paths()
    try:
        return await cloudspace.launch_space(
            path, data_dir, space_id, action=body.action, request_id=body.request_id,
            changes=body.changes.model_dump(exclude_unset=True),
            validate=lambda current: _changes(body.changes, current),
        )
    except KeyError:
        raise HTTPException(404, "workspace not found") from None
    except cloudspace.LaunchConflict as exc:
        raise HTTPException(409, str(exc)) from None
    except ProxyRouteError as exc:
        raise _route_error(exc) from None
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(502, "Could not launch the workspace. Refresh its state and retry.") from None


@router.post("/{space_id}/stop")
async def stop_workspace(space_id: str) -> dict[str, Any]:
    _space_or_404(space_id)
    return await cloudspace.stop_space(_paths()[0], space_id)


@router.get("/{space_id}/session")
async def session(space_id: str, response: Response) -> dict[str, Any] | None:
    _space_or_404(space_id)
    response.headers.update(NO_CACHE)
    return cloud_browser.session_state(space_id)


def _browser_error(exc: Exception) -> HTTPException:
    if isinstance(exc, BrowserError):
        return HTTPException(502, "Browser operation failed. Check the page or reconnect.")
    return HTTPException(400 if isinstance(exc, ValueError) else 409, str(exc))


BROWSER_ERRORS = (ValueError, BrowserError, cloud_browser.SessionUnavailable, cloud_browser.TabUnavailable, cloud_browser.AutomationBusy)


@router.post("/{space_id}/tabs")
async def tabs(space_id: str, body: TabIn) -> dict[str, Any]:
    _space_or_404(space_id)
    try:
        if body.action == "channels":
            url = os.getenv("OPS_CLOUD_CHANNELS_URL", "").strip()
            if not url:
                raise HTTPException(503, "The administrator has not configured the AiToEarn channels entry")
            return await cloud_browser.tab_action(space_id, body.session_id, "create", url=url)
        action = "create" if body.action == "new" else body.action
        return await cloud_browser.tab_action(space_id, body.session_id, action, body.page_id, body.url)
    except BROWSER_ERRORS as exc:
        raise _browser_error(exc) from None


@router.post("/{space_id}/input", status_code=204)
async def browser_input(space_id: str, body: InputIn) -> Response:
    _space_or_404(space_id)
    try:
        await cloud_browser.send_input(space_id, body.session_id, body.page_id, body.model_dump(exclude={"session_id", "page_id"}))
    except BROWSER_ERRORS as exc:
        raise _browser_error(exc) from None
    return Response(status_code=204)


def _frame_page(space_id: str, session_id: str, page_id: str) -> Any:
    _space_or_404(space_id)
    if space_id not in cloudspace.LIVE:
        raise HTTPException(409, "workspace is not running")
    if not session_id and not page_id:  # authenticated legacy stream clients
        return None
    try:
        return cloud_browser.selected_page(space_id, session_id, page_id)
    except BROWSER_ERRORS as exc:
        raise _browser_error(exc) from None


@router.get("/{space_id}/dom-diag")
async def dom_diag(space_id: str) -> dict[str, Any]:
    try:
        return await cloudspace.dom_diag(space_id)
    except LookupError:
        raise HTTPException(status_code=409, detail="workspace is not running")


@router.get("/{space_id}/dom-snapshot")
async def dom_snapshot(space_id: str) -> dict[str, Any]:
    try:
        return await cloudspace.dom_snapshot(space_id)
    except LookupError:
        raise HTTPException(status_code=409, detail="workspace is not running")


@router.get("/{space_id}/dom-probe")
async def dom_probe(space_id: str) -> dict[str, Any]:
    _space_or_404(space_id)
    try:
        return await cloudspace.dom_probe(space_id)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from None


@router.get("/{space_id}/egress")
async def egress(space_id: str) -> dict[str, Any]:
    _space_or_404(space_id)
    if space_id not in cloudspace.LIVE:
        raise HTTPException(status_code=409, detail="workspace is not running")
    return await cloudspace.measure_egress(_paths()[0], space_id)


@router.get("/{space_id}/screenshot")
async def screenshot(space_id: str, full: bool = False, session_id: str = "", page_id: str = "") -> Response:
    page = _frame_page(space_id, session_id, page_id)
    try:
        data = (await page.screenshot(type="jpeg", quality=70, full_page=full, timeout=5000) if page is not None
                else await cloudspace.screenshot(_paths()[0], space_id, full_page=full))
        if page is not None:
            _frame_page(space_id, session_id, page_id)
    except (RuntimeError, BrowserError) as exc:
        raise _browser_error(exc) from None
    return Response(data, media_type="image/jpeg", headers=NO_CACHE)


@router.get("/{space_id}/stream")
async def live_stream(space_id: str, session_id: str = "", page_id: str = "") -> StreamingResponse:
    page = _frame_page(space_id, session_id, page_id)
    return StreamingResponse(cloudspace.stream_jpeg(space_id, page=page), headers={**NO_CACHE, "X-Accel-Buffering": "no"},
                             media_type="multipart/x-mixed-replace; boundary=frame")


def _execution_or_404(space_id: str, execution_id: str, *, include_items: bool = False) -> dict[str, Any]:
    _space_or_404(space_id)
    row = cloudspace.get_execution(_paths()[0], execution_id, include_items=include_items)
    if row is None or row["space_id"] != space_id:
        raise HTTPException(404, "execution not found")
    return row


@router.post("/{space_id}/rpa/executions", status_code=202)
async def run_script(space_id: str, body: ExecutionIn) -> dict[str, Any]:
    path, data_dir = _paths()
    params = body.validated(_space_or_404(space_id))
    try:
        execution = cloudspace.create_execution(path, space_id=space_id, script_id=body.script_id, params=params)
    except KeyError:
        raise HTTPException(404, "workspace not found") from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from None
    cloudspace.launch_execution(path, data_dir, execution["id"])
    return {"execution_id": execution["id"], "status": "queued"}


@router.get("/{space_id}/rpa/executions")
def list_space_executions(space_id: str, page: int = Query(1, ge=1), pageSize: int = Query(20, ge=1, le=100), status: str = "") -> dict[str, Any]:
    _space_or_404(space_id)
    return cloudspace.list_executions(_paths()[0], space_id=space_id, page=page, page_size=pageSize, status=status)


@router.get("/{space_id}/rpa/executions/{execution_id}")
def execution_detail(space_id: str, execution_id: str) -> dict[str, Any]:
    """One snapshot of the execution report and its stored items."""
    return _execution_or_404(space_id, execution_id, include_items=True)


@router.post("/{space_id}/rpa/executions/{execution_id}/stop")
async def cancel_execution(space_id: str, execution_id: str) -> dict[str, Any]:
    _execution_or_404(space_id, execution_id)
    return await cloudspace.stop_execution(_paths()[0], execution_id)


@router.get("/{space_id}/rpa/schedules")
def list_space_schedules(space_id: str) -> dict[str, Any]:
    _space_or_404(space_id)
    return {"schedules": cloudspace.list_schedules(_paths()[0], space_id=space_id)}


def _schedule_or_404(space_id: str, schedule_id: str) -> dict[str, Any]:
    _space_or_404(space_id)
    schedule = cloudspace.get_schedule(_paths()[0], schedule_id)
    if schedule is None or schedule["space_id"] != space_id:
        raise HTTPException(404, "schedule not found")
    return schedule


@router.post("/{space_id}/rpa/schedules", status_code=201)
def create_space_schedule(space_id: str, body: ScheduleIn) -> dict[str, Any]:
    fields = body.fields(_space_or_404(space_id))
    try:
        return cloudspace.create_schedule(_paths()[0], space_id=space_id, **fields)
    except KeyError:
        raise HTTPException(404, "workspace not found") from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


@router.put("/{space_id}/rpa/schedules/{schedule_id}")
def update_space_schedule(space_id: str, schedule_id: str, body: ScheduleIn) -> dict[str, Any]:
    _schedule_or_404(space_id, schedule_id)
    try:
        return cloudspace.update_schedule(_paths()[0], schedule_id, **body.fields(_space_or_404(space_id)))
    except KeyError:
        raise HTTPException(404, "schedule not found") from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


@router.post("/{space_id}/rpa/schedules/{schedule_id}/{action}")
async def schedule_action(space_id: str, schedule_id: str, action: Literal["pause", "resume", "run"]) -> dict[str, Any]:
    _schedule_or_404(space_id, schedule_id)
    path, data_dir = _paths()
    try:
        if action != "run":
            return cloudspace.toggle_schedule(path, schedule_id, action == "resume")
        execution_id = cloudspace.fire_schedule(path, schedule_id)
    except KeyError:
        raise HTTPException(404, "schedule or workspace not found") from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from None
    if execution_id is None:
        raise HTTPException(404, "schedule not found")
    cloudspace.launch_execution(path, data_dir, execution_id)
    return {"execution_id": execution_id, "status": "queued"}


@router.delete("/{space_id}/rpa/schedules/{schedule_id}")
def delete_scoped_schedule(space_id: str, schedule_id: str) -> dict[str, Any]:
    _schedule_or_404(space_id, schedule_id)
    return delete_space_schedule(schedule_id)


@router.delete("/rpa/schedules/{schedule_id}")
def delete_space_schedule(schedule_id: str) -> dict[str, Any]:
    if not cloudspace.delete_schedule(_paths()[0], schedule_id):
        raise HTTPException(404, "schedule not found")
    return {"deleted": schedule_id}


class BatchLoginRow(BaseModel):
    """One line of the Cloud batch table.

    ``exit`` is ``host:port:username:password`` and is required; ``relay`` is the
    same shape without credentials or a configured node name, and stays optional
    with no relay added when the cell is empty.
    """

    account: str = Field(min_length=1, max_length=160)
    password: str = Field(min_length=1, max_length=200)
    totp: str = Field(default="", max_length=400)
    relay: str = Field(default="", max_length=300)
    exit: str = Field(default="", max_length=320)
    protocol: Literal["socks5", "http"] = "socks5"
    workspace_id: str = Field(default="", max_length=40)
    workspace_name: str = Field(default="", max_length=40)


class BatchLoginRequest(BaseModel, extra="forbid"):
    rows: list[BatchLoginRow] = Field(min_length=1, max_length=50)


class BatchSubmission(BaseModel):
    submission_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    rows: list[dict[str, Any]] = Field(min_length=1, max_length=50)


def _batch_row_config(row: BatchLoginRow) -> tuple[dict[str, Any], str] | tuple[str, str]:
    from app.proxy_bridge import parse_exit_proxy, parse_relay_proxy
    from app.totp import parse_totp_secret

    if not row.account.strip():
        return "account", "请填写账号"
    if not row.password:
        return "password", "请填写密码"
    if not row.exit.strip():
        return "exit", "缺少出口代理（host:port:用户名:密码）"
    try:
        explicit = parse_exit_proxy(row.exit, row.protocol)
    except ValueError:
        return "exit", "出口代理无效，请检查主机、端口及认证信息"
    if row.relay.strip():
        try:
            relay = parse_relay_proxy(row.relay)
        except ValueError:
            node = resolve_proxy_node(row.relay)
            if node is None:
                return "relay", "中转代理无效：需要 host:port[:用户名:密码]，或一个已配置的节点名"
            relay = {**node, "name": row.relay.strip()}
        if relay is not None:
            explicit["relay"] = relay
    secret = row.totp.strip()
    if secret:
        try:
            parse_totp_secret(secret)
        except ValueError:
            return "totp", "2FA 密钥无效，请检查 Base32 或 otpauth 配置"
    return explicit, secret


def _queue_batch_row(path: Path, data_dir: Path, row: BatchLoginRow,
                     explicit: dict[str, Any], secret: str, *, task_id: str | None = None) -> dict[str, Any]:
    from app.main import queue_authorization_login

    workspace_id = row.workspace_id.strip()
    try:
        if row.workspace_name.strip():
            workspace_id = cloudspace.find_or_create_workspace(
                path, name=row.workspace_name.strip(), platform="tiktok",
                proxy={"type": "external", **explicit})
        if workspace_id:
            space = cloudspace.get_space(path, workspace_id)
            if space is None:
                return {"status": "failed", "error": "工作区不存在"}
            if space.get("status") == "running":
                return {"status": "failed", "error": "工作区正在运行，请先停止再登录"}
            # The row's exit/relay is what the login browser uses; it must also
            # become the workspace's saved proxy so a later start uses the same chain.
            if explicit:
                try:
                    cloudspace.update_space(path, workspace_id, {"proxy": {"type": "external", **explicit}})
                except (ValueError, RuntimeError) as exc:
                    return {"status": "failed", "error": str(exc) or "工作区代理保存失败"}
        created = queue_authorization_login(
            login=row.account.strip(), password=row.password, note=row.account.strip(),
            explicit_proxy=explicit, two_factor_secret=secret, workspace_id=workspace_id,
            profile_dir=str(cloudspace.profile_dir(data_dir, workspace_id)) if workspace_id else "",
            operator="cloud-batch", schedule=False, persist_credentials=task_id is None, task_id=task_id,
        )
    except Exception:
        if task_id and get_authorization_task(path, task_id):
            return {"status": "queued", "task_id": task_id, "workspace_id": workspace_id, "error": ""}
        return {"status": "failed", "error": "无法创建登录任务"}
    return {"status": "queued", "task_id": created["task_id"], "workspace_id": workspace_id, "error": ""}


def _batch_result(items: list[dict[str, Any]]) -> dict[str, Any]:
    return {"items": items, "queued": sum(item["status"] == "queued" for item in items)}


def _legacy_batch_login(payload: BatchLoginRequest) -> dict[str, Any]:
    path, data_dir = _paths()
    items = []
    for index, row in enumerate(payload.rows, start=1):
        config, detail = _batch_row_config(row)
        result = {"status": "failed", "error": detail} if isinstance(config, str) else (
            _queue_batch_row(path, data_dir, row, config, detail)
        )
        items.append({"index": index, **result})
    return _batch_result(items)


@router.get("/batch-login/submissions/{submission_id}")
def batch_login_receipt(submission_id: str, response: Response) -> dict[str, Any]:
    response.headers.update(NO_CACHE)
    with connect(_paths()[0]) as conn:
        record = conn.execute("SELECT items_json FROM cloud_batch_submissions WHERE id = ?", (submission_id,)).fetchone()
    if record is None:
        raise HTTPException(404, "没有收到这次提交", headers=NO_CACHE)
    return _batch_result(json.loads(record["items_json"]))


@router.post("/batch-login")
async def batch_login(response: Response, body: Any = Body(None)) -> dict[str, Any]:
    from app.main import schedule_auto_logins

    response.headers.update(NO_CACHE)
    try:
        if isinstance(body, dict) and "submission_id" in body:
            payload = BatchSubmission.model_validate(body)
            result = await run_in_threadpool(_submit_batch_login, payload)
        else:
            payload = BatchLoginRequest.model_validate(body)
            result = await run_in_threadpool(_legacy_batch_login, payload)
    except ValidationError:
        raise HTTPException(422, "提交格式无效，单次需要 1–50 行", headers=NO_CACHE) from None
    if result["queued"]:
        schedule_auto_logins()
    return result


def _submit_batch_login(payload: BatchSubmission) -> dict[str, Any]:
    """Claim the submission before queueing. Receipts only contain IDs and outcomes."""
    row_ids = [raw.get("row_id") for raw in payload.rows]
    if any(not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{32}", key) for key in row_ids) or len(set(row_ids)) != len(row_ids):
        raise HTTPException(400, "行标识缺失或重复")

    path, data_dir = _paths()
    items = [{"row_id": key, "status": "pending", "task_id": str(uuid4())} for key in row_ids]
    with connect(path) as conn:
        claimed = conn.execute("INSERT OR IGNORE INTO cloud_batch_submissions VALUES (?, ?)",
                               (payload.submission_id, json.dumps(items))).rowcount
        if not claimed:
            record = conn.execute("SELECT items_json FROM cloud_batch_submissions WHERE id = ?",
                                  (payload.submission_id,)).fetchone()
            stored = json.loads(record["items_json"])
            if [item["row_id"] for item in stored] != row_ids:
                raise HTTPException(409, "提交标识已用于另一份行清单")
            return _batch_result(stored)

    def save_receipt() -> None:
        with connect(path) as conn:
            conn.execute("UPDATE cloud_batch_submissions SET items_json = ? WHERE id = ?",
                         (json.dumps(items, ensure_ascii=False), payload.submission_id))

    prepared = []
    for item, raw in zip(items, payload.rows):
        try:
            row = BatchLoginRow.model_validate(raw)
        except ValidationError as exc:
            field = exc.errors(include_input=False)[0]["loc"][0]
            item.update(status="failed", field=field, error="此字段为空、过长或格式不正确")
            continue
        config, detail = _batch_row_config(row)
        if isinstance(config, str):
            item.update(status="failed", field=config, error=detail)
        else:
            prepared.append((item, row, config, detail))
    if len(prepared) != len(items):
        for item in items:
            item.pop("task_id")
        for item, *_ in prepared:
            item.update(status="failed", error="表格存在校验错误，本行尚未入队")
        save_receipt()
        return _batch_result(items)

    for item, row, config, secret in prepared:
        task_id = item.pop("task_id")
        item.update(_queue_batch_row(path, data_dir, row, config, secret, task_id=task_id))
        save_receipt()
    return _batch_result(items)
