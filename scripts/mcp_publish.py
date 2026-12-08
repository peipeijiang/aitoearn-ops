# /// script
# requires-python = ">=3.10"
# dependencies = ["mcp==1.26.0", "httpx==0.28.1"]
# ///
from __future__ import annotations

import logging
import mimetypes
import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any, AsyncIterator, Literal
from urllib.parse import urlsplit

import anyio
import httpx
from mcp import ClientSession, types
from mcp.client.streamable_http import streamable_http_client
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

logger = logging.getLogger(__name__)


def remote_mcp_settings() -> tuple[str, str] | None:
    url = os.getenv("AITOEARN_MCP_URL", "").strip()
    api_key = os.getenv("AITOEARN_MCP_API_KEY", "").strip()
    if not url and not api_key:
        return None
    try:
        parts = urlsplit(url)
        allowed_scheme = parts.scheme == "https" or (
            parts.scheme == "http" and parts.hostname in {"localhost", "127.0.0.1", "::1"}
        )
        valid = (
            allowed_scheme
            and parts.hostname
            and parts.username is None
            and parts.password is None
            and not parts.query
            and not parts.fragment
            and api_key
        )
    except ValueError:
        valid = False
    if not valid:
        raise ValueError(
            "Set AITOEARN_MCP_URL to the self-hosted HTTPS MCP endpoint and set "
            "AITOEARN_MCP_API_KEY (HTTP is allowed on loopback)."
        )
    return url, api_key


@asynccontextmanager
async def remote_session(url: str, api_key: str) -> AsyncIterator[ClientSession]:
    async with httpx.AsyncClient(
        headers={"x-api-key": api_key},
        follow_redirects=False,
        timeout=httpx.Timeout(150.0, connect=5.0),
    ) as client:
        async with streamable_http_client(url, http_client=client) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield session


class AiToEarnMCP(FastMCP):
    """Expose the local publisher and self-hosted tools in one MCP tool list."""

    async def list_tools(self) -> list[types.Tool]:
        local = await super().list_tools()
        try:
            settings = remote_mcp_settings()
        except ValueError as exc:
            logger.warning("%s Local publish tools are still available.", exc)
            return local
        if settings is None:
            return local

        tools = {tool.name: tool for tool in local}
        seen_cursors: set[str] = set()
        cursor = None
        try:
            with anyio.fail_after(10):
                async with remote_session(*settings) as session:
                    while True:
                        page = await session.list_tools(cursor=cursor)
                        for tool in page.tools:
                            tools.setdefault(tool.name, tool)
                        cursor = page.nextCursor
                        if not cursor:
                            break
                        if cursor in seen_cursors:
                            raise ValueError("Remote MCP repeated a tool list cursor.")
                        seen_cursors.add(cursor)
        except Exception:
            logger.warning(
                "Could not list AiToEarn remote MCP tools. Check the endpoint and API key. "
                "Local publish tools are still available."
            )
            return local
        return list(tools.values())

    async def call_tool(
        self, name: str, arguments: dict[str, Any]
    ) -> list[types.ContentBlock] | dict[str, Any] | types.CallToolResult:
        if any(tool.name == name for tool in await super().list_tools()):
            return await super().call_tool(name, arguments)

        settings = remote_mcp_settings()
        if settings is None:
            raise ValueError(
                "Set AITOEARN_MCP_URL and AITOEARN_MCP_API_KEY to use remote AiToEarn tools."
            )
        try:
            with anyio.fail_after(150):
                async with remote_session(*settings) as session:
                    # Return the upstream result intact, without a tool-list request after a write.
                    return await session.send_request(
                        types.ClientRequest(
                            types.CallToolRequest(
                                params=types.CallToolRequestParams(name=name, arguments=arguments)
                            )
                        ),
                        types.CallToolResult,
                    )
        except TimeoutError:
            raise RuntimeError(
                "AiToEarn remote MCP timed out. If the call changed state, check the result before retrying."
            ) from None
        except Exception:
            raise RuntimeError(
                "AiToEarn remote MCP request failed. Check the endpoint and API key. "
                "If the call changed state, check the result before retrying."
            ) from None


mcp = AiToEarnMCP("aitoearn")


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
