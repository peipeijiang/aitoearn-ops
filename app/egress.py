"""Infer the proxy exit identity so the browser matches its network location.

TikTok (and most risk engines) compare the browser's timezone/locale with the
exit IP's country.  A US proxy paired with ``Asia/Shanghai`` or ``en-US`` on a
Japanese exit is a stronger signal than a missing plugin.  The proxy can come
from the unified setting, an imported sheet row, or a manually entered task
proxy; all three end up as the same dict, so detection lives here.

Detection is best-effort: any failure returns ``None`` and the caller keeps the
configured/default profile.  Credentials are never logged.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Mapping
from urllib.parse import quote, urlsplit

import httpx

logger = logging.getLogger(__name__)

_DETECT_TIMEOUT = 6.0
_SUCCESS_TTL = 600.0
_FAILURE_TTL = 60.0
_USER_AGENT = (
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 '
    '(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36'
)

# Country -> the locale a normal desktop in that country is most likely to use.
_COUNTRY_LOCALES: dict[str, str] = {
    'US': 'en-US', 'CA': 'en-CA', 'GB': 'en-GB', 'AU': 'en-AU', 'NZ': 'en-NZ',
    'IE': 'en-IE', 'SG': 'en-SG', 'PH': 'en-PH', 'IN': 'en-IN', 'ZA': 'en-ZA',
    'NG': 'en-NG', 'KE': 'en-KE', 'HK': 'zh-HK', 'TW': 'zh-TW', 'CN': 'zh-CN',
    'MO': 'zh-MO', 'JP': 'ja-JP', 'KR': 'ko-KR', 'DE': 'de-DE', 'AT': 'de-AT',
    'CH': 'de-CH', 'FR': 'fr-FR', 'BE': 'fr-BE', 'NL': 'nl-NL', 'ES': 'es-ES',
    'MX': 'es-MX', 'AR': 'es-AR', 'CL': 'es-CL', 'CO': 'es-CO', 'PE': 'es-PE',
    'BR': 'pt-BR', 'PT': 'pt-PT', 'IT': 'it-IT', 'RU': 'ru-RU', 'UA': 'uk-UA',
    'PL': 'pl-PL', 'TR': 'tr-TR', 'SA': 'ar-SA', 'AE': 'ar-AE', 'EG': 'ar-EG',
    'IL': 'he-IL', 'TH': 'th-TH', 'VN': 'vi-VN', 'ID': 'id-ID', 'MY': 'ms-MY',
    'SE': 'sv-SE', 'NO': 'nb-NO', 'DK': 'da-DK', 'FI': 'fi-FI', 'CZ': 'cs-CZ',
    'RO': 'ro-RO', 'GR': 'el-GR', 'HU': 'hu-HU', 'BG': 'bg-BG', 'HR': 'hr-HR',
    'SK': 'sk-SK', 'SI': 'sl-SI', 'LT': 'lt-LT', 'LV': 'lv-LV', 'EE': 'et-EE',
    'PK': 'en-PK', 'BD': 'bn-BD', 'LK': 'en-LK', 'KH': 'km-KH', 'MM': 'my-MM',
}

# Fallback when the provider reports a country but no usable timezone.
_COUNTRY_TIMEZONES: dict[str, str] = {
    'US': 'America/New_York', 'CA': 'America/Toronto', 'GB': 'Europe/London',
    'AU': 'Australia/Sydney', 'NZ': 'Pacific/Auckland', 'IE': 'Europe/Dublin',
    'SG': 'Asia/Singapore', 'PH': 'Asia/Manila', 'IN': 'Asia/Kolkata',
    'ZA': 'Africa/Johannesburg', 'NG': 'Africa/Lagos', 'KE': 'Africa/Nairobi',
    'HK': 'Asia/Hong_Kong', 'TW': 'Asia/Taipei', 'CN': 'Asia/Shanghai',
    'MO': 'Asia/Macau', 'JP': 'Asia/Tokyo', 'KR': 'Asia/Seoul',
    'DE': 'Europe/Berlin', 'AT': 'Europe/Vienna', 'CH': 'Europe/Zurich',
    'FR': 'Europe/Paris', 'BE': 'Europe/Brussels', 'NL': 'Europe/Amsterdam',
    'ES': 'Europe/Madrid', 'MX': 'America/Mexico_City', 'AR': 'America/Argentina/Buenos_Aires',
    'CL': 'America/Santiago', 'CO': 'America/Bogota', 'PE': 'America/Lima',
    'BR': 'America/Sao_Paulo', 'PT': 'Europe/Lisbon', 'IT': 'Europe/Rome',
    'RU': 'Europe/Moscow', 'UA': 'Europe/Kyiv', 'PL': 'Europe/Warsaw',
    'TR': 'Europe/Istanbul', 'SA': 'Asia/Riyadh', 'AE': 'Asia/Dubai',
    'EG': 'Africa/Cairo', 'IL': 'Asia/Jerusalem', 'TH': 'Asia/Bangkok',
    'VN': 'Asia/Ho_Chi_Minh', 'ID': 'Asia/Jakarta', 'MY': 'Asia/Kuala_Lumpur',
    'SE': 'Europe/Stockholm', 'NO': 'Europe/Oslo', 'DK': 'Europe/Copenhagen',
    'FI': 'Europe/Helsinki', 'CZ': 'Europe/Prague', 'RO': 'Europe/Bucharest',
    'GR': 'Europe/Athens', 'HU': 'Europe/Budapest', 'BG': 'Europe/Sofia',
    'HR': 'Europe/Zagreb', 'SK': 'Europe/Bratislava', 'SI': 'Europe/Ljubljana',
    'LT': 'Europe/Vilnius', 'LV': 'Europe/Riga', 'EE': 'Europe/Tallinn',
    'PK': 'Asia/Karachi', 'BD': 'Asia/Dhaka', 'LK': 'Asia/Colombo',
    'KH': 'Asia/Phnom_Penh', 'MM': 'Asia/Yangon',
}

_TZ_RE = re.compile(r'^[A-Za-z][A-Za-z0-9_+-]*(?:/[A-Za-z0-9_+-]+){1,2}$')
_CACHE: dict[str, tuple[float, 'EgressIdentity | None']] = {}


@dataclass(frozen=True)
class EgressIdentity:
    country_code: str
    timezone_id: str
    locale: str
    ip: str = ''
    source: str = ''


def infer_locale(country_code: str) -> str:
    return _COUNTRY_LOCALES.get((country_code or '').upper(), 'en-US')


def infer_timezone(country_code: str, reported: str = '') -> str:
    candidate = (reported or '').strip()
    if candidate and _TZ_RE.match(candidate):
        return candidate
    return _COUNTRY_TIMEZONES.get((country_code or '').upper(), 'America/Los_Angeles')


def proxy_url(proxy: Mapping[str, str] | None) -> str | None:
    """Build a credential-bearing URL for httpx without exposing it in logs."""
    if not proxy:
        return None
    server = str(proxy.get('server') or '').strip()
    scheme = str(proxy.get('scheme') or '').strip().lower()
    host = str(proxy.get('host') or '').strip()
    port = str(proxy.get('port') or '').strip()
    if (not host or not port) and server:
        parsed = urlsplit(server if '://' in server else 'http://' + server)
        scheme = scheme or parsed.scheme.lower()
        host = host or (parsed.hostname or '')
        port = port or (str(parsed.port) if parsed.port else '')
        if not proxy.get('username') and parsed.username:
            proxy = {**proxy, 'username': parsed.username, 'password': parsed.password or ''}
    if not host or not port:
        return None
    scheme = scheme or 'http'
    if scheme == 'socks5h':
        scheme = 'socks5'
    user = str(proxy.get('username') or '')
    password = str(proxy.get('password') or '')
    auth = ''
    if user or password:
        auth = f'{quote(user, safe="")}:{quote(password, safe="")}@'
    host_fmt = f'[{host}]' if ':' in host else host
    return f'{scheme}://{auth}{host_fmt}:{port}'


def _cache_key(proxy: Mapping[str, str] | None) -> str:
    if not proxy:
        return 'direct'
    host = str(proxy.get('host') or '')
    port = str(proxy.get('port') or '')
    user = str(proxy.get('username') or '')
    return f'{proxy.get("scheme", "http")}://{user}@{host}:{port}'


def _valid_country(value: Any) -> str:
    text = str(value or '').strip().upper()
    return text if len(text) == 2 and text.isalpha() else ''


def _identity(country: Any, timezone_id: Any, ip: Any, source: str) -> EgressIdentity | None:
    code = _valid_country(country)
    tz = str(timezone_id or '').strip()
    if not code and not tz:
        return None
    return EgressIdentity(
        country_code=code,
        timezone_id=infer_timezone(code, tz),
        locale=infer_locale(code),
        ip=str(ip or '').strip(),
        source=source,
    )


def _parse_ipinfo(data: Any) -> EgressIdentity | None:
    if not isinstance(data, dict):
        return None
    return _identity(data.get('country'), data.get('timezone'), data.get('ip'), 'ipinfo')


def _parse_ipapi(data: Any) -> EgressIdentity | None:
    if not isinstance(data, dict) or data.get('error'):
        return None
    return _identity(
        data.get('country_code') or data.get('country'),
        data.get('timezone'),
        data.get('ip'),
        'ipapi',
    )


def _parse_ipwho(data: Any) -> EgressIdentity | None:
    if not isinstance(data, dict) or data.get('success') is False:
        return None
    tz = data.get('timezone')
    if isinstance(tz, dict):
        tz = tz.get('id')
    return _identity(data.get('country_code'), tz, data.get('ip'), 'ipwho')


def _parse_ip_api_com(data: Any) -> EgressIdentity | None:
    if not isinstance(data, dict) or data.get('status') != 'success':
        return None
    return _identity(
        data.get('countryCode'), data.get('timezone'), data.get('query'), 'ip-api'
    )


def _parse_trace(text: str) -> EgressIdentity | None:
    fields: dict[str, str] = {}
    for line in (text or '').splitlines():
        key, sep, value = line.partition('=')
        if sep:
            fields[key.strip()] = value.strip()
    return _identity(fields.get('loc'), '', fields.get('ip'), 'cloudflare')


_ENDPOINTS: tuple[tuple[str, Callable[[Any], EgressIdentity | None]], ...] = (
    ('https://ipinfo.io/json', _parse_ipinfo),
    ('https://ipapi.co/json/', _parse_ipapi),
    ('https://ipwho.is/', _parse_ipwho),
    # Plain HTTP on purpose: the HTTPS endpoint needs a paid key, and IP
    # geolocation carries no credentials.  This provider is the one that
    # survives a TLS-intercepting tunnel most reliably.
    ('http://ip-api.com/json/?fields=status,country,countryCode,timezone,query', _parse_ip_api_com),
    ('https://www.cloudflare.com/cdn-cgi/trace', _parse_trace),
)


async def _default_fetch(url: str, proxy: str | None, timeout: float) -> str:
    kwargs: dict[str, Any] = {
        'timeout': timeout,
        'follow_redirects': True,
        'headers': {'User-Agent': _USER_AGENT, 'Accept': 'application/json,text/plain,*/*'},
    }
    if proxy:
        kwargs['proxy'] = proxy
    async with httpx.AsyncClient(**kwargs) as client:
        response = await client.get(url)
        response.raise_for_status()
        return response.text


async def detect_egress(
    proxy: Mapping[str, str] | None,
    *,
    fetch: Callable[[str], Awaitable[str]] | None = None,
    timeout: float = _DETECT_TIMEOUT,
) -> EgressIdentity | None:
    """Return the exit country/timezone, or ``None`` when it cannot be read.

    Results are cached per proxy endpoint.  A failed lookup is cached briefly
    so a flapping proxy does not add several seconds to every authorization.
    """
    key = _cache_key(proxy)
    now = time.monotonic()
    cached = _CACHE.get(key)
    if cached and cached[0] > now:
        return cached[1]

    upstream = proxy_url(proxy)
    deadline = now + max(1.0, timeout)
    identity: EgressIdentity | None = None
    own_client = fetch is None

    async def call(url: str) -> str:
        remaining = max(1.0, deadline - time.monotonic())
        if own_client:
            return await _default_fetch(url, upstream, min(4.0, remaining))
        return await fetch(url)  # type: ignore[misc]

    for url, parser in _ENDPOINTS:
        if time.monotonic() >= deadline:
            break
        try:
            raw = await asyncio.wait_for(call(url), timeout=max(1.0, deadline - time.monotonic()))
        except Exception as exc:  # noqa: BLE001 - detection must never block login
            logger.debug('egress lookup failed via %s: %s', url.split('/')[2], exc.__class__.__name__)
            continue
        try:
            data = json.loads(raw) if isinstance(raw, str) and raw.lstrip().startswith(('{', '[')) else raw
        except (TypeError, ValueError):
            data = raw
        try:
            identity = parser(data)
        except Exception:  # noqa: BLE001
            identity = None
        if identity is not None:
            break

    if identity is not None:
        logger.info(
            'authorization browser egress: country=%s timezone=%s source=%s',
            identity.country_code or '?', identity.timezone_id, identity.source,
        )
    else:
        logger.info('authorization browser egress unknown; keeping configured profile')
    _CACHE[key] = (time.monotonic() + (_SUCCESS_TTL if identity else _FAILURE_TTL), identity)
    return identity


def clear_cache() -> None:
    _CACHE.clear()
