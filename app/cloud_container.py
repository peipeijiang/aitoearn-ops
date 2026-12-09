"""One cloud workspace = one container, started from the ops process.

The container is the fail-closed warming image: :file:`docker/entrypoint.sh`
refuses to start without ``WARMING_PROXY``, drops every egress except the proxy
and probes the exit IP before it execs the worker.  This module only
orchestrates that image from the outside.  It never widens the policy and never
runs without the flag:

* :func:`enabled` is the whole switch (``OPS_CLOUD_CONTAINERS=1``); the default
  in-process browser path is untouched while it is off;
* :func:`up` starts one compose project per workspace and returns the loopback
  CDP address the ops process drives with Playwright;
* :func:`health` asks the browser itself, over the only published port;
* :func:`down` removes the container and keeps the profile directory, which is
  a bind mount — there is no volume to preserve.

Every command is an argv list run without a shell.  Anything that reaches the
argv or the compose environment (space id, account, proxy, image) is validated
against a strict pattern first, because compose interpolates its environment
into the container definition.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import shutil
import socket
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

#: Loopback-only CDP ports.  Compose publishes ``127.0.0.1:<port>:9222``; the
#: range is narrow on purpose so a firewall rule can name it and an operator
#: can eyeball a port and know what it belongs to.
PORT_LOW = 39200
PORT_HIGH = 39999

DEFAULT_IMAGE = "aitoearn-warming:p0"
COMPOSE_FILE = "docker-compose.warming.yml"

SPACE_ID_RE = re.compile(r"^ws_[0-9a-f]{16}$")
ACCOUNT_RE = re.compile(r"^[a-z0-9._-]{1,40}$")
IMAGE_RE = re.compile(r"^[a-z0-9][a-z0-9._/-]{0,120}(?::[A-Za-z0-9._-]{1,64})?$")
# socks5://user:pass@host:port, http://host:port, https://user:pass@host:port.
# Bracketed IPv6 literals are deliberately not accepted: residential exits are
# hostnames or IPv4, and a wrong parse here would end up inside iptables.
PROXY_RE = re.compile(
    r"^(?P<scheme>socks5|http|https)://"
    r"(?:(?P<user>[^\s@/:]+)(?::(?P<password>[^\s@/]*))?@)?"
    r"(?P<host>[A-Za-z0-9](?:[A-Za-z0-9._-]{0,251}[A-Za-z0-9])?)"
    r":(?P<port>\d{1,5})$"
)

COMPOSE_TIMEOUT_SECONDS = 180.0
HEALTH_TIMEOUT_SECONDS = 2.0


class ContainerError(RuntimeError):
    """A start/stop that could not be honoured, with a machine-readable reason.

    Reasons: ``bad_space_id``, ``bad_account``, ``bad_proxy``, ``bad_image``,
    ``bad_expected_ip``, ``docker_missing``, ``compose_missing``,
    ``compose_failed``, ``port_exhausted``.
    """

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


@dataclass(frozen=True)
class Spec:
    """Everything one container needs; validated on construction."""

    space_id: str            # ws_ + 16 hex, validated
    account: str             # profile directory name, [a-z0-9._-]{1,40}
    proxy_url: str           # socks5://user:pass@host:port or http://...
    expected_ip: str = ""
    image: str = DEFAULT_IMAGE

    def __post_init__(self) -> None:
        check_space_id(self.space_id)
        if not ACCOUNT_RE.match(self.account):
            raise ContainerError("bad_account", f"{self.account!r} is not a profile name")
        check_proxy(self.proxy_url)
        check_image(self.image)
        if self.expected_ip:
            try:
                ipaddress.ip_address(self.expected_ip)
            except ValueError:
                raise ContainerError(
                    "bad_expected_ip", f"{self.expected_ip!r} is not an IP address"
                ) from None


def enabled(environ: Mapping[str, str] | None = None) -> bool:
    """True only when the operator opted into per-workspace containers."""
    value = (os.environ if environ is None else environ).get("OPS_CLOUD_CONTAINERS", "")
    return value.strip().lower() in {"1", "true", "yes", "on"}


def check_space_id(space_id: str) -> None:
    if not SPACE_ID_RE.match(space_id or ""):
        raise ContainerError("bad_space_id", f"{space_id!r} is not ws_ + 16 hex")


def check_proxy(proxy_url: str) -> None:
    match = PROXY_RE.match((proxy_url or "").strip())
    if match is None:
        raise ContainerError(
            "bad_proxy", "expected socks5://user:pass@host:port or http://host:port"
        )
    if not 1 <= int(match.group("port")) <= 65535:
        raise ContainerError("bad_proxy", f"port {match.group('port')} is out of range")


def check_image(image: str) -> None:
    if not IMAGE_RE.match(image or ""):
        raise ContainerError("bad_image", f"{image!r} is not a docker image reference")


def project_name(space_id: str) -> str:
    """Compose project for one workspace, e.g. ``ops-ws-ws_0123456789abcdef``.

    The id keeps its ``ws_`` prefix so the project name and the workspace id are
    the same string apart from the ``ops-`` marker — one less mapping to get
    wrong when an operator reads ``docker compose ls``.
    """
    check_space_id(space_id)
    return f"ops-ws-{space_id}"


def container_name(account: str) -> str:
    """Matches ``container_name: warming-${WARMING_ACCOUNT}`` in the compose file."""
    return f"warming-{account}"


def compose_path() -> Path:
    """The warming compose file, overridable for the ops container layout."""
    override = os.getenv("OPS_CLOUD_COMPOSE_FILE", "").strip()
    if override:
        return Path(override).expanduser()
    return Path(__file__).resolve().parents[1] / COMPOSE_FILE


def state_dir() -> Path:
    """Where ``up`` records the port and account that ``down`` and ``health`` use."""
    return Path(os.getenv("OPS_DATA_DIR", "/data")) / "cloud_containers"


# -- starting and stopping -------------------------------------------------


def up(
    spec: Spec,
    *,
    runner: Callable[..., Any] | None = None,
    state: Path | None = None,
) -> dict[str, str]:
    """Start (or converge) one workspace container and return its CDP address."""
    docker = _docker_bin()
    path = _compose_file()
    port = _pick_port()
    project = project_name(spec.space_id)
    env = _compose_env(spec, port)
    argv = [
        docker, "compose",
        "-p", project,
        "-f", str(path),
        "up", "-d", "--no-build",
    ]
    _run_compose(argv, env, runner)
    _write_state(spec, port, state)
    return {
        "project": project,
        "container": container_name(spec.account),
        "cdp": f"http://127.0.0.1:{port}",
    }


def down(
    space_id: str,
    *,
    runner: Callable[..., Any] | None = None,
    state: Path | None = None,
) -> None:
    """Remove the container, keep the profile directory, never remove volumes."""
    docker = _docker_bin()
    path = _compose_file()
    record = _read_state(space_id, state) or {}
    env = dict(os.environ)
    # compose interpolates every ``:?`` before it decides what to remove, so
    # ``down`` has to supply the same variables ``up`` did.  None of them is
    # used to reach the network: the proxy value only satisfies the required
    # variable, and the entrypoint never runs on a removal.
    env.update({
        "WARMING_ACCOUNT": str(record.get("account") or "unknown"),
        "WARMING_PROXY": str(record.get("proxy_placeholder") or "socks5://127.0.0.1:1"),
        "WARMING_EXPECTED_IP": "",
        "WARMING_CDP_PORT": str(record.get("port") or PORT_LOW),
        "WARMING_IMAGE": str(record.get("image") or DEFAULT_IMAGE),
    })
    argv = [
        docker, "compose",
        "-p", project_name(space_id),
        "-f", str(path),
        "down", "--remove-orphans",
    ]
    _run_compose(argv, env, runner)
    _clear_state(space_id, state)


def health(
    space_id: str,
    *,
    timeout: float = HEALTH_TIMEOUT_SECONDS,
    state: Path | None = None,
) -> dict[str, Any]:
    """Ask the container's browser whether the CDP endpoint still answers.

    Only 9222 is published (to loopback), so the probe goes to Chromium's own
    ``/json/version``: a JSON body there is exactly the precondition Playwright
    needs before ``connect_over_cdp``.  The worker's ``/health`` stays inside
    the container, where the compose healthcheck reads it.
    """
    try:
        check_space_id(space_id)
    except ContainerError as exc:
        return {"ok": False, "cdp": "", "detail": exc.reason}
    record = _read_state(space_id, state)
    if not record:
        return {"ok": False, "cdp": "", "detail": "no_record"}
    port = record.get("port")
    if not isinstance(port, int) or not 1 <= port <= 65535:
        return {"ok": False, "cdp": "", "detail": "bad_record"}
    # ``cdp`` is what callers hand to ``connect_over_cdp``; the probe adds the
    # discovery path to it.
    base = f"http://127.0.0.1:{port}"
    url = f"{base}/json/version"
    try:
        body = _http_get(url, timeout)
    except (TimeoutError, socket.timeout):
        return {"ok": False, "cdp": base, "detail": "timeout"}
    except urllib.error.URLError as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, (TimeoutError, socket.timeout)):
            return {"ok": False, "cdp": base, "detail": "timeout"}
        return {"ok": False, "cdp": base, "detail": f"unreachable: {reason}"}
    except OSError as exc:
        return {"ok": False, "cdp": base, "detail": f"unreachable: {exc}"}
    try:
        payload = json.loads(body.decode("utf-8", "replace"))
    except (ValueError, UnicodeDecodeError):
        return {"ok": False, "cdp": base, "detail": "bad_body"}
    if not isinstance(payload, dict):
        return {"ok": False, "cdp": base, "detail": "bad_body"}
    browser = str(payload.get("Browser") or "")
    if not browser and not payload.get("webSocketDebuggerUrl"):
        return {"ok": False, "cdp": base, "detail": "bad_body"}
    return {"ok": True, "cdp": base, "detail": browser or "cdp reachable"}


# -- internals -------------------------------------------------------------


def _docker_bin() -> str:
    found = shutil.which("docker")
    if not found:
        raise ContainerError("docker_missing", "the docker CLI is not on PATH")
    return found


def _compose_file() -> Path:
    path = compose_path()
    if not path.is_file():
        raise ContainerError("compose_missing", f"{path} does not exist")
    return path


def _compose_env(spec: Spec, port: int) -> dict[str, str]:
    env = dict(os.environ)
    env.update({
        "WARMING_ACCOUNT": spec.account,
        "WARMING_PROXY": spec.proxy_url,
        "WARMING_EXPECTED_IP": spec.expected_ip,
        "WARMING_CDP_PORT": str(port),
        "WARMING_IMAGE": spec.image,
    })
    return env


def _run_compose(
    argv: list[str],
    env: Mapping[str, str],
    runner: Callable[..., Any] | None,
) -> Any:
    run = runner or _subprocess_run
    try:
        result = run(argv, env=env, timeout=COMPOSE_TIMEOUT_SECONDS)
    except FileNotFoundError as exc:
        raise ContainerError("docker_missing", str(exc)) from None
    except subprocess.TimeoutExpired:
        raise ContainerError(
            "compose_failed", f"docker compose took longer than {COMPOSE_TIMEOUT_SECONDS:.0f}s"
        ) from None
    except OSError as exc:
        raise ContainerError("compose_failed", str(exc)) from None
    if result.returncode != 0:
        stderr = str(getattr(result, "stderr", "") or "").strip()
        raise ContainerError("compose_failed", (stderr or "no stderr")[-600:])
    return result


def _subprocess_run(argv: list[str], *, env: Mapping[str, str], timeout: float) -> Any:
    return subprocess.run(
        list(argv),
        env=dict(env),
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _ephemeral_port() -> int:
    """An unused port the kernel just handed out, used only as a seed."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def _pick_port(
    *,
    ephemeral: Callable[[], int] | None = None,
    free: Callable[[int], bool] | None = None,
    attempts: int = 16,
) -> int:
    """Map an OS-assigned ephemeral port into the CDP range and confirm it."""
    ephemeral = ephemeral or _ephemeral_port
    free = free or _port_free
    span = PORT_HIGH - PORT_LOW + 1
    for _ in range(attempts):
        candidate = PORT_LOW + (ephemeral() % span)
        if free(candidate):
            return candidate
    raise ContainerError("port_exhausted", f"no free port in {PORT_LOW}-{PORT_HIGH}")


def _http_get(url: str, timeout: float) -> bytes:
    # The URL is built from the loopback port recorded by up(); never user text.
    with urllib.request.urlopen(url, timeout=timeout) as response:  # noqa: S310
        return response.read(64 * 1024)


def _state_file(space_id: str, state: Path | None) -> Path:
    return Path(state or state_dir()) / f"{space_id}.json"


def _write_state(spec: Spec, port: int, state: Path | None) -> None:
    path = _state_file(spec.space_id, state)
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "space_id": spec.space_id,
        "account": spec.account,
        "port": port,
        "image": spec.image,
        # Scheme + a loopback address: the credentials are never written here,
        # and ``down`` only needs the variable to interpolate.
        "proxy_placeholder": spec.proxy_url.split("://", 1)[0] + "://127.0.0.1:1",
        "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(record, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def _read_state(space_id: str, state: Path | None) -> dict[str, Any] | None:
    path = _state_file(space_id, state)
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def _clear_state(space_id: str, state: Path | None) -> None:
    try:
        _state_file(space_id, state).unlink()
    except OSError:
        pass
