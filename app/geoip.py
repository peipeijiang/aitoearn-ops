"""Country lookup for proxy hops, cached in SQLite.

A card that prints `203.166.135.206` asks an operator to remember which number is
Singapore. The lookup costs one request per address per month, so the row can
carry the country without the page calling anything.
"""
from __future__ import annotations

import asyncio
import ipaddress
import json
import socket
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app.db import connect

SCHEMA = """
CREATE TABLE IF NOT EXISTS geo_cache (
    address TEXT PRIMARY KEY,
    ip TEXT NOT NULL DEFAULT '',
    country_code TEXT NOT NULL DEFAULT '',
    country TEXT NOT NULL DEFAULT '',
    city TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);
"""

TTL = timedelta(days=30)
_READY: set[str] = set()
ENDPOINT = "http://ip-api.com/json/{ip}?fields=status,country,countryCode,city"
FALLBACK = "https://ipwho.is/{ip}"
# An operator reads a country, not an ISO code. Unknown codes fall back to the code.
NAMES = {
    "SG": "新加坡", "US": "美国", "JP": "日本", "HK": "香港", "TW": "台湾", "GB": "英国",
    "DE": "德国", "NL": "荷兰", "FR": "法国", "CA": "加拿大", "AU": "澳大利亚", "KR": "韩国",
    "MY": "马来西亚", "TH": "泰国", "VN": "越南", "ID": "印尼", "PH": "菲律宾", "IN": "印度",
    "BR": "巴西", "RU": "俄罗斯", "TR": "土耳其", "AE": "阿联酋", "IE": "爱尔兰", "SE": "瑞典",
    "CH": "瑞士", "ES": "西班牙", "IT": "意大利", "PL": "波兰", "FI": "芬兰", "NO": "挪威",
    "DK": "丹麦", "AT": "奥地利", "BE": "比利时", "CZ": "捷克", "UA": "乌克兰", "IL": "以色列",
    "MX": "墨西哥", "AR": "阿根廷", "CL": "智利", "ZA": "南非", "EG": "埃及", "SA": "沙特",
    "PK": "巴基斯坦", "BD": "孟加拉", "KH": "柬埔寨", "LA": "老挝", "MM": "缅甸", "NP": "尼泊尔",
}


def init_geo_schema(path: Path) -> None:
    with connect(path) as conn:
        conn.executescript(SCHEMA)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _fresh(updated_at: str) -> bool:
    try:
        return _now() - datetime.fromisoformat(updated_at) <= TTL
    except ValueError:
        return False


def _row(row: Any) -> dict[str, Any]:
    code = str(row["country_code"] or "").upper()
    return {
        "ip": row["ip"],
        "country_code": code,
        # Cached rows predate the localized names, so the code decides the label.
        "country": NAMES.get(code, row["country"]),
        "city": row["city"],
    }


def _ensure(path: Path) -> None:
    key = str(path)
    if key not in _READY:
        init_geo_schema(path)
        _READY.add(key)


def _cached(path: Path, address: str, *, fresh_only: bool) -> dict[str, Any] | None:
    _ensure(path)
    with connect(path) as conn:
        row = conn.execute("SELECT * FROM geo_cache WHERE address = ?", (address,)).fetchone()
    if row is None:
        return None
    if fresh_only and not _fresh(row["updated_at"]):
        return None
    return _row(row)


def _store(path: Path, address: str, data: dict[str, Any]) -> None:
    _ensure(path)
    with connect(path) as conn:
        conn.execute(
            "INSERT INTO geo_cache (address, ip, country_code, country, city, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(address) DO UPDATE SET ip = excluded.ip,"
            " country_code = excluded.country_code, country = excluded.country,"
            " city = excluded.city, updated_at = excluded.updated_at",
            (address, data.get("ip", ""), data.get("country_code", ""),
             data.get("country", ""), data.get("city", ""), _now().isoformat()),
        )


def resolve_host(host: str) -> str:
    """Resolve a host to one IPv4 address. Empty when it does not resolve."""
    try:
        infos = socket.getaddrinfo(host, None, socket.AF_INET)
    except OSError:
        return ""
    return infos[0][4][0] if infos else ""


def _public(address: str) -> bool:
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return False
    return not (parsed.is_private or parsed.is_loopback or parsed.is_link_local)


def _get_json(url: str) -> dict[str, Any] | None:
    request = urllib.request.Request(url, headers={"User-Agent": "aitoearn-ops/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=6) as response:
            payload = json.loads(response.read().decode("utf-8", "replace"))
    except (OSError, ValueError):
        return None
    return payload if isinstance(payload, dict) else None


def _named(code: str, country: str) -> dict[str, Any]:
    return {"country_code": code, "country": NAMES.get(code, country)}


def _fetch(address: str) -> dict[str, Any] | None:
    quoted = urllib.parse.quote(address)
    payload = _get_json(ENDPOINT.format(ip=quoted))
    if payload and payload.get("status") == "success":
        code = str(payload.get("countryCode") or "").upper()
        if code:
            return {"ip": address, **_named(code, str(payload.get("country") or "")),
                    "city": str(payload.get("city") or "")}
    # The free endpoint rate-limits bursts; one fallback keeps a row from going blank.
    fallback = _get_json(FALLBACK.format(ip=quoted))
    if fallback and fallback.get("success", True) and fallback.get("country_code"):
        code = str(fallback.get("country_code") or "").upper()
        return {"ip": address, **_named(code, str(fallback.get("country") or "")),
                "city": str(fallback.get("city") or "")}
    return None


def _lookup_blocking(path: Path, address: str) -> dict[str, Any] | None:
    cached = _cached(path, address, fresh_only=True)
    if cached is not None:
        return cached
    if not _public(address):
        return None
    fresh = _fetch(address)
    if fresh is None:
        return _cached(path, address, fresh_only=False)
    _store(path, address, fresh)
    return fresh


async def lookup(path: Path, address: str) -> dict[str, Any] | None:
    """Country for one address, cached for a month. None when unknown."""
    clean = (address or "").strip()
    if not clean:
        return None
    return await asyncio.to_thread(_lookup_blocking, path, clean)


async def locate(path: Path, host_or_ip: str) -> dict[str, Any] | None:
    """Country for a host or address. Resolves a hostname first."""
    clean = (host_or_ip or "").strip()
    if not clean:
        return None
    address = clean if _is_ip(clean) else await asyncio.to_thread(resolve_host, clean)
    if not address:
        return None
    found = await lookup(path, address)
    if found is None:
        return None
    return {"address": address, **found}


def _is_ip(value: str) -> bool:
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return False
    return True
