from __future__ import annotations

import argparse
from contextlib import contextmanager

import httpx
import pytest

from scripts.publish_local import (
    PublishStateNeedsCheck,
    ai_result_patch,
    build_parser,
    choose_accounts,
    parse_tags,
    run,
)


def test_parse_tags_accepts_commas_spaces_and_hashes():
    assert parse_tags("#retro, #digicam  #pose") == ["#retro", "#digicam", "#pose"]


def test_ai_result_patch_maps_generated_copy():
    assert ai_result_patch(
        {"title": "Título", "body": "Texto", "tags": ["#retro", ""]}
    ) == {"title": "Título", "body": "Texto", "tags": ["#retro"]}


def test_choose_accounts_auto_selects_single_tiktok():
    accounts = [
        {"id": "youtube-1", "type": "youtube"},
        {"id": "tiktok-1", "type": "tiktok"},
    ]
    assert choose_accounts(accounts, [], False) == ["tiktok-1"]


def test_choose_accounts_requires_explicit_id_for_multiple():
    accounts = [
        {"id": "tiktok-1", "type": "tiktok", "nickname": "A"},
        {"id": "tiktok-2", "type": "tiktok", "nickname": "B"},
    ]
    with pytest.raises(ValueError, match="--account-id"):
        choose_accounts(accounts, [], False)


def test_choose_accounts_supports_all():
    accounts = [
        {"id": "tiktok-1", "type": "tiktok"},
        {"id": "tiktok-2", "type": "tiktok"},
    ]
    assert choose_accounts(accounts, [], True) == ["tiktok-1", "tiktok-2"]


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


class FakeClient:
    def __init__(self):
        self.requests = []

    def post(self, url, **kwargs):
        self.requests.append(("POST", url, kwargs))
        return FakeResponse({"item": {"id": "draft-1", "title": "Video"}})

    def patch(self, url, **kwargs):
        self.requests.append(("PATCH", url, kwargs))
        return FakeResponse({"id": "draft-1", "title": "Video"})

    def get(self, url, **kwargs):
        self.requests.append(("GET", url, kwargs))
        return FakeResponse({"items": [{"id": "tiktok-1", "type": "tiktok"}]})


def test_upload_only_without_ai_does_not_reference_unset_ai_result(tmp_path, monkeypatch):
    video = tmp_path / "video.mp4"
    video.write_bytes(b"not-a-real-video")
    fake = FakeClient()

    @contextmanager
    def fake_client(*args, **kwargs):
        yield fake

    monkeypatch.setattr("scripts.publish_local.httpx.Client", fake_client)
    args = argparse.Namespace(
        video=video,
        base_url="http://example.test/ops",
        title="",
        body="",
        tags="",
        notes="",
        locale="es-MX",
        tone="auto",
        ai=False,
        upload_only=True,
        timeout=30,
        account_id=[],
        all_accounts=False,
        privacy="SELF_ONLY",
        publish_at=None,
    )

    result = run(args)

    assert result == {
        "draft": {"id": "draft-1", "title": "Video"},
        "published": False,
        "ai": None,
    }
    assert [request[0] for request in fake.requests] == ["POST"]


@pytest.mark.parametrize("status", [None, 409, 502, 200])
def test_uncertain_submission_reports_draft_id_without_retrying(tmp_path, monkeypatch, status):
    video = tmp_path / "video.mp4"
    video.write_bytes(b"video fixture")

    class UncertainClient(FakeClient):
        def post(self, url, **kwargs):
            if not url.endswith("/publish"):
                return super().post(url, **kwargs)
            self.requests.append(("POST", url, kwargs))
            request = httpx.Request("POST", url)
            if status is None:
                raise httpx.ReadTimeout("timed out", request=request)
            return httpx.Response(status, json={}, request=request)

    fake = UncertainClient()

    @contextmanager
    def fake_client(*args, **kwargs):
        yield fake

    monkeypatch.setattr("scripts.publish_local.httpx.Client", fake_client)
    args = build_parser().parse_args([str(video), "--account-id", "tiktok-1"])

    with pytest.raises(PublishStateNeedsCheck, match="Check its publish status") as exc:
        run(args)

    assert exc.value.draft_id == "draft-1"
    assert sum(url.endswith("/publish") for _, url, _ in fake.requests) == 1
