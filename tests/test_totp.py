import base64

import pytest

from app.totp import generate_totp, parse_totp_secret


def _b32(value: bytes) -> str:
    return base64.b32encode(value).decode("ascii").rstrip("=")


def test_rfc6238_sha1_vectors_and_otpauth_uri():
    secret = _b32(b"12345678901234567890")
    assert generate_totp(secret, for_time=59) == "287082"
    assert generate_totp(secret, for_time=1111111109) == "081804"
    uri = f"otpauth://totp/TikTok:demo?secret={secret}&digits=8&period=30&algorithm=SHA1"
    assert generate_totp(uri, for_time=59) == "94287082"
    config = parse_totp_secret(uri)
    assert (config.digits, config.period, config.algorithm) == (8, 30, "SHA1")


def test_totp_rejects_invalid_secrets_and_parameters():
    for value in ("", "not base32!", "ABC", "otpauth://hotp/x?secret=GEZDGNBV"):
        with pytest.raises(ValueError):
            parse_totp_secret(value)
    secret = _b32(b"12345678901234567890")
    with pytest.raises(ValueError):
        parse_totp_secret(f"otpauth://totp/x?secret={secret}&digits=99")
