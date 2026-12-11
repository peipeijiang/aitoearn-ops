"""Country lookup and the country it puts on a workspace card."""
from __future__ import annotations

from pathlib import Path

from dataclasses import replace

import pytest

from app import cloudspace_api, geoip
from app.config import settings
from app.cloud_network import network_summary


@pytest.fixture()
def geo_db(tmp_path: Path) -> Path:
    path = tmp_path / "geo.sqlite"
    geoip.init_geo_schema(path)
    return path


def test_lookup_fetches_once_then_reads_the_cache(geo_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []

    def fake_fetch(address: str):
        calls.append(address)
        return {"ip": address, "country_code": "SG", "country": "Singapore", "city": "Singapore"}

    monkeypatch.setattr(geoip, "_fetch", fake_fetch)
    first = geoip._lookup_blocking(geo_db, "23.177.152.31")
    second = geoip._lookup_blocking(geo_db, "23.177.152.31")
    assert first["country_code"] == "SG"
    assert second["country_code"] == "SG"
    assert calls == ["23.177.152.31"]


def test_private_address_is_never_sent_out(geo_db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(geoip, "_fetch", lambda address: pytest.fail("looked up a private address"))
    assert geoip._lookup_blocking(geo_db, "172.18.0.10") is None


def test_pinned_egress_summary_does_not_infer_a_relay(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("app.cloud_network.settings", replace(settings, proxy_config_dir=tmp_path))
    summary = network_summary(
        {"type": "pinned", "relay": {"name": "SG-Resi-1"}, "server": "http://aitoearn-auth-proxy:7901"},
        egress={"ip": "61.13.170.93"},
    )
    assert summary["exit_label"] == "出口配置未知"
    assert summary["measured_egress"]["ip"] == "61.13.170.93"
    assert summary["relay"] == "中转配置未知"
    assert "relay_host" not in summary


def test_card_gets_exit_and_relay_country(monkeypatch: pytest.MonkeyPatch) -> None:
    spaces = [{
        "id": "ws_1",
        "network": {"exit_kind": "pinned", "exit_label": "SG-Resi-1", "exit": "61.13.170.93",
                    "relay_mode": "pinned", "relay": "SG-Resi-1", "relay_host": "relay.example"},
    }]

    async def fake_locate(root, host):
        return {"address": "142.4.214.7", "country_code": "SG", "country": "Singapore"} \
            if host == "relay.example" else {"address": host, "country_code": "SG", "country": "Singapore"}

    monkeypatch.setattr(geoip, "locate", fake_locate)
    import asyncio

    asyncio.run(cloudspace_api._attach_countries(spaces))
    network = spaces[0]["network"]
    assert network["exit_country"] == "SG"
    assert network["relay_ip"] == "142.4.214.7"
    assert network["relay_country"] == "SG"
