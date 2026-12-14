"""Run a fixed browser fixture in selected Cloud workspaces in test environments."""
from __future__ import annotations

import asyncio
import json
import os
import secrets
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field

from app import cloud_container, cloudspace
from app.cloud_access import require_cloud_operator
from app.config import settings
from app.db import connect, utc_now

router = APIRouter(prefix="/api/cloud-spaces/browser-check-batches", dependencies=[Depends(require_cloud_operator)])
FIXTURE_URL = "https://browser-check.invalid/"
FIXTURE_HTML = "<!doctype html><title>Cloud browser check</title><main>Cloud browser check</main>"
SCHEMA = """
CREATE TABLE IF NOT EXISTS browser_check_batches (
    id TEXT PRIMARY KEY,
    request_id TEXT NOT NULL UNIQUE,
    spaces_json TEXT NOT NULL,
    minutes INTEGER NOT NULL,
    seconds INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS browser_check_rows (
    batch_id TEXT NOT NULL REFERENCES browser_check_batches(id),
    space_id TEXT NOT NULL REFERENCES cloud_spaces(id),
    name TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued','running','succeeded','failed','canceled')),
    attempt INTEGER NOT NULL DEFAULT 1,
    error TEXT,
    started_at TEXT,
    finished_at TEXT,
    PRIMARY KEY (batch_id, space_id)
);
CREATE TABLE IF NOT EXISTS browser_check_retries (
    request_id TEXT PRIMARY KEY,
    batch_id TEXT NOT NULL REFERENCES browser_check_batches(id)
);
"""
_workers: dict[tuple[Path, str], tuple[asyncio.Task, asyncio.Event]] = {}


def enabled() -> bool:
    return os.getenv("OPS_CLOUD_BROWSER_CHECKS") == "1" and not cloud_container.enabled()


def init(path: Path) -> None:
    with connect(path) as db:
        db.executescript(SCHEMA)
        db.execute(
            "UPDATE browser_check_rows SET status='failed', error='服务重启，可重试', finished_at=? "
            "WHERE status IN ('queued','running')", (utc_now(),),
        )


def _batch(db, batch_id: str) -> dict:
    record = db.execute(
        "SELECT id, minutes, seconds, created_at FROM browser_check_batches WHERE id=?", (batch_id,),
    ).fetchone()
    if record is None:
        raise HTTPException(404, "验证批次不存在")
    rows = db.execute(
        "SELECT space_id, name, status, attempt, error, started_at, finished_at "
        "FROM browser_check_rows WHERE batch_id=? ORDER BY rowid", (batch_id,),
    )
    return {**dict(record), "rows": [dict(row) for row in rows]}


def _set_row(path: Path, batch_id: str, space_id: str, status: str, error: str | None = None) -> None:
    with connect(path) as db:
        db.execute(
            "UPDATE browser_check_rows SET status=?, error=?, finished_at=? "
            "WHERE batch_id=? AND space_id=? AND status='running'",
            (status, error, utc_now(), batch_id, space_id),
        )


async def _check_fixture(page, space_id: str, seconds: int) -> None:
    async def fixture(route) -> None:
        if route.request.url == FIXTURE_URL:
            await route.fulfill(status=200, content_type="text/html", body=FIXTURE_HTML)
        else:
            await route.abort()

    await page.route("**/*", fixture)
    response = await page.goto(FIXTURE_URL, wait_until="domcontentloaded", timeout=10_000)
    if response is None or not response.ok or await page.title() != "Cloud browser check":
        raise RuntimeError("Fixture did not load")
    stored = await page.evaluate("localStorage.getItem('cloud-browser-check')")
    if stored is not None and stored != space_id:
        raise RuntimeError("Unexpected workspace marker")
    await page.evaluate("v => localStorage.setItem('cloud-browser-check', v)", space_id)
    await asyncio.sleep(seconds)
    if await page.evaluate("localStorage.getItem('cloud-browser-check')") != space_id:
        raise RuntimeError("Workspace marker was lost")


async def _run_row(path: Path, data_dir: Path, batch: dict, space_id: str,
                   slots: asyncio.Semaphore, cancel: asyncio.Event) -> None:
    batch_id = batch["id"]
    async with slots, cloudspace._space_lock(space_id):
        if cancel.is_set():
            return
        with connect(path) as db:
            claimed = db.execute(
                "UPDATE browser_check_rows SET status='running', started_at=? "
                "WHERE batch_id=? AND space_id=? AND status='queued'", (utc_now(), batch_id, space_id),
            ).rowcount
        if not claimed:
            return
        surface = None
        status, error = "failed", "浏览器或测试页验证失败"
        try:
            space = cloudspace.get_space(path, space_id)
            if (not space or space["status"] not in ("stopped", "failed") or space_id in cloudspace.LIVE
                    or cloudspace.has_live_execution(path, space_id)):
                error = "工作区当前不可用于浏览器验证"
                return
            fixture_space = {**space, "proxy": {}, "timeout_seconds": batch["minutes"] * 60}
            await cloudspace._start_locked(path, data_dir, fixture_space, manual=False, measure_network=False)
            surface = cloudspace.LIVE[space_id]
            if cancel.is_set():
                status, error = "canceled", None
                return
            fixture = asyncio.create_task(_check_fixture(surface.page, space_id, batch["seconds"]))
            canceled = asyncio.create_task(cancel.wait())
            try:
                async with asyncio.timeout(batch["seconds"] + 15):
                    await asyncio.wait((fixture, canceled), return_when=asyncio.FIRST_COMPLETED)
                if cancel.is_set():
                    status, error = "canceled", None
                else:
                    await fixture
                    status, error = "succeeded", None
            finally:
                for task in (fixture, canceled):
                    if not task.done():
                        task.cancel()
                await asyncio.gather(fixture, canceled, return_exceptions=True)
        except asyncio.CancelledError:
            status, error = "canceled", None
            raise
        except Exception:
            pass  # Persist a redacted reason rather than a browser or proxy traceback.
        finally:
            try:
                if surface is not None:
                    await cloudspace._close_space(path, space_id)
            except Exception:
                status, error = "failed", "浏览器关闭失败"
            finally:
                _set_row(path, batch_id, space_id, status, error)


async def _run_batch(path: Path, data_dir: Path, batch: dict, cancel: asyncio.Event) -> None:
    slots = asyncio.Semaphore(3)
    async with asyncio.TaskGroup() as group:
        for row in batch["rows"]:
            if row["status"] == "queued":
                group.create_task(_run_row(path, data_dir, batch, row["space_id"], slots, cancel))
    if cancel.is_set():
        _close_pending(path, batch["id"], "canceled")


def _launch(path: Path, batch: dict) -> None:
    key = (path, batch["id"])
    cancel = asyncio.Event()
    worker = asyncio.create_task(_run_batch(path, settings.data_dir, batch, cancel))
    _workers[key] = (worker, cancel)

    def done(task: asyncio.Task) -> None:
        if _workers.get(key, (None, None))[0] is task:
            _workers.pop(key)
        if not task.cancelled() and task.exception() is not None:
            _close_pending(path, batch["id"], "failed", "批次执行中断，可重试")

    worker.add_done_callback(done)


def _close_pending(path: Path, batch_id: str, status: str, error: str | None = None) -> None:
    with connect(path) as db:
        db.execute(
            "UPDATE browser_check_rows SET status=?, error=?, finished_at=? "
            "WHERE batch_id=? AND status IN ('queued','running')", (status, error, utc_now(), batch_id),
        )


async def shutdown(path: Path) -> None:
    workers = [worker for (worker_path, _), worker in _workers.items() if worker_path == path]
    for _, cancel in workers:
        cancel.set()
    await asyncio.gather(*(task for task, _ in workers), return_exceptions=True)


def _require_test_mode() -> Path:
    if not enabled():
        raise HTTPException(404, "浏览器验证未启用")
    return settings.db_path


def _require_idle(db) -> None:
    if db.execute("SELECT 1 FROM browser_check_rows WHERE status IN ('queued','running') LIMIT 1").fetchone():
        raise HTTPException(409, "已有浏览器验证批次在执行")


RequestId = Annotated[str, Field(pattern=r"^[a-f0-9]{32}$")]
SpaceId = Annotated[str, Field(pattern=r"^ws_[a-f0-9]{16}$")]


class CreateIn(BaseModel, extra="forbid"):
    request_id: RequestId
    space_ids: list[SpaceId] = Field(min_length=1, max_length=10)
    minutes: int = Field(strict=True, ge=5, le=360)
    seconds: int = Field(strict=True, ge=3, le=30)


class RetryIn(BaseModel, extra="forbid"):
    request_id: RequestId


@router.get("")
async def list_batches(response: Response) -> dict:
    response.headers["Cache-Control"] = "no-store"
    if not enabled():
        return {"enabled": False, "batches": []}
    with connect(settings.db_path) as db:
        ids = db.execute("SELECT id FROM browser_check_batches ORDER BY rowid DESC LIMIT 30")
        return {"enabled": True, "batches": [_batch(db, row[0]) for row in ids]}


@router.post("", status_code=202)
async def create_batch(body: CreateIn) -> dict:
    path = _require_test_mode()
    space_ids = sorted(set(body.space_ids))
    if len(space_ids) != len(body.space_ids):
        raise HTTPException(422, "工作区不能重复")
    signature = (json.dumps(space_ids), body.minutes, body.seconds)
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        existing = db.execute(
            "SELECT id, spaces_json, minutes, seconds FROM browser_check_batches WHERE request_id=?", (body.request_id,),
        ).fetchone()
        if existing:
            if tuple(existing)[1:] != signature:
                raise HTTPException(409, "请求标识已用于另一批验证")
            return {"batch": _batch(db, existing["id"])}
        _require_idle(db)
        batch_id = secrets.token_hex(16)
        db.execute("INSERT INTO browser_check_batches VALUES (?,?,?,?,?,?)", (batch_id, body.request_id, *signature, utc_now()))
        for space_id in body.space_ids:
            space = db.execute("SELECT name FROM cloud_spaces WHERE id=? AND archived_at IS NULL", (space_id,)).fetchone()
            if space is None:
                raise HTTPException(404, "工作区不存在")
            db.execute("INSERT INTO browser_check_rows (batch_id, space_id, name) VALUES (?,?,?)", (batch_id, space_id, space["name"]))
        batch = _batch(db, batch_id)
    _launch(path, batch)
    return {"batch": batch}


@router.post("/{batch_id}/cancel")
async def cancel_batch(batch_id: str) -> dict:
    path = _require_test_mode()
    with connect(path) as db:
        _batch(db, batch_id)
    worker = _workers.get((path, batch_id))
    if worker is not None:
        task, cancel = worker
        cancel.set()
        await asyncio.shield(task)
    with connect(path) as db:
        return {"batch": _batch(db, batch_id)}


@router.post("/{batch_id}/retry", status_code=202)
async def retry_batch(batch_id: str, body: RetryIn) -> dict:
    path = _require_test_mode()
    with connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        batch = _batch(db, batch_id)
        existing = db.execute("SELECT batch_id FROM browser_check_retries WHERE request_id=?", (body.request_id,)).fetchone()
        if existing:
            if existing["batch_id"] != batch_id:
                raise HTTPException(409, "重试请求标识已用于其他批次")
            return {"batch": batch}
        _require_idle(db)
        updated = db.execute(
            "UPDATE browser_check_rows SET status='queued', attempt=attempt+1, error=NULL, started_at=NULL, finished_at=NULL "
            "WHERE batch_id=? AND status='failed'", (batch_id,),
        ).rowcount
        if not updated:
            raise HTTPException(409, "没有失败项目可重试")
        db.execute("INSERT INTO browser_check_retries VALUES (?,?)", (body.request_id, batch_id))
        batch = _batch(db, batch_id)
    _launch(path, batch)
    return {"batch": batch}
