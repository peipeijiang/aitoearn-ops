"""RFC 6238 TOTP generation with no third-party dependency.

Secrets may be a raw Base32 value or a full ``otpauth://totp/...`` URI.  The
latter is what authenticator apps export in their QR codes, so accepting it
lets a batch sheet keep the original provisioning string.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
import struct
import time
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

_ALGORITHMS = {"SHA1": hashlib.sha1, "SHA256": hashlib.sha256, "SHA512": hashlib.sha512}
_BASE32_RE = re.compile(r"^[A-Z2-7]+$")


@dataclass(frozen=True)
class TotpConfig:
    secret: str
    digits: int = 6
    period: int = 30
    algorithm: str = "SHA1"


def parse_totp_secret(value: str) -> TotpConfig:
    """Validate a Base32 secret or otpauth URI and return its parameters.

    Raises ``ValueError`` with a user-facing Chinese message on bad input.
    """
    raw = (value or "").strip()
    if not raw:
        raise ValueError("2FA 密钥为空")
    digits, period, algorithm = 6, 30, "SHA1"
    if raw.lower().startswith("otpauth://"):
        parsed = urlsplit(raw)
        if parsed.scheme.lower() != "otpauth" or parsed.netloc.lower() != "totp":
            raise ValueError("只支持 otpauth://totp/... 形式的 2FA 密钥")
        query = parse_qs(parsed.query)
        secret = (query.get("secret") or [""])[0]
        try:
            digits = int((query.get("digits") or ["6"])[0])
            period = int((query.get("period") or ["30"])[0])
        except (TypeError, ValueError) as exc:
            raise ValueError("2FA 密钥的 digits/period 参数无效") from exc
        algorithm = (query.get("algorithm") or ["SHA1"])[0].upper()
    else:
        secret = raw

    secret = re.sub(r"[\s-]+", "", secret).upper().rstrip("=")
    if not secret or not _BASE32_RE.fullmatch(secret):
        raise ValueError("2FA 密钥不是有效的 Base32（只能包含 A-Z 和 2-7）")
    if not 1 <= digits <= 10:
        raise ValueError("2FA 验证码位数必须在 1 到 10 之间")
    if not 15 <= period <= 120:
        raise ValueError("2FA 刷新周期必须在 15 到 120 秒之间")
    if algorithm not in _ALGORITHMS:
        raise ValueError("2FA 算法只支持 SHA1、SHA256 或 SHA512")
    padded = secret + "=" * ((8 - len(secret) % 8) % 8)
    try:
        base64.b32decode(padded, casefold=True)
    except Exception as exc:
        raise ValueError("2FA 密钥不是有效的 Base32") from exc
    return TotpConfig(secret=secret, digits=digits, period=period, algorithm=algorithm)


def generate_totp(value: str, *, for_time: float | None = None) -> str:
    """Return the current (or supplied-time) TOTP code for a secret/URI."""
    config = parse_totp_secret(value)
    timestamp = time.time() if for_time is None else float(for_time)
    counter = int(timestamp // config.period)
    key = base64.b32decode(config.secret + "=" * ((8 - len(config.secret) % 8) % 8))
    digest = hmac.new(
        key,
        struct.pack(">Q", counter),
        _ALGORITHMS[config.algorithm],
    ).digest()
    offset = digest[-1] & 0x0F
    code = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(code % (10 ** config.digits)).zfill(config.digits)
