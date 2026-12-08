# /// script
# requires-python = ">=3.10"
# dependencies = ["mcp==1.26.0", "httpx==0.28.1"]
# ///
from __future__ import annotations

import mimetypes
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import AwareDatetime, BaseModel, Field, StringConstraints

from publish_local import PublishStateNeedsCheck, build_parser, response_json, run


Privacy = Literal[
    "SELF_ONLY", "PUBLIC_TO_EVERYONE", "MUTUAL_FOLLOW_FRIENDS", "FOLLOWER_OF_CREATOR"
]
Locale = Literal["es-MX", "zh-CN", "en-US"]
Tone = Literal["auto", "natural", "curiosity", "humor", "conversion"]
Status = Literal["draft", "queued", "publishing", "published", "failed", "canceled", "unknown"]
AccountId = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
DraftId = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{32}$")]
LocalPath = Annotated[str, Field(min_length=1, description="Absolute video path on the machine running this MCP.")]

mcp = FastMCP("aitoearn-publish")


class PublishStatus(BaseModel):
    draft_id: str
    status: Status
    flow_id: str | None = None
    account_ids: list[str] = Field(default_factory=list)
    work_link: str | None = None
    message: str | None = None


class PublishAccount(BaseModel):
    id: str
    handle: str | None = None
    nickname: str | None = None
    status: str | int | bool | None = None


def ops_base_url() -> str:
    """The local operator configures the only destination for publishing requests."""
    url = os.getenv("AITOEARN_OPS_BASE_URL", "").strip().rstrip("/")
    parts = urlsplit(url)
    secure = parts.scheme == "https" or (
        parts.scheme == "http" and parts.hostname in {"localhost", "127.0.0.1", "::1"}
    )
    if not secure or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError(
            "Set AITOEARN_OPS_BASE_URL to an HTTPS Ops base URL (HTTP is allowed on loopback)."
        )
    return url


def status_from_draft(draft: dict[str, Any], flow: dict[str, Any] | None = None) -> PublishStatus:
    status = draft.get("status")
    if status not in ("draft", "queued", "publishing", "published", "failed", "canceled"):
        status = "unknown"
    flow_id = draft.get("publish_flow_id") or (flow or {}).get("flowId")
    return PublishStatus(
        draft_id=draft["id"],
        status=status,
        flow_id=flow_id,
        account_ids=draft.get("publish_account_ids") or [],
        work_link=draft.get("work_link") if status == "published" else None,
        message=(
            "Check get_video_publish_status before retrying."
            if status == "unknown" else None
        ),
    )


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def list_video_publish_accounts() -> list[PublishAccount]:
    """List available TikTok accounts. Resolve display names to IDs before publishing."""
    with httpx.Client(timeout=35) as client:
        result = response_json(client.get(f"{ops_base_url()}/api/accounts"))
    return [
        PublishAccount(
            id=item["id"], handle=item.get("account"), nickname=item.get("nickname"), status=item.get("status")
        )
        for item in result["items"]
        if item.get("type") == "tiktok" and item.get("id")
    ]


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, idempotentHint=False))
def publish_local_video(
    local_path: LocalPath,
    account_ids: Annotated[list[AccountId], Field(min_length=1, max_length=20)],
    title: Annotated[str, Field(max_length=160)] = "",
    body: Annotated[str, Field(max_length=1800)] = "",
    tags: list[str] | None = None,
    generate_copy: bool = False,
    notes: Annotated[str, Field(max_length=3000)] = "",
    locale: Locale = "es-MX",
    tone: Tone = "auto",
    privacy: Privacy = "SELF_ONLY",
    publish_at: AwareDatetime | None = None,
) -> PublishStatus:
    """Upload and submit one local video to explicit TikTok accounts using self-hosted AiToEarn.

    Omit publish_at for immediate submission. To schedule, pass an ISO 8601 date with a
    timezone offset. Use generate_copy to create captions and tags from the video's frames.
    Report queued or publishing until the platform confirms published. If the status is
    unknown, query get_video_publish_status before trying to submit again.
    """
    path = Path(local_path).expanduser()
    if not path.is_absolute():
        raise ValueError("Provide an absolute local video path.")
    mime_type, _ = mimetypes.guess_type(path.name)
    if path.suffix.lower() not in {".mp4", ".mov", ".m4v", ".webm", ".mkv"} and not (
        mime_type and mime_type.startswith("video/")
    ):
        raise ValueError("The local path must point to a video file.")
    if not path.is_file() or path.stat().st_size == 0:
        raise ValueError("The local video file is missing or empty.")
    if publish_at is not None and publish_at <= datetime.now(timezone.utc):
        raise ValueError("Scheduled publish_at must be in the future. Omit it for immediate submission.")

    selected_accounts = list(dict.fromkeys(account_ids))
    args = build_parser().parse_args([str(path)])
    args.base_url = ops_base_url()
    args.account_id = selected_accounts
    args.privacy = privacy
    args.publish_at = publish_at.isoformat() if publish_at else None
    args.title = title.strip()
    args.body = body.strip()
    args.tags = " ".join(tags or [])
    args.notes = notes
    args.ai = generate_copy
    args.locale = locale
    args.tone = tone

    try:
        result = run(args)
    except PublishStateNeedsCheck as exc:
        return PublishStatus(
            draft_id=exc.draft_id,
            status="unknown",
            account_ids=selected_accounts,
            message="Submission is unconfirmed. Check get_video_publish_status before retrying.",
        )
    return status_from_draft(result["draft"], result.get("flow"))


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
def get_video_publish_status(draft_id: DraftId) -> PublishStatus:
    """Read an AiToEarn draft's latest known publish status by ID. Does not submit a task."""
    with httpx.Client(timeout=35) as client:
        draft = response_json(client.get(f"{ops_base_url()}/api/drafts/{draft_id}"))
    return status_from_draft(draft)


if __name__ == "__main__":
    mcp.run(transport="stdio")
