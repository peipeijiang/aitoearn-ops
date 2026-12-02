from __future__ import annotations

import json
import mimetypes
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote

import anyio
import httpx

from .config import Settings


class AiToEarnError(RuntimeError):
    def __init__(self, message: str, *, status_code: int = 502, payload: Any = None):
        super().__init__(message)
        self.status_code = status_code
        self.payload = payload


class AiToEarnClient:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._token: str | None = None

    def token(self) -> str:
        if self._token:
            return self._token
        try:
            token = self.settings.aitoearn_token_file.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise AiToEarnError(
                "读取不到 AiToEarn 登录令牌，请检查 init-data 卷挂载", status_code=503
            ) from exc
        if not token:
            raise AiToEarnError("AiToEarn 登录令牌为空", status_code=503)
        self._token = token
        return token

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        base: str | None = None,
    ) -> Any:
        url = f"{base or self.settings.aitoearn_api_base}{path}"
        headers = {
            "Authorization": f"Bearer {self.token()}",
            "Accept": "application/json",
        }
        try:
            async with httpx.AsyncClient(
                timeout=self.settings.request_timeout_seconds
            ) as client:
                response = await client.request(
                    method, url, headers=headers, json=json_body
                )
        except httpx.HTTPError as exc:
            raise AiToEarnError(f"连接 AiToEarn 失败：{exc}") from exc
        try:
            payload = response.json()
        except ValueError:
            payload = {"message": response.text[:500]}
        if response.is_error:
            message = payload.get("message") if isinstance(payload, dict) else None
            raise AiToEarnError(
                message or f"AiToEarn 返回 HTTP {response.status_code}",
                status_code=response.status_code,
                payload=payload,
            )
        if isinstance(payload, dict) and payload.get("code") not in (None, 0):
            raise AiToEarnError(
                str(payload.get("message") or "AiToEarn 请求失败"),
                status_code=502,
                payload=payload,
            )
        return payload.get("data") if isinstance(payload, dict) and "data" in payload else payload

    async def start_account_auth(self) -> dict[str, Any]:
        data = await self._request("GET", "/v2/channels/accounts/auth/tiktok")
        if not isinstance(data, dict) or not isinstance(data.get("url"), str) or not data.get("sessionId"):
            raise AiToEarnError("授权接口返回格式异常")
        return data

    async def account_auth_session_status(self, session_id: str) -> Any:
        return await self._request("GET", f"/v2/channels/accounts/auth/tiktok/status/{quote(session_id, safe='')}")

    async def account_auth_status(self, account_id: str) -> Any:
        return await self._request("GET", f"/v2/channels/accounts/{quote(account_id, safe='')}/auth-status")

    async def list_accounts(self) -> list[dict[str, Any]]:
        data = await self._request("GET", "/v2/channels/accounts")
        accounts = data.get("list", []) if isinstance(data, dict) else []
        return [
            {
                "id": item.get("id"),
                "type": item.get("type"),
                "uid": item.get("uid"),
                "account": item.get("account"),
                "nickname": item.get("nickname"),
                "avatar": item.get("avatar"),
                "status": item.get("status"),
                "fansCount": item.get("fansCount"),
                "workCount": item.get("workCount"),
                "relayAccountRef": item.get("relayAccountRef"),
            }
            for item in accounts
            if item.get("id") and item.get("type")
        ]

    async def create_publish_flow(self, payload: dict[str, Any]) -> dict[str, Any]:
        data = await self._request(
            "POST", "/v2/channels/publish/flows", json_body=payload
        )
        if not isinstance(data, dict):
            raise AiToEarnError("AiToEarn 发布接口返回格式异常", payload=data)
        return data

    async def upload_publish_asset(
        self, path: Path, filename: str, content_type: str | None
    ) -> dict[str, str]:
        sign = await self._request(
            "POST",
            "/assets/uploadSign",
            json_body={
                "filename": filename,
                "type": "publishMedia",
                "size": path.stat().st_size,
            },
        )
        if not isinstance(sign, dict):
            raise AiToEarnError("AiToEarn 素材上传签名返回格式异常", payload=sign)
        asset_id = sign.get("id")
        upload_url = sign.get("uploadUrl")
        asset_url = sign.get("url")
        if not all(
            isinstance(value, str) and value
            for value in (asset_id, upload_url, asset_url)
        ):
            raise AiToEarnError("AiToEarn 素材上传签名缺少必要字段", payload=sign)

        media_type = (
            content_type
            or mimetypes.guess_type(filename)[0]
            or "application/octet-stream"
        )

        def put_file() -> None:
            try:
                with path.open("rb") as file_handle:
                    with httpx.Client(timeout=600) as http:
                        response = http.put(
                            upload_url,
                            content=file_handle,
                            headers={"Content-Type": media_type},
                        )
                        response.raise_for_status()
            except (OSError, httpx.HTTPError) as exc:
                raise AiToEarnError(f"上传素材到 AiToEarn 失败：{exc}") from exc

        await anyio.to_thread.run_sync(put_file)
        await self._request("POST", f"/assets/{asset_id}/confirm", json_body={})
        return {"id": asset_id, "url": asset_url}

    async def get_publish_flow(self, flow_id: str) -> dict[str, Any]:
        data = await self._request(
            "GET", f"/v2/channels/publish/flows/{flow_id}"
        )
        if not isinstance(data, dict):
            raise AiToEarnError("AiToEarn Flow 查询返回格式异常", payload=data)
        return data

    async def list_publish_records(self) -> list[dict[str, Any]]:
        data = await self._request("GET", "/v2/channels/publish/records")
        if not isinstance(data, list):
            raise AiToEarnError("AiToEarn 发布记录返回格式异常", payload=data)
        return [item for item in data if isinstance(item, dict)]

    async def generate_copy(
        self,
        *,
        model: str,
        filename: str,
        media_type: str,
        image_urls: list[str],
        duration_seconds: float | None,
        width: int | None,
        height: int | None,
        notes: str,
        locale: str,
        tone: str,
        tag_count: int,
        existing_title: str,
        existing_body: str,
        existing_tags: list[str],
    ) -> dict[str, Any]:
        language = {
            "es-MX": "墨西哥西语（自然、口语、适合 TikTok）",
            "zh-CN": "简体中文",
            "en-US": "自然美式英语",
        }.get(locale, locale)
        tone_name = {
            "auto": "自动选择最适合画面的表达方式",
            "natural": "自然分享，像真人随手记录",
            "curiosity": "制造悬念和观看动机，但不标题党",
            "humor": "轻松幽默，允许一点点反差感",
            "conversion": "种草或收藏引导，但不夸大产品功效",
        }.get(tone, tone)
        prompt = f"""你是 TikTok 短视频视觉运营。先观察附带的视频关键画面，再结合创作者说明生成可直接发布的文案。

目标语言：{language}
表达风格：{tone_name}
素材文件名：{filename}
素材类型：{media_type}
画面尺寸：{width or '未知'} × {height or '未知'}
视频时长：{round(duration_seconds or 0, 1)} 秒
创作说明：{notes or '未填写'}
已有标题：{existing_title or '未填写'}
已有正文：{existing_body or '未填写'}
已有标签：{' '.join(existing_tags) or '未填写'}
标签数量：{tag_count} 个（保持在 3–5 个垂类相关标签）

要求：
1. 以你实际看到的画面为准，不臆测听不到的对白、声音或画面外信息。
2. visual_summary 用中文客观概括主体、动作、场景和氛围，约 25–60 字。
3. 生成 3 个不同角度的标题：一个自然、一个悬念、一个更有记忆点；每个都要短并可独立成立。
4. 正文按“钩子 + 画面上下文 + 可选互动CTA”组织，不照抄标题，不堆砌形容词。
5. 标签优先垂类和画面相关词，避免泛流量标签；只有确实合适时才使用 #parati、#fyp、#viral。
6. 不虚构产品功效、价格、地点、人物身份或事件结果。
7. 已有标题、正文和标签仅作为修改线索，可以明显改进，不要机械复述。
8. 只输出严格 JSON，不要 Markdown，不要解释。
9. JSON 格式：{{"visual_summary":"中文画面描述","titles":["标题1","标题2","标题3"],"title":"推荐标题","body":"发布正文","tags":["#标签"]}}
"""
        content: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
        content.extend(
            {
                "type": "image_url",
                "image_url": {"url": image_url, "detail": "low"},
            }
            for image_url in image_urls[:5]
        )
        data = await self._request(
            "POST",
            "/ai/chat",
            base=self.settings.aitoearn_ai_base,
            json_body={
                "model": model,
                "messages": [
                    {
                        "role": "system",
                        "content": "你是严谨的视频视觉分析员和 TikTok 文案编辑，只返回要求的 JSON 对象。",
                    },
                    {"role": "user", "content": content},
                ],
                "temperature": 0.65,
            },
        )
        if not isinstance(data, dict):
            raise AiToEarnError("AI 返回格式异常", payload=data)
        content = data.get("content")
        if not isinstance(content, str):
            raise AiToEarnError("AI 没有返回文本内容", payload=data)
        result = parse_ai_json(content)
        titles = normalize_title_options(result.get("titles"))
        recommended_title = str(result.get("title", "")).strip()[:160]
        if recommended_title and recommended_title not in titles:
            titles.insert(0, recommended_title)
        if not recommended_title and titles:
            recommended_title = titles[0]
        return {
            "visual_summary": str(result.get("visual_summary", "")).strip()[:500],
            "titles": titles[:3],
            "title": recommended_title,
            "body": str(result.get("body", "")).strip()[:1800],
            "tags": normalize_tags(result.get("tags", []))[:tag_count],
            "model": model,
            "frame_count": len(image_urls[:5]),
            "vision_used": bool(image_urls),
            "usage": data.get("usage"),
        }


def parse_ai_json(raw: str) -> dict[str, Any]:
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.I)
        text = re.sub(r"\s*```$", "", text)
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        end = text.rfind("}")
        if start < 0 or end <= start:
            raise AiToEarnError("AI 返回内容不是有效 JSON", payload=raw[:1000])
        try:
            parsed = json.loads(text[start : end + 1])
        except json.JSONDecodeError as exc:
            raise AiToEarnError("AI 返回 JSON 无法解析", payload=raw[:1000]) from exc
    if not isinstance(parsed, dict):
        raise AiToEarnError("AI 返回内容不是 JSON 对象", payload=raw[:1000])
    return parsed


def normalize_tags(value: Any) -> list[str]:
    if isinstance(value, str):
        value = re.split(r"[\s,，]+", value)
    if not isinstance(value, list):
        return []
    result: list[str] = []
    seen: set[str] = set()
    for item in value:
        tag = str(item).strip().lstrip("#").strip()
        tag = re.sub(r"[^\w\u0080-\uffff]", "", tag)
        if not tag:
            continue
        normalized = f"#{tag}"
        key = normalized.casefold()
        if key not in seen:
            seen.add(key)
            result.append(normalized)
    return result


def normalize_title_options(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    result: list[str] = []
    seen: set[str] = set()
    for item in value:
        title = str(item).strip()[:160]
        key = title.casefold()
        if title and key not in seen:
            seen.add(key)
            result.append(title)
    return result

