"""One account, one exit. These tests pin the wiring that makes that true."""
from __future__ import annotations

import asyncio
import random

import pytest

from app.egress import EgressIdentity
from app.warming import WarmingPlan
from app.warming_env import (
    build_environment,
    effective_plan,
    observed_mismatch,
    resolve_proxy,
)
from app.warming_scheduler import run_once
from app.warming_store import (
    create_account,
    create_run,
    get_account,
    init_warming_schema,
    list_accounts,
)


def run(coro):
    return asyncio.run(coro)


def _account(tmp_path, *, proxy=None):
    init_warming_schema(tmp_path / "ops.db")
    create_account(
        tmp_path / "ops.db",
        handle="@maker_demo",
        platform="tiktok",
        credential_ref="vault/tiktok/maker",
        proxy=proxy,
    )
    return list_accounts(tmp_path / "ops.db")[0]


class FakeSurface:
    def __init__(self, **kwargs):
        self.kwargs = kwargs

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        return False


def test_proxy_normalizes_and_rejects_garbage(tmp_path):
    account = _account(
        tmp_path,
        proxy={"server": "203.0.113.9:8080:u1:p1"},
    )
    assert resolve_proxy(account) == {
        "server": "http://203.0.113.9:8080",
        "username": "u1",
        "password": "p1",
    }
    with pytest.raises(ValueError):
        resolve_proxy({"proxy": {"server": "ftp://1.2.3.4:21"}})


def test_build_environment_adopts_exit_identity(tmp_path):
    account = _account(tmp_path, proxy={"server": "socks5://127.0.0.1:1080"})
    seen: list[dict] = []

    async def fake_detect(proxy, **_kwargs):
        seen.append(dict(proxy))
        return EgressIdentity("DE", "Europe/Berlin", "de-DE", "198.51.100.7", "test")

    env = run(
        build_environment(
            store_path=tmp_path / "ops.db",
            account=account,
            chromium_version="140.0.0.0",
            detect=fake_detect,
        )
    )

    assert seen and seen[0]["server"] == "socks5://127.0.0.1:1080"
    assert env.effective_timezone == "Europe/Berlin"
    assert env.profile.locale == "de-DE"
    assert env.profile.timezone_id == "Europe/Berlin"
    assert env.mismatch and "America/Mexico_City" in env.mismatch

    stored = get_account(tmp_path / "ops.db", account["id"])
    assert stored["egress"]["country_code"] == "DE"
    # The schedule now follows the exit, not the operator's guess.
    assert effective_plan(stored).timezone == "Europe/Berlin"
    assert observed_mismatch(stored) is not None


def test_no_proxy_means_no_probe_and_plan_timezone_kept(tmp_path):
    account = _account(tmp_path)

    async def exploding_detect(*_args, **_kwargs):
        raise AssertionError("must not probe without a proxy")

    env = run(
        build_environment(
            store_path=tmp_path / "ops.db",
            account=account,
            chromium_version="140.0.0.0",
            environ={"TZ": "Asia/Shanghai", "LANG": "zh_CN.UTF-8"},
            detect=exploding_detect,
        )
    )
    assert env.proxy is None and env.egress is None and env.mismatch is None
    assert env.effective_timezone == WarmingPlan(account_id="x").timezone


def test_failed_probe_does_not_block_the_session(tmp_path):
    account = _account(tmp_path, proxy={"server": "http://127.0.0.1:9"})

    async def down(*_args, **_kwargs):
        raise TimeoutError("no answer")

    env = run(
        build_environment(
            store_path=tmp_path / "ops.db",
            account=account,
            chromium_version="140.0.0.0",
            detect=down,
        )
    )
    assert env.egress is None
    assert env.profile.timezone_id == WarmingPlan(account_id="x").timezone


def test_run_once_hands_the_proxy_to_the_browser(tmp_path):
    account = _account(tmp_path, proxy={"server": "127.0.0.1:8080:u:p"})
    captured: dict = {}

    class Recorder(FakeSurface):
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            captured.update(kwargs)

    async def no_probe(proxy, **_kwargs):
        return EgressIdentity("US", "America/New_York", "en-US", "203.0.113.5", "test")

    row = create_run(tmp_path / "ops.db", account_id=account["id"], trigger="manual")
    result = run(
        run_once(
            db_path=tmp_path / "ops.db",
            data_dir=tmp_path / "data",
            run_id=row["id"],
            account=get_account(tmp_path / "ops.db", account["id"]),
            rng=random.Random(4),
            headless=True,
            chromium_version="140.0.0.0",
            surface_factory=Recorder,
            detect=no_probe,
        )
    )
    assert captured["proxy"] == {
        "server": "http://127.0.0.1:8080",
        "username": "u",
        "password": "p",
    }
    assert captured["context_options"]["locale"] == "en-US"
    assert result is not None
