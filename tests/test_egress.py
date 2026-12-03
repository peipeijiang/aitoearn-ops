"""The browser identity must follow the proxy exit, whatever its source."""
import asyncio

from app.browser_profile import build_profile
from app.egress import (
    EgressIdentity,
    clear_cache,
    detect_egress,
    infer_locale,
    infer_timezone,
    proxy_url,
)


def _proxy(**overrides):
    value = {
        'scheme': 'http',
        'host': '127.0.0.1',
        'port': '9',
        'server': 'http://127.0.0.1:9',
        'username': '',
        'password': '',
        'domain_pattern': '',
    }
    value.update(overrides)
    return value


def test_country_locale_and_timezone_mapping():
    assert infer_locale('JP') == 'ja-JP'
    assert infer_locale('hk') == 'zh-HK'
    assert infer_locale('ZZ') == 'en-US'
    assert infer_timezone('JP') == 'Asia/Tokyo'
    assert infer_timezone('US', 'America/Chicago') == 'America/Chicago'
    assert infer_timezone('US', 'not-a-zone') == 'America/New_York'
    assert infer_timezone('ZZ') == 'America/Los_Angeles'


def test_egress_drives_locale_timezone_and_headers():
    egress = EgressIdentity('JP', 'Asia/Tokyo', 'ja-JP', '203.0.113.9', 'test')
    profile = build_profile('140.0.7339.16', {}, egress)
    assert profile.locale == 'ja-JP'
    assert profile.languages == ('ja-JP', 'ja', 'en')
    assert profile.timezone_id == 'Asia/Tokyo'
    assert '--lang=ja-JP' in profile.launch_args()
    headers = profile.context_options()['extra_http_headers']
    assert headers['Accept-Language'] == 'ja-JP,ja;q=0.9'
    assert headers['sec-ch-ua-platform'] == '"macOS"'


def test_explicit_environment_still_wins_over_detection():
    egress = EgressIdentity('JP', 'Asia/Tokyo', 'ja-JP')
    profile = build_profile('140.0.7339.16', {
        'OPS_BROWSER_LOCALE': 'en-GB',
        'OPS_BROWSER_TIMEZONE': 'Europe/London',
    }, egress)
    assert profile.locale == 'en-GB'
    assert profile.languages[:2] == ('en-GB', 'en')
    assert profile.timezone_id == 'Europe/London'


def test_detection_uses_the_first_provider_and_caches_it(monkeypatch):
    clear_cache()
    calls: list[str] = []

    async def fake_fetch(url: str) -> str:
        calls.append(url)
        return '{"country":"JP","timezone":"Asia/Tokyo","ip":"203.0.113.9"}'

    first = asyncio.run(detect_egress(_proxy(), fetch=fake_fetch))
    assert first is not None
    assert (first.country_code, first.timezone_id, first.locale) == ('JP', 'Asia/Tokyo', 'ja-JP')
    assert first.source == 'ipinfo'
    assert calls == ['https://ipinfo.io/json']

    second = asyncio.run(detect_egress(_proxy(), fetch=fake_fetch))
    assert second == first
    assert calls == ['https://ipinfo.io/json']
    clear_cache()


def test_detection_falls_through_to_the_next_provider(monkeypatch):
    clear_cache()

    async def fake_fetch(url: str) -> str:
        if 'ipinfo' in url:
            raise OSError('blocked')
        if 'ipapi' in url:
            return '{"country_code":"GB","timezone":"Europe/London","ip":"198.51.100.7"}'
        raise AssertionError('should not reach the last provider')

    identity = asyncio.run(detect_egress(_proxy(), fetch=fake_fetch))
    assert identity is not None
    assert identity.source == 'ipapi'
    assert identity.locale == 'en-GB'
    assert identity.timezone_id == 'Europe/London'
    clear_cache()


def test_detection_failure_is_cached_briefly():
    clear_cache()
    calls = []

    async def fake_fetch(url: str) -> str:
        calls.append(url)
        raise OSError('offline')

    assert asyncio.run(detect_egress(_proxy(), fetch=fake_fetch)) is None
    assert asyncio.run(detect_egress(_proxy(), fetch=fake_fetch)) is None
    assert len(calls) > 0
    clear_cache()


def test_proxy_url_encodes_credentials_and_keeps_ipv6_intact():
    url = proxy_url(_proxy(username='u@x', password='p:a#!'))
    assert url is not None
    assert url.startswith('http://u%40x:p%3Aa%23%21@127.0.0.1:9')
    assert proxy_url(_proxy(host='2001:db8::1')) == 'http://[2001:db8::1]:9'
    assert proxy_url(None) is None
