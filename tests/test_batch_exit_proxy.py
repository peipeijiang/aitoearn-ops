"""Batch-login cloud v3 rows: one exit address and relay per line.

The browser never starts here — `schedule_auto_logins` is stubbed out so the
endpoint can be checked on its own: how a line is parsed, what reaches the
vault, and what happens to its neighbours when a line is malformed.
"""
from __future__ import annotations

import sqlite3
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.cloud_network import network_summary
from app.proxy_bridge import parse_exit_proxy, parse_relay_proxy


BATCH_URL = "/api/authorization-tasks/batch-auto"


def establish_session(client: TestClient) -> None:
    response = client.post("/api/authorization-session", json={})
    assert response.status_code == 200
    client.headers["Cookie"] = f"{main.OPERATOR_COOKIE}={response.cookies[main.OPERATOR_COOKIE]}"


@pytest.fixture()
def batch(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "settings", replace(
        main.settings, data_dir=tmp_path, public_base_url="http://testserver", viewer_allow_insecure_test=True))
    monkeypatch.setattr(main, "schedule_auto_logins", lambda: None)
    with TestClient(main.app, headers={"Origin": "http://testserver"}) as client:
        establish_session(client)
        yield client


def task_notes() -> list[str]:
    with sqlite3.connect(main.settings.db_path) as conn:
        return [row[0] for row in conn.execute("SELECT note FROM authorization_tasks ORDER BY rowid")]


# --------------------------------------------------------------------------
# parsing
# --------------------------------------------------------------------------
def test_parse_exit_proxy_builds_four_part_endpoints():
    socks = parse_exit_proxy("203.166.135.206:443:oZBVNsKQ:QeS2vDcy", "socks5")
    assert socks["server"] == "socks5://203.166.135.206:443"
    assert (socks["scheme"], socks["host"], socks["port"]) == ("socks5", "203.166.135.206", "443")
    assert socks["username"] == "oZBVNsKQ" and socks["password"] == "QeS2vDcy"

    http = parse_exit_proxy("203.166.135.206:443:oZBVNsKQ:QeS2vDcy", "http")
    assert http["server"] == "http://203.166.135.206:443"

    with pytest.raises(ValueError, match="缺少密码"):
        parse_exit_proxy("203.166.135.206:443:oZBVNsKQ")
    with pytest.raises(ValueError, match="缺少端口"):
        parse_exit_proxy("203.166.135.206")
    with pytest.raises(ValueError, match="端口必须是数字"):
        parse_exit_proxy("203.166.135.206:https:user:pass")
    with pytest.raises(ValueError, match="协议"):
        parse_exit_proxy("203.166.135.206:443:user:pass", "ftp")


def test_parse_relay_proxy_accepts_optional_credentials():
    assert parse_relay_proxy("") is None
    plain = parse_relay_proxy("172.18.0.10:7890")
    assert plain["server"] == "http://172.18.0.10:7890" and plain["username"] == ""
    authed = parse_relay_proxy("172.18.0.10:7890:hk:secret")
    assert (authed["username"], authed["password"]) == ("hk", "secret")
    with pytest.raises(ValueError, match="缺少密码"):
        parse_relay_proxy("172.18.0.10:7890:hk")


# --------------------------------------------------------------------------
# endpoint
# --------------------------------------------------------------------------
def test_batch_row_carries_exit_relay_and_protocol(batch):
    response = batch.post(BATCH_URL, json={"entries": [
        {"login": "sg1@example.com", "password": "P1!",
         "exit": "203.166.135.206:443:oZBVNsKQ:QeS2vDcy", "protocol": "http"},
        {"login": "sg2@example.com", "password": "P2!",
         "exit": "198.51.100.9:1080:hk-user:hk-pass", "relay": "172.18.0.10:7890"},
    ]})
    assert response.status_code == 201
    items = response.json()["items"]
    assert [item["item"]["note"] for item in items] == ["sg1@example.com", "sg2@example.com"]

    first = main.retryable_auto_credentials[items[0]["item"]["id"]]["explicit_proxy"]
    assert first["server"] == "http://203.166.135.206:443"
    assert (first["username"], first["password"]) == ("oZBVNsKQ", "QeS2vDcy")
    assert "relay" not in first
    assert items[0]["item"]["proxy_label"] == "http://203.166.135.206:443"

    second = main.retryable_auto_credentials[items[1]["item"]["id"]]["explicit_proxy"]
    assert second["server"] == "socks5://198.51.100.9:1080"
    assert second["relay"]["server"] == "http://172.18.0.10:7890"
    assert network_summary({**second, "type": "external"}) == {
        "exit": "198.51.100.9:1080", "relay": "自定义中转", "relay_mode": "custom",
        "exit_kind": "external", "exit_label": "198.51.100.9:1080",
        "exit_server": "socks5://198.51.100.9:1080", "relay_server": "http://172.18.0.10:7890",
        "relay_host": "172.18.0.10", "exit_has_auth": True, "relay_has_auth": False}

    saved = main._credential_vault().get(items[1]["item"]["id"])
    assert saved["explicit_proxy"]["relay"]["server"] == "http://172.18.0.10:7890"


def test_batch_row_without_relay_has_no_configured_relay(batch):
    response = batch.post(BATCH_URL, json={"entries": [
        {"login": "sg3@example.com", "password": "P3!", "exit": "203.166.135.206:443:u:pw"},
    ]})
    assert response.status_code == 201
    task_id = response.json()["items"][0]["item"]["id"]
    proxy = main.retryable_auto_credentials[task_id]["explicit_proxy"]
    assert proxy["scheme"] == "socks5" and "relay" not in proxy
    assert network_summary({**proxy, "type": "external"}) == {
        "exit": "203.166.135.206:443", "relay": "未配置中转", "relay_mode": "none",
        "exit_kind": "external", "exit_label": "203.166.135.206:443",
        "exit_server": "socks5://203.166.135.206:443", "exit_has_auth": True}


def test_bad_exit_row_reports_its_index_and_keeps_neighbours(batch):
    response = batch.post(BATCH_URL, json={"entries": [
        {"login": "bad@example.com", "password": "P0!", "exit": "203.166.135.206:443:only-a-user"},
        {"login": "good@example.com", "password": "P1!", "exit": "203.166.135.206:443:u:pw"},
    ]})
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert detail["errors"][0]["index"] == 1
    assert detail["message"].startswith("第 1 行") and "缺少密码" in detail["message"]
    assert [item["item"]["note"] for item in detail["items"]] == ["good@example.com"]
    assert task_notes() == ["good@example.com"]


def test_relay_without_exit_is_reported_per_row(batch):
    response = batch.post(BATCH_URL, json={"entries": [
        {"login": "relay@example.com", "password": "P1!", "relay": "自定义中转"},
    ]})
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert detail["message"] == "第 1 行填写了中转代理但没有出口代理"
    assert "items" not in detail
    assert task_notes() == []


def test_batch_rejects_unknown_protocol_and_long_workspace_name(batch):
    bad_protocol = batch.post(BATCH_URL, json={"entries": [
        {"login": "u@example.com", "password": "P1!", "exit": "203.166.135.206:443:u:pw", "protocol": "ftp"},
    ]})
    assert bad_protocol.status_code == 422
    long_name = batch.post(BATCH_URL, json={"entries": [
        {"login": "u@example.com", "password": "P1!", "workspace_name": "x" * 41},
    ]})
    assert long_name.status_code == 422
    assert task_notes() == []
