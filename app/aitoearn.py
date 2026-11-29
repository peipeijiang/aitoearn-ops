from __future__ import annotations

import json
import mimetypes
import re
from pathlib import Path
from typing import Any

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

    async def list_accounts(self) -> list[dict[str, Any]]:
        data = await self._request("GET", "/v2/channels/accounts")
        accounts = data.get("list", []) if isinstance(data, dict) else []
        return [
            {
                "id": item.get("id"),
                "type": item.get("type"),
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
        notes: str,
        locale: str,
        tag_count: int,
    ) -> dict[str, Any]:
        language = {
            "es-MX": "墨西哥西语（自然、口语、适合 TikTok）",
            "zh-CN": "简体中文",
            "en-US": "自然美式英语",
        }.get(locale, locale)
        prompt = f"""你是短视频内容运营。请根据素材信息生成可直接发布到 TikTok 的文案。
语言：{language}
素材文件名：{filename}
素材类型：{media_type}
创作说明：{notes or '未填写'}
标签数量：{tag_count}

要求：
1. 标题短、有钩子，避免夸张承诺和无法证实的产品功效。
2. 正文自然，以一两句话制造观看动机，可以带一个问题。
3. 标签必须与内容直接相关，使用目标语言，必须以 # 开头，不重复。
4. 只输出严格 JSON，不要 Markdown，不要解释。
5. JSON 格式：{{"title":"...","body":"...","tags":["#..."]}}
"""
        data = await self._request(
            "POST",
            "/ai/chat",
            base=self.settings.aitoearn_ai_base,
            json_body={
                "model": model,
                "messages": [
                    {
                        "role": "system",
                        "content": "你只返回符合要求的 JSON 对象。",
                    },
                    {"role": "user", "content": prompt},
                ],
                "temperature": 0.75,
            },
        )
        if not isinstance(data, dict):
            raise AiToEarnError("AI 返回格式异常", payload=data)
        content = data.get("content")
        if not isinstance(content, str):
            raise AiToEarnError("AI 没有返回文本内容", payload=data)
        result = parse_ai_json(content)
        return {
            "title": str(result.get("title", "")).strip()[:160],
            "body": str(result.get("body", "")).strip()[:1800],
            "tags": normalize_tags(result.get("tags", [])),
            "model": model,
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

