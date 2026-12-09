"""Tests for the ops-side container client.

There is no docker daemon on a developer machine, so every command goes through
a fake runner that records the argv and environment, and health answers through
a fake HTTP getter.  What is asserted is the contract the real invocation must
keep: CDP published to loopback only, inputs validated before they reach
compose, no build, and no volume removal on the way down.
"""
from __future__ import annotations

import json
import socket

import pytest
import yaml

from app import cloud_container as cc

SPACE = "ws_0123456789abcdef"
PROXY = "socks5://user:pass@203.0.113.7:1080"
ROOT = cc.Path(__file__).resolve().parents[1]


class Result:
    def __init__(self, returncode: int = 0, stderr: str = "") -> None:
        self.returncode = returncode
        self.stderr = stderr
        self.stdout = ""


class FakeRunner:
    """Stands in for ``subprocess.run``: records, never executes."""

    def __init__(self, returncode: int = 0, stderr: str = "", error: Exception | None = None) -> None:
        self.calls: list[dict] = []
        self.result = Result(returncode, stderr)
        self.error = error

    def __call__(self, argv, *, env, timeout):
        self.calls.append({"argv": list(argv), "env": dict(env), "timeout": timeout})
        if self.error is not None:
            raise self.error
        return self.result


@pytest.fixture
def docker(monkeypatch):
    monkeypatch.setattr(
        cc.shutil, "which", lambda name: "/usr/bin/docker" if name == "docker" else None
    )
    return "/usr/bin/docker"


def make_spec(**over):
    fields = {"space_id": SPACE, "account": "acct-01", "proxy_url": PROXY}
    fields.update(over)
    return cc.Spec(**fields)


# -- up --------------------------------------------------------------------


def test_up_runs_no_build_with_loopback_cdp(docker, tmp_path):
    runner = FakeRunner()
    out = cc.up(make_spec(expected_ip="203.0.113.7"), runner=runner, state=tmp_path)

    assert len(runner.calls) == 1
    call = runner.calls[0]
    assert call["argv"][:6] == [
        "/usr/bin/docker", "compose", "-p", f"ops-ws-{SPACE}",
        "-f", str(ROOT / "docker-compose.warming.yml"),
    ]
    assert call["argv"][6:] == ["up", "-d", "--no-build"]
    assert "--build" not in call["argv"]

    env = call["env"]
    assert env["WARMING_ACCOUNT"] == "acct-01"
    assert env["WARMING_PROXY"] == PROXY
    assert env["WARMING_EXPECTED_IP"] == "203.0.113.7"
    assert env["WARMING_IMAGE"] == cc.DEFAULT_IMAGE
    port = int(env["WARMING_CDP_PORT"])
    assert cc.PORT_LOW <= port <= cc.PORT_HIGH

    assert out == {
        "project": f"ops-ws-{SPACE}",
        "container": "warming-acct-01",
        "cdp": f"http://127.0.0.1:{port}",
    }


def test_up_never_persists_proxy_credentials(docker, tmp_path):
    cc.up(make_spec(), runner=FakeRunner(), state=tmp_path)
    record = json.loads((tmp_path / f"{SPACE}.json").read_text())
    assert record["port"] >= cc.PORT_LOW
    assert record["account"] == "acct-01"
    assert "user:pass" not in json.dumps(record)
    assert "203.0.113.7" not in json.dumps(record)


def test_up_reports_compose_failure(docker, tmp_path):
    runner = FakeRunner(returncode=1, stderr="no such image aitoearn-warming:p0")
    with pytest.raises(cc.ContainerError) as caught:
        cc.up(make_spec(), runner=runner, state=tmp_path)
    assert caught.value.reason == "compose_failed"
    assert "no such image" in caught.value.detail
    assert not (tmp_path / f"{SPACE}.json").exists()


def test_up_reports_missing_docker(monkeypatch, tmp_path):
    monkeypatch.setattr(cc.shutil, "which", lambda name: None)
    runner = FakeRunner()
    with pytest.raises(cc.ContainerError) as caught:
        cc.up(make_spec(), runner=runner, state=tmp_path)
    assert caught.value.reason == "docker_missing"
    assert runner.calls == []


def test_up_reports_docker_missing_when_exec_fails(docker, tmp_path):
    runner = FakeRunner(error=FileNotFoundError("docker: not found"))
    with pytest.raises(cc.ContainerError) as caught:
        cc.up(make_spec(), runner=runner, state=tmp_path)
    assert caught.value.reason == "docker_missing"


def test_up_reports_port_exhausted(docker, tmp_path, monkeypatch):
    monkeypatch.setattr(cc, "_port_free", lambda port: False)
    with pytest.raises(cc.ContainerError) as caught:
        cc.up(make_spec(), runner=FakeRunner(), state=tmp_path)
    assert caught.value.reason == "port_exhausted"


# -- validation ------------------------------------------------------------


@pytest.mark.parametrize("space_id", ["ws_0123", "ws_0123456789ABCDEF", "../../etc", "ops-ws-x"])
def test_bad_space_id(space_id):
    with pytest.raises(cc.ContainerError) as caught:
        cc.Spec(space_id=space_id, account="acct-01", proxy_url=PROXY)
    assert caught.value.reason == "bad_space_id"


@pytest.mark.parametrize(
    "proxy_url",
    [
        "socks4://203.0.113.7:1080",
        "socks5://203.0.113.7",          # no port
        "socks5://user:pass@:1080",      # no host
        "http://203.0.113.7:99999",      # port out of range
        "203.0.113.7:1080",              # no scheme
        "socks5://host:1080 --proxy",    # shell-looking tail
    ],
)
def test_bad_proxy(proxy_url):
    with pytest.raises(cc.ContainerError) as caught:
        cc.Spec(space_id=SPACE, account="acct-01", proxy_url=proxy_url)
    assert caught.value.reason == "bad_proxy"


@pytest.mark.parametrize("account", ["Acct-01", "a" * 41, "acct/01", ""])
def test_bad_account(account):
    with pytest.raises(cc.ContainerError) as caught:
        cc.Spec(space_id=SPACE, account=account, proxy_url=PROXY)
    assert caught.value.reason == "bad_account"


@pytest.mark.parametrize("image", ["Aitoearn-warming:p0", "aitoearn warming", ""])
def test_bad_image(image):
    with pytest.raises(cc.ContainerError) as caught:
        cc.Spec(space_id=SPACE, account="acct-01", proxy_url=PROXY, image=image)
    assert caught.value.reason == "bad_image"


def test_bad_expected_ip():
    with pytest.raises(cc.ContainerError) as caught:
        cc.Spec(space_id=SPACE, account="acct-01", proxy_url=PROXY, expected_ip="not-an-ip")
    assert caught.value.reason == "bad_expected_ip"


# -- down ------------------------------------------------------------------


def test_down_never_removes_volumes(docker, tmp_path):
    up_runner = FakeRunner()
    cc.up(make_spec(), runner=up_runner, state=tmp_path)
    port = up_runner.calls[0]["env"]["WARMING_CDP_PORT"]

    down_runner = FakeRunner()
    assert cc.down(SPACE, runner=down_runner, state=tmp_path) is None

    argv = down_runner.calls[0]["argv"]
    assert argv[:6] == [
        "/usr/bin/docker", "compose", "-p", f"ops-ws-{SPACE}",
        "-f", str(ROOT / "docker-compose.warming.yml"),
    ]
    assert argv[6:] == ["down", "--remove-orphans"]
    assert "-v" not in argv and "--volumes" not in argv
    # compose interpolates the required variables before it removes anything.
    env = down_runner.calls[0]["env"]
    assert env["WARMING_CDP_PORT"] == port
    assert env["WARMING_ACCOUNT"] == "acct-01"
    assert not (tmp_path / f"{SPACE}.json").exists()


def test_down_rejects_bad_space_id_before_running_anything(docker):
    runner = FakeRunner()
    with pytest.raises(cc.ContainerError) as caught:
        cc.down("../../etc", runner=runner)
    assert caught.value.reason == "bad_space_id"
    assert runner.calls == []


# -- health ----------------------------------------------------------------


def test_health_parses_a_good_body(docker, tmp_path, monkeypatch):
    runner = FakeRunner()
    cc.up(make_spec(), runner=runner, state=tmp_path)
    port = runner.calls[0]["env"]["WARMING_CDP_PORT"]
    probed: list[tuple[str, float]] = []

    def fake_get(url, timeout):
        probed.append((url, timeout))
        return json.dumps({
            "Browser": "Chromium/140.0.7339.80",
            "webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/browser/abc",
        }).encode()

    monkeypatch.setattr(cc, "_http_get", fake_get)
    result = cc.health(SPACE, timeout=1.5, state=tmp_path)

    assert result["ok"] is True
    assert result["cdp"] == f"http://127.0.0.1:{port}"
    assert "Chromium/140" in result["detail"]
    assert probed == [(f"http://127.0.0.1:{port}/json/version", 1.5)]


def test_health_reports_timeout(docker, tmp_path, monkeypatch):
    runner = FakeRunner()
    cc.up(make_spec(), runner=runner, state=tmp_path)

    def fake_get(url, timeout):
        raise socket.timeout("timed out")

    monkeypatch.setattr(cc, "_http_get", fake_get)
    result = cc.health(SPACE, state=tmp_path)
    assert result["ok"] is False
    assert result["detail"] == "timeout"


def test_health_reports_garbage(docker, tmp_path, monkeypatch):
    runner = FakeRunner()
    cc.up(make_spec(), runner=runner, state=tmp_path)
    monkeypatch.setattr(cc, "_http_get", lambda url, timeout: b"<html>not json</html>")
    result = cc.health(SPACE, state=tmp_path)
    assert result["ok"] is False
    assert result["detail"] == "bad_body"


def test_health_without_a_record(tmp_path):
    assert cc.health(SPACE, state=tmp_path) == {"ok": False, "cdp": "", "detail": "no_record"}


def test_health_with_a_bad_space_id(tmp_path):
    assert cc.health("../etc", state=tmp_path)["detail"] == "bad_space_id"


# -- flag and compose wiring ----------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [("1", True), ("true", True), ("on", True), ("0", False), ("", False), ("off", False)],
)
def test_enabled_reads_the_flag(value, expected):
    assert cc.enabled({"OPS_CLOUD_CONTAINERS": value}) is expected


def test_enabled_defaults_to_off():
    assert cc.enabled({}) is False


def test_compose_publishes_cdp_to_loopback_only():
    compose = yaml.safe_load((ROOT / "docker-compose.warming.yml").read_text())
    service = compose["services"]["warming"]

    assert service["ports"] == ["127.0.0.1:${WARMING_CDP_PORT:?set WARMING_CDP_PORT}:9222"]
    assert service["command"] == ["python", "-m", "app.warming_worker"]
    assert service["image"] == "${WARMING_IMAGE:-aitoearn-warming:p0}"
    assert "8099/health" in " ".join(service["healthcheck"]["test"])
    assert service["read_only"] is True
    assert service["mem_limit"] == "2g"
