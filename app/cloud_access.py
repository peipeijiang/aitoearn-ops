"""Cloud spaces share one operator account per Ops installation."""
from __future__ import annotations

import base64
import binascii
import os
import secrets
from urllib.parse import urlsplit

from fastapi import HTTPException, Request


def require_cloud_operator(request: Request) -> None:
    password = os.getenv("OPS_CLOUD_PASSWORD", "")
    if not password:
        raise HTTPException(503, "Cloud workspace access has not been configured")
    if request.url.scheme != "https" and request.url.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise HTTPException(403, "Cloud workspaces require HTTPS")
    auth = request.headers.get("authorization", "")
    try:
        scheme, encoded = auth.split(" ", 1)
        username, supplied = base64.b64decode(encoded, validate=True).decode().split(":", 1)
    except (ValueError, UnicodeError, binascii.Error):
        scheme, username, supplied = "", "", ""
    if (scheme.lower() != "basic"
            or not secrets.compare_digest(username.encode(), os.getenv("OPS_CLOUD_USERNAME", "operator").encode())
            or not secrets.compare_digest(supplied.encode(), password.encode())):
        raise HTTPException(401, "Cloud operator credentials required", headers={"WWW-Authenticate": 'Basic realm="AiToEarn Cloud"'})
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        origin = urlsplit(request.headers.get("origin", ""))
        if request.headers.get("sec-fetch-site") == "cross-site" or (
            origin.scheme and (origin.scheme, origin.netloc) != (request.url.scheme, request.url.netloc)
        ):
            raise HTTPException(403, "Cloud controls require same-origin access")
