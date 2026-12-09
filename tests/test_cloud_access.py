from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import cloud_access, main

ORIGIN = "https://testserver"
LOGIN = "/api/cloud-login"
CATALOG = "/api/cloud-spaces/rpa/scripts"


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.setenv("OPS_CLOUD_USERNAME", "gxwang9")
    monkeypatch.setenv("OPS_CLOUD_DEVICE_KEY", "x" * 64)
    monkeypatch.delenv("OPS_CLOUD_PASSWORD", raising=False)
    monkeypatch.setattr(cloud_access, "settings", SimpleNamespace(db_path=tmp_path / "test.sqlite3"))
    return TestClient(main.app, base_url=ORIGIN)


def login(client, username="gxwang9", code="", origin=ORIGIN):
    return client.post(LOGIN, headers={"Origin": origin}, json={"username": username, "code": code})


def test_pairing_authorizes_only_one_device_and_username(client):
    assert 'id="pairing-fields" >' in client.get("/cloud-space").text
    assert client.get(CATALOG).status_code == 401
    assert login(client).status_code == 401
    code = cloud_access.issue_pairing_code()
    assert login(client, username="someone-else", code=code).status_code == 401
    assert login(client, code=code, origin="https://other.test").status_code == 403
    paired = login(client, code=code)
    assert paired.status_code == 204
    for header in paired.headers.get_list("set-cookie"):
        assert all(attribute in header.lower() for attribute in ("httponly", "secure", "samesite=strict"))
    assert client.get(CATALOG).status_code == 200
    assert client.post("/api/cloud-spaces", json={"name": "CSRF"}).status_code == 403
    client.cookies.delete(cloud_access.SESSION_COOKIE)
    assert client.get(CATALOG).status_code == 401
    assert 'id="pairing-fields" hidden>' in client.get("/cloud-space").text
    assert login(client).status_code == 204
    client.cookies.clear()
    assert login(client, code=code).status_code == 401


def test_rotation_and_expiration_revoke_access(client, monkeypatch):
    start = cloud_access.time.time()
    code = cloud_access.issue_pairing_code()
    monkeypatch.setattr(cloud_access.time, "time", lambda: start + 601)
    assert login(client, code=code).status_code == 401
    assert login(client, code=cloud_access.issue_pairing_code()).status_code == 204
    monkeypatch.setattr(cloud_access.time, "time", lambda: start + 601 + cloud_access.SESSION_TTL + 1)
    assert client.get(CATALOG).status_code == 401
    assert login(client).status_code == 204
    monkeypatch.setenv("OPS_CLOUD_DEVICE_KEY", "y" * 64)
    assert client.get(CATALOG).status_code == 401
    assert login(client).status_code == 401


def test_legacy_basic_challenge(client, monkeypatch):
    monkeypatch.delenv("OPS_CLOUD_DEVICE_KEY")
    monkeypatch.setenv("OPS_CLOUD_PASSWORD", "legacy")
    assert client.get("/cloud-space").headers["www-authenticate"].startswith("Basic ")
    assert client.get("/cloud-space", auth=("gxwang9", "legacy")).status_code == 200


def test_passwordless_account_enters_with_username_only(client, monkeypatch):
    monkeypatch.setenv("OPS_CLOUD_PASSWORDLESS_ACCOUNTS", "gxwang9")
    page = client.get("/cloud-space").text
    assert 'id="pairing-fields" hidden>' in page
    assert 'value="gxwang9"' in page
    assert login(client).status_code == 204
    assert client.get(CATALOG).status_code == 200


def test_passwordless_does_not_open_other_accounts(client, monkeypatch):
    monkeypatch.setenv("OPS_CLOUD_PASSWORDLESS_ACCOUNTS", "gxwang9")
    assert login(client, username="someone-else").status_code == 401
    code = cloud_access.issue_pairing_code()
    assert login(client, username="someone-else", code=code).status_code == 401
