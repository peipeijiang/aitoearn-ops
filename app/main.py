from __future__ import annotations

import json
import asyncio
import time
import logging
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import uuid4
from urllib.parse import urlsplit

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile, Header, Request
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .aitoearn import AiToEarnClient, AiToEarnError, normalize_tags
from .config import settings
from .db import (
    create_authorization_task,
    get_authorization_task,
    list_authorization_tasks,
    set_authorization_status,
    recover_authorization_tasks,
    retry_authorization_task,
    set_authorization_review,
    delete_draft,
    get_draft,
    get_draft_by_hash,
    init_db,
    insert_draft,
    list_drafts,
    update_draft,
    utc_now,
)
from .auth_viewer import create_viewer_browser
from .media import commit_media, extract_video_frames, inspect_media, stage_upload


logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("aitoearn-ops")
client = AiToEarnClient(settings)
STATIC_DIR = Path(__file__).parent / "static"
viewer_capabilities: dict[str, str] = {}
viewer_sessions: dict[str, dict[str, Any]] = {}
viewer_issued: dict[str, float] = {}
operator_sessions: set[str] = set()
viewer_owners: dict[str, str] = {}
OPERATOR_COOKIE = "ops_operator_session"
VIEWER_LIMIT = 2

async def close_viewer(task_id: str, status: str):
    session = viewer_sessions.get(task_id)
    # Claim the terminal transition before any await; late failures cannot overwrite it.
    if session and session["closing"]:
        return get_authorization_task(settings.db_path, task_id)
    if session:
        session["closing"] = True
        session["ready"] = False
    viewer_capabilities.pop(task_id, None)
    viewer_issued.pop(task_id, None)
    viewer_owners.pop(task_id, None)
    item = set_authorization_status(settings.db_path, task_id, status)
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
    return item

async def expire_viewers():
    while True:
        await asyncio.sleep(5)
        now = time.monotonic()
        for task_id, issued in list(viewer_issued.items()):
            if viewer_issued.get(task_id) != issued:
                continue
            session = viewer_sessions.get(task_id)
            last = session["activity"] if session else issued
            if now - last >= settings.viewer_idle_seconds:
                await close_viewer(task_id, "expired")

def require_viewer_origin(request: Request):
    configured = urlsplit(settings.public_base_url)
    origin = request.headers.get("origin", "")
    expected = f"{configured.scheme}://{configured.netloc}"
    if ((configured.scheme != "https" or request.url.scheme != "https") and not settings.viewer_allow_insecure_test) or origin != expected:
        raise HTTPException(status_code=403, detail="授权画面需要可信 HTTPS 同源访问")

def require_operator_session(request: Request) -> str:
    token = request.cookies.get(OPERATOR_COOKIE, "")
    if not token or token not in operator_sessions:
        raise HTTPException(status_code=403, detail="操作会话已失效，请重新建立会话")
    return token


def require_capability(task_id: str, capability: str, operator: str):
    expected = viewer_capabilities.get(task_id)
    session = viewer_sessions.get(task_id)
    last = session["activity"] if session else viewer_issued.get(task_id, 0)
    if not expected or viewer_owners.get(task_id) != operator or time.monotonic() - last >= settings.viewer_idle_seconds or not secrets.compare_digest(expected, capability):
        raise HTTPException(status_code=403, detail="无权访问授权环境")



@asynccontextmanager
async def lifespan(_: FastAPI):
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    settings.media_dir.mkdir(parents=True, exist_ok=True)
    settings.thumbnail_dir.mkdir(parents=True, exist_ok=True)
    init_db(settings.db_path)
    recover_authorization_tasks(settings.db_path)
    viewer_capabilities.clear()
    viewer_issued.clear()
    viewer_owners.clear()
    operator_sessions.clear()
    cleanup = asyncio.create_task(expire_viewers())
    try:
        yield
    finally:
        cleanup.cancel()
        for task_id in list(viewer_sessions):
            await close_viewer(task_id, "expired")
        viewer_capabilities.clear()
        viewer_issued.clear()
        viewer_owners.clear()
        operator_sessions.clear()


app = FastAPI(title="AiToEarn Ops", version="0.1.0", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


class AuthorizationTaskCreate(BaseModel):
    note: str = Field(default="", max_length=200)
    expected_username: str = Field(default="", max_length=24, pattern=r"^@?[A-Za-z0-9._]*$")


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


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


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


@app.post("/api/authorization-tasks", status_code=201)
async def create_auth_task(payload: AuthorizationTaskCreate, request: Request, response: Response) -> dict[str, Any]:
    require_viewer_origin(request)
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    operator = require_operator_session(request)
    item = create_authorization_task(settings.db_path, str(uuid4()), payload.note.strip(), payload.expected_username.lstrip("@"))
    capability = secrets.token_urlsafe(32)
    viewer_capabilities[item["id"]] = capability
    viewer_owners[item["id"]] = operator
    viewer_issued[item["id"]] = time.monotonic()
    return {"item": item, "viewer_capability": capability}


@app.post("/api/authorization-tasks/{task_id}/start")
async def start_authorization(task_id: str, request: Request, x_viewer_capability: str = Header(default="")) -> dict[str, Any]:
    require_viewer_origin(request)
    require_capability(task_id, x_viewer_capability, require_operator_session(request))
    item = get_authorization_task(settings.db_path, task_id)
    if not item or item["status"] != "pending" or task_id in viewer_sessions:
        raise HTTPException(status_code=409, detail="任务不可启动")
    if len(viewer_sessions) >= VIEWER_LIMIT:
        raise HTTPException(status_code=429, detail="授权环境已达并发上限")
    browser = create_viewer_browser()
    session = {"browser": browser, "activity": time.monotonic(), "ready": False, "startup_lock": asyncio.Lock(), "input_lock": asyncio.Lock(), "close_lock": asyncio.Lock(), "closing": False}
    viewer_sessions[task_id] = session
    try:
        async with session["startup_lock"]:
            result = await client.start_account_auth()
            session["upstream_session_id"] = result["sessionId"]
            if viewer_sessions.get(task_id) is not session or session["closing"]:
                raise RuntimeError("session closed")
            await browser.start(result["url"])
            if viewer_sessions.get(task_id) is not session or session["closing"] or time.monotonic() - session["activity"] >= settings.viewer_idle_seconds:
                raise RuntimeError("session expired")
            session["ready"] = True
            item = set_authorization_status(settings.db_path, task_id, "waiting")
    except asyncio.CancelledError:
        if viewer_sessions.get(task_id) is session:
            await close_viewer(task_id, "failed")
        raise
    except Exception:
        if viewer_sessions.get(task_id) is session:
            status = "expired" if time.monotonic() - session["activity"] >= settings.viewer_idle_seconds else "failed"
            await close_viewer(task_id, status)
        raise HTTPException(status_code=502, detail="授权环境启动失败，请检查服务器网络或代理后重试") from None
    return {"item": item}


@app.post("/api/authorization-tasks/{task_id}/retry")
async def retry_authorization(task_id: str, request: Request, response: Response):
    require_viewer_origin(request)
    operator = require_operator_session(request)
    if task_id in viewer_sessions:
        raise HTTPException(status_code=409, detail="授权环境尚未关闭")
    item = retry_authorization_task(settings.db_path, task_id)
    if item is None:
        raise HTTPException(status_code=409, detail="任务不可重试")
    capability = secrets.token_urlsafe(32)
    viewer_capabilities[task_id] = capability
    viewer_owners[task_id] = operator
    viewer_issued[task_id] = time.monotonic()
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return {"item": item, "viewer_capability": capability}


def require_viewer(task_id: str, capability: str, operator: str):
    require_capability(task_id, capability, operator)
    session = viewer_sessions.get(task_id)
    if not session or not session["ready"] or time.monotonic() - session["activity"] >= settings.viewer_idle_seconds:
        raise HTTPException(status_code=403, detail="授权环境不可用")
    return session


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
            await session["browser"].input(action)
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
    return {"ok": True}


@app.post("/api/authorization-tasks/{task_id}/finish")
async def finish_authorization(task_id: str, request: Request, x_viewer_capability: str = Header(default="")):
    require_viewer_origin(request)
    session = require_viewer(task_id, x_viewer_capability, require_operator_session(request))
    async with session["input_lock"]:
        require_viewer(task_id, x_viewer_capability, require_operator_session(request))
    item = get_authorization_task(settings.db_path, task_id)
    attempt = item["attempt_count"]
    try:
        result = await client.account_auth_session_status(session["upstream_session_id"])
        reason = await review_authorization_evidence(result, session["upstream_session_id"], item["expected_username"])
    except Exception:
        reason = "无法获取授权状态或账号信息"
    if viewer_sessions.get(task_id) is not session:
        raise HTTPException(status_code=409, detail="授权尝试已结束")
    require_viewer(task_id, x_viewer_capability, require_operator_session(request))
    if not set_authorization_review(settings.db_path, task_id, attempt, reason):
        raise HTTPException(status_code=409, detail="授权尝试已结束")
    return {"item": await close_viewer(task_id, "awaiting_review")}


async def review_authorization_evidence(result: Any, session_id: str, expected: str) -> str:
    # Relay forwards the session response. Its deployment-specific completion
    # contract has not been validated, so even a match remains under review.
    if not isinstance(result, dict) or result.get("sessionId") != session_id or result.get("status") != "completed" or result.get("requiresSelection", False) is not False:
        return "授权会话状态或格式无法确认"
    ids = []
    if "accountId" in result:
        ids.append(result["accountId"])
    if "accountIds" in result:
        if not isinstance(result["accountIds"], list):
            return "授权账号信息格式无法确认"
        ids.extend(result["accountIds"])
    if "accounts" in result:
        if not isinstance(result["accounts"], list) or any(not isinstance(x, dict) for x in result["accounts"]):
            return "授权账号信息格式无法确认"
        ids.extend(x.get("accountId") for x in result["accounts"])
    if not ids or any(not isinstance(x, str) or not x for x in ids) or len(set(ids)) != 1:
        return "授权账号缺失或存在多个结果"
    accounts = await client.list_accounts()
    matches = [x for x in accounts if x.get("relayAccountRef") == ids[0]]
    if len(matches) != 1 or matches[0].get("type") != "tiktok" or not isinstance(matches[0].get("id"), str):
        return "本地账号映射缺失或不唯一"
    account = matches[0]
    username = account.get("account")
    uid = account.get("uid")
    identity = f"@{username[:64]}" if isinstance(username, str) and username else "用户名未知"
    if isinstance(uid, str) and uid:
        identity += f"，平台 UID：{uid[:128]}"
    if not expected or not isinstance(username, str) or not username or username.casefold() != expected.casefold():
        return f"候选账号 {identity}；预期用户名缺失或与本地账号不符"
    if sum(1 for x in accounts if x.get("type") == "tiktok" and isinstance(x.get("account"), str) and x["account"].casefold() == username.casefold()) != 1:
        return "本地用户名存在冲突"
    auth_status = await client.account_auth_status(account["id"])
    if not isinstance(auth_status, dict) or type(auth_status.get("status")) is not int or auth_status["status"] != 1:
        return "本地账号授权状态不可用或无法确认"
    return f"候选账号 {identity}，本地授权状态正常；Relay 会话完成语义及既有账号归属仍需核对"


@app.post("/api/authorization-tasks/{task_id}/cancel")
async def cancel_authorization(task_id: str, request: Request, x_viewer_capability: str = Header(default="")):
    require_viewer_origin(request)
    require_capability(task_id, x_viewer_capability, require_operator_session(request))
    if task_id in viewer_sessions and not viewer_sessions[task_id]["ready"]:
        raise HTTPException(status_code=409, detail="授权环境正在启动")
    return {"item": await close_viewer(task_id, "canceled")}


@app.get("/api/authorization-tasks")
async def authorization_tasks() -> dict[str, Any]:
    return {"items": list_authorization_tasks(settings.db_path)}


@app.get("/api/authorization-tasks/{task_id}")
async def authorization_task(task_id: str) -> dict[str, Any]:
    item = get_authorization_task(settings.db_path, task_id)
    if item is None:
        raise HTTPException(status_code=404, detail="授权任务不存在")
    return {"item": item}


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
    return public_draft(require_draft(draft_id))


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
    work_links = [task.get("workLink") for task in tasks if task.get("workLink")]
    errors = [task.get("errorMsg") for task in tasks if task.get("errorMsg")]
    item = update_draft(
        settings.db_path,
        draft_id,
        {
            "status": aggregate_flow_status(tasks),
            "work_link": work_links[0] if work_links else None,
            "publish_error": errors[0] if errors else None,
        },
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

