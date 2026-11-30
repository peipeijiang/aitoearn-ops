from __future__ import annotations

import pytest

from scripts.publish_local import ai_result_patch, choose_accounts, parse_tags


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
