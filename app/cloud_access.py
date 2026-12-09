"""Single-operator access for the Cloud browser and its control API."""
from __future__ import annotations

import base64
import binascii
import hmac
import os
import secrets
import time
from urllib.parse import urlsplit

from fastapi import HTTPException, Request

from app.config import settings
from app.db import connect

DEVICE_COOKIE = "ops_cloud_device"
SESSION_COOKIE = "ops_cloud_session"
DEVICE_TTL = 30 * 86400
SESSION_TTL = 12 * 3600
PAIRING_TTL = 600


def device_login_enabled() -> bool:
    return len(os.getenv("OPS_CLOUD_DEVICE_KEY", "")) >= 32


def operator_name() -> str:
    return os.getenv("OPS_CLOUD_USERNAME", "operator")


def passwordless_accounts() -> tuple[str, ...]:
    """Accounts that may enter with a username alone, without a pairing code."""
    raw = os.getenv("OPS_CLOUD_PASSWORDLESS_ACCOUNTS", "")
    return tuple(item.strip() for item in raw.split(",") if item.strip())


def passwordless_login(username: str) -> bool:
    return username.strip() in passwordless_accounts()


def _equal(left: str, right: str) -> bool:
    return secrets.compare_digest(left.encode(), right.encode())


def _signature(kind: str, value: str) -> str:
    key = os.environ["OPS_CLOUD_DEVICE_KEY"].encode()
    message = f"{kind}:{operator_name()}:{value}".encode()
    return hmac.digest(key, message, "sha256").hex()


def _issue_cookie(kind: str, lifetime: int, *, device: str = "") -> str:
    value = f"{int(time.time()) + lifetime}.{secrets.token_urlsafe(24)}"
    signature = _signature(kind, value + "|" + device)
    return f"{value}.{signature}"


def _valid_cookie(kind: str, token: str, *, device: str = "") -> bool:
    if not device_login_enabled() or len(token) > 150:
        return False
    try:
        value, signature = token.rsplit(".", 1)
        expiry = int(value.split(".", 1)[0])
    except ValueError:
        return False
    return expiry > time.time() and _equal(signature, _signature(kind, value + "|" + device))


def require_cloud_transport(request: Request) -> None:
    if request.url.scheme != "https" and request.url.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise HTTPException(403, "Cloud workspaces require HTTPS")


def _require_origin(request: Request, *, required: bool = False) -> None:
    origin = request.headers.get("origin", "")
    expected = f"{request.url.scheme}://{request.url.netloc}"
    if request.headers.get("sec-fetch-site") == "cross-site" or ((origin or required) and origin != expected):
        raise HTTPException(403, "Cloud controls require same-origin access")


def _valid_basic(request: Request, password: str) -> bool:
    if not password:
        return False
    try:
        scheme, encoded = request.headers.get("authorization", "").split(" ", 1)
        username, supplied = base64.b64decode(encoded, validate=True).decode().split(":", 1)
    except (ValueError, UnicodeError, binascii.Error):
        return False
    return scheme.lower() == "basic" and _equal(username, operator_name()) and _equal(supplied, password)


def require_cloud_operator(request: Request) -> None:
    password = os.getenv("OPS_CLOUD_PASSWORD", "")
    device_login = device_login_enabled()
    if not password and not device_login:
        raise HTTPException(503, "Cloud workspace access has not been configured")
    require_cloud_transport(request)
    session = request.cookies.get(SESSION_COOKIE, "")
    device = request.cookies.get(DEVICE_COOKIE, "")
    valid_device_session = _valid_cookie(DEVICE_COOKIE, device) and _valid_cookie(SESSION_COOKIE, session, device=device)
    if not valid_device_session and not _valid_basic(request, password):
        headers = None if device_login else {"WWW-Authenticate": 'Basic realm="AiToEarn Cloud"'}
        raise HTTPException(401, "Cloud operator credentials required", headers=headers)
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        _require_origin(request, required=valid_device_session)


def _pairing_table(conn) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS cloud_device_pairing (
        slot INTEGER PRIMARY KEY CHECK(slot = 1), digest TEXT NOT NULL, expires INTEGER NOT NULL
    )""")


def issue_pairing_code() -> str:
    """Called by the deployment administrator from inside the Ops service."""
    if not device_login_enabled():
        raise RuntimeError("Configure OPS_CLOUD_DEVICE_KEY first")
    code = secrets.token_urlsafe(24)
    with connect(settings.db_path) as conn:
        _pairing_table(conn)
        conn.execute("INSERT OR REPLACE INTO cloud_device_pairing VALUES (1, ?, ?)",
                     (_signature("pairing", code), int(time.time()) + PAIRING_TTL))
    return code


def _consume_pairing_code(code: str) -> bool:
    if not code:
        return False
    with connect(settings.db_path) as conn:
        _pairing_table(conn)
        deleted = conn.execute("DELETE FROM cloud_device_pairing WHERE slot=1 AND digest=? AND expires>?",
                               (_signature("pairing", code), int(time.time())))
        return deleted.rowcount == 1


def device_is_trusted(request: Request) -> bool:
    return _valid_cookie(DEVICE_COOKIE, request.cookies.get(DEVICE_COOKIE, ""))


def device_login(request: Request, username: str, code: str) -> dict[str, tuple[str, int]]:
    if not device_login_enabled():
        raise HTTPException(404)
    require_cloud_transport(request)
    _require_origin(request, required=True)
    if not _equal(username.strip(), operator_name()):
        raise HTTPException(401, "用户名或设备授权无效。")
    cookies = {}
    device = request.cookies.get(DEVICE_COOKIE, "")
    if not _valid_cookie(DEVICE_COOKIE, device):
        if not (not code.strip() and passwordless_login(username)):
            if not _consume_pairing_code(code.strip()):
                raise HTTPException(401, "请授权此浏览器，或检查授权码是否已使用或过期。")
        device = _issue_cookie(DEVICE_COOKIE, DEVICE_TTL)
        cookies[DEVICE_COOKIE] = (device, DEVICE_TTL)
    cookies[SESSION_COOKIE] = (_issue_cookie(SESSION_COOKIE, SESSION_TTL, device=device), SESSION_TTL)
    return cookies


if __name__ == "__main__":
    print(issue_pairing_code())
