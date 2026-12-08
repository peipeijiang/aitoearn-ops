#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import sys
from pathlib import Path
from typing import Any

import httpx


PRIVACY_CHOICES = (
    "SELF_ONLY",
    "PUBLIC_TO_EVERYONE",
    "MUTUAL_FOLLOW_FRIENDS",
    "FOLLOWER_OF_CREATOR",
)


class PublishStateNeedsCheck(RuntimeError):
    def __init__(self, draft_id: str, detail: str):
        self.draft_id = draft_id
        super().__init__(f"Draft {draft_id}: {detail}. Check its publish status before retrying.")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Upload a local video to the self-hosted AiToEarn Ops service and publish it without SSH."
    )
    parser.add_argument("video", type=Path, help="Local video path")
    parser.add_argument(
        "--base-url",
        default=os.getenv("AITOEARN_OPS_BASE_URL", "https://152.136.42.128:8080/ops"),
        help="Ops base URL",
    )
    parser.add_argument(
        "--account-id",
        action="append",
        default=[],
        help="TikTok account ID; repeat for multiple accounts. Auto-selects when only one exists.",
    )
    parser.add_argument(
        "--all-accounts",
        action="store_true",
        help="Publish to every available TikTok account instead of --account-id.",
    )
    parser.add_argument(
        "--privacy",
        choices=PRIVACY_CHOICES,
        default="SELF_ONLY",
        help="TikTok visibility; defaults to SELF_ONLY.",
    )
    parser.add_argument("--publish-at", help="ISO-8601 schedule time; omit to publish now.")
    parser.add_argument("--title", default="", help="Optional title override.")
    parser.add_argument("--body", default="", help="Optional caption override.")
    parser.add_argument("--tags", default="", help="Comma or space separated hashtags.")
    parser.add_argument("--notes", default="", help="Creative notes used by AI generation.")
    parser.add_argument(
        "--locale",
        choices=("es-MX", "zh-CN", "en-US"),
        default="es-MX",
        help="AI copy language.",
    )
    parser.add_argument(
        "--tone",
        choices=("auto", "natural", "curiosity", "humor", "conversion"),
        default="auto",
        help="AI copy tone.",
    )
    parser.add_argument(
        "--ai",
        action="store_true",
        help="Generate title, body, and hashtags from video frames before publishing.",
    )
    parser.add_argument(
        "--upload-only",
        action="store_true",
        help="Upload to the Ops library without creating a TikTok publish task.",
    )
    parser.add_argument("--timeout", type=float, default=600, help="HTTP timeout in seconds.")
    return parser


def parse_tags(value: str) -> list[str]:
    return [part for part in value.replace(",", " ").split() if part]


def choose_accounts(
    accounts: list[dict[str, Any]],
    requested_ids: list[str],
    all_accounts: bool,
) -> list[str]:
    tiktok = [
        item
        for item in accounts
        if item.get("type") == "tiktok" and item.get("id")
    ]
    if all_accounts:
        if not tiktok:
            raise ValueError("No available TikTok accounts")
        return [str(item["id"]) for item in tiktok]
    if requested_ids:
        known = {str(item["id"]) for item in tiktok}
        missing = [account_id for account_id in requested_ids if account_id not in known]
        if missing:
            raise ValueError(f"TikTok account not found: {', '.join(missing)}")
        return list(dict.fromkeys(requested_ids))
    if len(tiktok) == 1:
        return [str(tiktok[0]["id"])]
    if not tiktok:
        raise ValueError("No available TikTok accounts")
    choices = ", ".join(
        f"{item.get('nickname') or item.get('account')} ({item['id']})" for item in tiktok
    )
    raise ValueError(f"Multiple TikTok accounts available; pass --account-id: {choices}")


def response_json(response: httpx.Response) -> dict[str, Any]:
    try:
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        try:
            detail = response.json()
        except ValueError:
            detail = response.text
        raise RuntimeError(f"HTTP {response.status_code}: {detail}") from exc
    data = response.json()
    if not isinstance(data, dict):
        raise RuntimeError(f"Unexpected API response: {data!r}")
    return data


def ai_result_patch(result: dict[str, Any]) -> dict[str, Any]:
    patch: dict[str, Any] = {}
    title = str(result.get("title") or "").strip()
    body = str(result.get("body") or "").strip()
    tags = result.get("tags")
    if title:
        patch["title"] = title
    if body:
        patch["body"] = body
    if isinstance(tags, list) and tags:
        patch["tags"] = [str(tag).strip() for tag in tags if str(tag).strip()]
    return patch


def run(args: argparse.Namespace) -> dict[str, Any]:
    video = args.video.expanduser().resolve()
    if not video.is_file():
        raise ValueError(f"Video does not exist: {video}")

    base_url = args.base_url.rstrip("/")
    content_type = mimetypes.guess_type(video.name)[0] or "application/octet-stream"
    with httpx.Client(timeout=args.timeout, follow_redirects=True) as client:
        with video.open("rb") as handle:
            result = response_json(
                client.post(
                    f"{base_url}/api/drafts",
                    files={"file": (video.name, handle, content_type)},
                    data={
                        "title": args.title,
                        "notes": args.notes,
                        "locale": args.locale,
                    },
                )
            )
        draft = result["item"]
        draft_id = str(draft["id"])

        patch: dict[str, Any] = {}
        if args.title:
            patch["title"] = args.title
        if args.body:
            patch["body"] = args.body
        tags = parse_tags(args.tags)
        if tags:
            patch["tags"] = tags
        if patch:
            draft = response_json(
                client.patch(f"{base_url}/api/drafts/{draft_id}", json=patch)
            )

        ai_result: dict[str, Any] | None = None
        if args.ai:
            ai_result = response_json(
                client.post(
                    f"{base_url}/api/drafts/{draft_id}/ai",
                    json={
                        "notes": args.notes,
                        "locale": args.locale,
                        "tone": args.tone,
                        "tag_count": 5,
                        "title": draft.get("title", ""),
                        "body": draft.get("body", ""),
                        "tags": draft.get("tags", []),
                    },
                )
            )
            generated_patch = ai_result_patch(ai_result)
            if generated_patch:
                draft = response_json(
                    client.patch(f"{base_url}/api/drafts/{draft_id}", json=generated_patch)
                )
            else:
                draft = response_json(client.get(f"{base_url}/api/drafts/{draft_id}"))

        if args.upload_only:
            return {"draft": draft, "published": False, "ai": ai_result}

        accounts = response_json(client.get(f"{base_url}/api/accounts"))
        account_ids = choose_accounts(
            list(accounts.get("items", [])), args.account_id, args.all_accounts
        )
        publish_payload: dict[str, Any] = {
            "account_ids": account_ids,
            "privacy": args.privacy,
        }
        if args.publish_at:
            publish_payload["publish_at"] = args.publish_at
        try:
            response = client.post(
                f"{base_url}/api/drafts/{draft_id}/publish", json=publish_payload
            )
        except httpx.RequestError as exc:
            raise PublishStateNeedsCheck(draft_id, "publish response was not received") from exc
        try:
            published = response_json(response)
        except (RuntimeError, ValueError) as exc:
            if response.status_code == 409 or response.status_code >= 500 or response.is_success:
                raise PublishStateNeedsCheck(
                    draft_id, f"publish response was inconclusive (HTTP {response.status_code})"
                ) from exc
            raise
        if not isinstance(published.get("item"), dict):
            raise PublishStateNeedsCheck(draft_id, "publish response did not include the draft")
        return {
            "draft": published["item"],
            "flow": published.get("flow"),
            "account_ids": account_ids,
            "published": True,
        }


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        result = run(args)
    except (OSError, RuntimeError, ValueError) as exc:
        parser.exit(1, f"error: {exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
