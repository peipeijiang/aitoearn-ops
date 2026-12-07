"""HTTP surface for cloud workspaces.

Shape mirrors the vendor's Cloud Space API where the behaviour is the same
(``/cloud-spaces/{id}``, ``/cloud-spaces/rpa/scripts``,
``/cloud-spaces/{id}/rpa/executions``), so a script written against the vendor
contract can be pointed at this deployment without being rewritten.
"""
from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field

from app import cloudspace, rpa_schema
from app.automations import platform_of, runnable

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/cloud-spaces", tags=["cloud-spaces"])
_background: set[asyncio.Task] = set()


def _spawn(coro) -> None:
    task = asyncio.create_task(coro)
    _background.add(task)
    task.add_done_callback(_background.discard)


def _paths() -> tuple[Path, Path]:
    """Store path and data root; monkeypatched in tests."""
    from app.config import settings

    return settings.db_path, Path(settings.data_dir)


def _space_or_404(space_id: str) -> dict[str, Any]:
    space = cloudspace.get_space(_paths()[0], space_id)
    if space is None:
        raise HTTPException(status_code=404, detail="workspace not found")
    return space


class SpaceIn(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    platform: Literal["tiktok", "facebook"] = "tiktok"
    proxy: dict[str, Any] | None = None
    viewport: dict[str, int] | None = None
    home_url: str | None = None


class ExecutionIn(BaseModel):
    script_id: str = Field(min_length=1)
    params: dict[str, Any] = Field(default_factory=dict)
    trigger: Literal["manual", "schedule"] = "manual"


class ScheduleIn(BaseModel):
    script_id: str = Field(min_length=1)
    params: dict[str, Any] = Field(default_factory=dict)
    kind: Literal["one_time", "cron"] = "one_time"
    at: str = ""
    cron: str = ""


@router.get("/rpa/scripts")
def list_scripts() -> dict[str, Any]:
    """The three vendor presets, verbatim, with runnable flags."""
    return {
        "scripts": [
            {
                "script_id": script_id,
                "version": record.get("version", ""),
                "name": record.get("name", ""),
                "description": record.get("description", ""),
                "platform": platform_of(script_id),
                "runnable": runnable(script_id),
                "defaults": rpa_schema.defaults(script_id),
                "input_schema": record.get("inputSchema", {}),
            }
            for script_id, record in rpa_schema.scripts().items()
        ]
    }


@router.get("/rpa/executions")
def list_all_executions(page: int = Query(1, ge=1), pageSize: int = Query(20, ge=1, le=100)) -> dict[str, Any]:
    return cloudspace.list_executions(_paths()[0], page=page, page_size=pageSize)


@router.get("")
def list_workspaces() -> dict[str, Any]:
    return {"spaces": cloudspace.list_spaces(_paths()[0])}


@router.post("", status_code=201)
def create_workspace(body: SpaceIn) -> dict[str, Any]:
    db_path, _ = _paths()
    space = cloudspace.create_space(
        db_path, name=body.name, platform=body.platform,
        proxy=body.proxy, viewport=body.viewport, home_url=body.home_url,
    )
    return space


@router.get("/{space_id}")
def get_workspace(space_id: str) -> dict[str, Any]:
    return _space_or_404(space_id)


@router.post("/{space_id}/start")
async def start_workspace(space_id: str) -> dict[str, Any]:
    db_path, data_dir = _paths()
    _space_or_404(space_id)
    try:
        return await cloudspace.start_space(db_path, data_dir, space_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="workspace not found") from None
    except Exception as exc:  # noqa: BLE001 - the browser error is the answer
        raise HTTPException(status_code=502, detail=str(exc)[:300]) from exc


@router.post("/{space_id}/stop")
async def stop_workspace(space_id: str) -> dict[str, Any]:
    db_path, _ = _paths()
    _space_or_404(space_id)
    return await cloudspace.stop_space(db_path, space_id)


@router.get("/{space_id}/screenshot")
async def screenshot(space_id: str, full: bool = False) -> Response:
    db_path, _ = _paths()
    _space_or_404(space_id)
    try:
        data = await cloudspace.screenshot(db_path, space_id, full_page=full)
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return Response(content=data, media_type="image/jpeg")


@router.get("/{space_id}/stream")
async def live_stream(space_id: str) -> StreamingResponse:
    """Live view: CDP screencast frames as multipart JPEG.

    A browser renders ``<img src>`` against ``x-mixed-replace`` natively, so the
    page needs no WebSocket client and no canvas plumbing.
    """
    _space_or_404(space_id)
    if space_id not in cloudspace.LIVE:
        raise HTTPException(status_code=409, detail="workspace is not running")
    return StreamingResponse(
        cloudspace.stream_jpeg(space_id), media_type="multipart/x-mixed-replace; boundary=frame"
    )


@router.post("/{space_id}/rpa/executions", status_code=202)
async def run_script(space_id: str, body: ExecutionIn) -> dict[str, Any]:
    db_path, data_dir = _paths()
    _space_or_404(space_id)
    if body.script_id not in rpa_schema.script_ids():
        raise HTTPException(status_code=400, detail="unknown script_id")
    if cloudspace.has_live_execution(db_path, space_id):
        raise HTTPException(status_code=409, detail="an execution is already in flight")
    execution = cloudspace.create_execution(
        db_path, space_id=space_id, script_id=body.script_id, params=body.params, trigger=body.trigger
    )

    async def _drive() -> None:
        try:
            await cloudspace.run_execution(db_path, execution["id"], data_dir=data_dir)
        except Exception:  # noqa: BLE001 - logged, the row already says failed
            logger.exception("execution %s crashed", execution["id"])

    _spawn(_drive())
    return {"execution_id": execution["id"], "status": "queued"}


@router.get("/{space_id}/rpa/executions")
def list_space_executions(space_id: str, page: int = Query(1, ge=1), pageSize: int = Query(20, ge=1, le=100)) -> dict[str, Any]:
    _space_or_404(space_id)
    return cloudspace.list_executions(_paths()[0], space_id=space_id, page=page, page_size=pageSize)


@router.get("/{space_id}/rpa/schedules")
def list_space_schedules(space_id: str) -> dict[str, Any]:
    _space_or_404(space_id)
    return {"schedules": cloudspace.list_schedules(_paths()[0], space_id=space_id)}


@router.post("/{space_id}/rpa/schedules", status_code=201)
def create_space_schedule(space_id: str, body: ScheduleIn) -> dict[str, Any]:
    db_path, _ = _paths()
    _space_or_404(space_id)
    if body.script_id not in rpa_schema.script_ids():
        raise HTTPException(status_code=400, detail="unknown script_id")
    try:
        return cloudspace.create_schedule(
            db_path, space_id=space_id, script_id=body.script_id, params=body.params,
            kind=body.kind, at=body.at, cron=body.cron,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/rpa/schedules/{schedule_id}")
def delete_space_schedule(schedule_id: str) -> dict[str, Any]:
    if not cloudspace.delete_schedule(_paths()[0], schedule_id):
        raise HTTPException(status_code=404, detail="schedule not found")
    return {"deleted": schedule_id}
