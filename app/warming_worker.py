"""The process inside one warming container: launch Chromium, answer, stop clean.

The image's fail-closed entrypoint has already refused to start without a proxy,
installed the default-deny egress and proved the exit IP before it execs this
module, so the worker inherits a network it can trust.  Its job is narrow:

* start Chromium with a fixed debugging port and the account's profile
  directory, and add ``--proxy-server`` only because the entrypoint validated
  ``WARMING_PROXY`` — nothing here re-checks TLS or rewrites the URL;
* answer ``GET /health`` on ``0.0.0.0:8099`` for the compose healthcheck, and
  nothing else: screenshots and actions run in the ops process over CDP;
* exit non-zero the moment Chromium dies, so ``restart: unless-stopped``
  replaces a broken container instead of leaving an empty one "healthy";
* on SIGTERM stop Chromium first and leave the profile clean for the next boot.

Standard library only: this module is copied into the warming image, which
does not carry the ops requirements.
"""
from __future__ import annotations

import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Mapping
from urllib.parse import urlsplit

HEALTH_HOST = "0.0.0.0"
HEALTH_PORT = 8099
CDP_PORT = 9222
PROFILE_DIR = "/data/warming_profiles"
DEFAULT_CHROMIUM = "/usr/bin/chromium"
SHUTDOWN_GRACE_SECONDS = 10.0
POLL_SECONDS = 0.25

#: Fixed at import, which happens once per container start.
STARTED_AT = datetime.now(timezone.utc).isoformat(timespec="seconds")


def build_chromium_argv(
    env: Mapping[str, str] | None = None,
    *,
    chromium: str | None = None,
    profile_dir: str | None = None,
    port: int | None = None,
) -> list[str]:
    """The Chromium command line for one container.

    ``--proxy-server`` is added only when ``WARMING_PROXY`` is set.  In the image
    it always is (the entrypoint exits without it); on a developer machine the
    same module can run proxy-less, and a flag carrying an empty URL would make
    Chromium fall back to a direct connection while looking configured.
    """
    env = os.environ if env is None else env
    binary = chromium or env.get("CHROME_BIN") or _which("chromium") or DEFAULT_CHROMIUM
    profile = profile_dir or env.get("WARMING_PROFILE_DIR") or PROFILE_DIR
    # Always 9222 inside the container: compose publishes 127.0.0.1:<host
    # port>:9222, so the container side of that mapping is fixed. The host port
    # (WARMING_CDP_PORT) is a compose-level variable and must not be read here.
    debug_port = int(port or CDP_PORT)
    argv = [
        binary,
        f"--remote-debugging-port={debug_port}",
        # Published to 127.0.0.1 on the host by compose; inside, Chromium must
        # listen on all interfaces or the published port reaches nothing.
        "--remote-debugging-address=0.0.0.0",
        f"--user-data-dir={profile}",
        "--headless=new",
        "--no-sandbox",
        "--disable-dev-shm-usage",
        "--disable-gpu",
    ]
    proxy = (env.get("WARMING_PROXY") or "").strip()
    if proxy:
        argv.append(f"--proxy-server={proxy}")
    argv.extend(_split_args(env.get("CHROMIUM_EXTRA_ARGS") or ""))
    return argv


def health_payload(
    pid: int | None = None,
    cdp: str | None = None,
    started_at: str | None = None,
) -> dict[str, Any]:
    """The body of ``GET /health``, exactly as the ops side reads it."""
    return {
        "ok": True,
        "cdp": cdp or f"http://127.0.0.1:{CDP_PORT}",
        "pid": int(os.getpid() if pid is None else pid),
        "started_at": started_at or STARTED_AT,
    }


class _HealthHandler(BaseHTTPRequestHandler):
    server_version = "warming-worker/1"
    payload: Callable[[], dict[str, Any]] = staticmethod(health_payload)

    def do_GET(self) -> None:  # noqa: N802 - http.server names these
        if urlsplit(self.path).path != "/health":
            self.send_error(404, "not found")
            return
        body = json.dumps(self.payload()).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_HEAD(self) -> None:  # noqa: N802
        if urlsplit(self.path).path != "/health":
            self.send_error(404, "not found")
            return
        body = json.dumps(self.payload()).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        """Silence per-request logging: the healthcheck runs every 15 s."""
        return


def make_health_server(
    host: str = HEALTH_HOST,
    port: int = HEALTH_PORT,
    payload: Callable[[], dict[str, Any]] | None = None,
) -> ThreadingHTTPServer:
    """A threaded HTTP server answering ``/health``; bound but not yet serving."""
    handler = _HealthHandler
    if payload is not None:
        handler = type("_BoundHealthHandler", (_HealthHandler,), {"payload": staticmethod(payload)})
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    return server


def main(
    env: Mapping[str, str] | None = None,
    *,
    spawn: Callable[[list[str]], Any] | None = None,
    stop: threading.Event | None = None,
    serve: bool = True,
) -> int:
    """Run until Chromium exits (1), SIGTERM arrives (0), or it cannot start (3)."""
    env = dict(os.environ if env is None else env)
    stop_event = stop or threading.Event()
    _install_signal_handlers(stop_event)

    argv = build_chromium_argv(env)
    server: ThreadingHTTPServer | None = None
    if serve:
        health_port = int(env.get("WARMING_HEALTH_PORT") or HEALTH_PORT)
        server = make_health_server(port=health_port)
        threading.Thread(target=server.serve_forever, name="health", daemon=True).start()
        print(
            f"[warming-worker] health on http://{HEALTH_HOST}:{health_port}/health",
            flush=True,
        )

    try:
        try:
            process = (spawn or subprocess.Popen)(argv)
        except FileNotFoundError:
            print(f"[warming-worker] chromium not found: {argv[0]}", file=sys.stderr, flush=True)
            return 3
        except OSError as exc:
            print(f"[warming-worker] chromium did not start: {exc}", file=sys.stderr, flush=True)
            return 3

        print(f"[warming-worker] chromium pid {getattr(process, 'pid', '?')}", flush=True)
        while not stop_event.is_set():
            code = process.poll()
            if code is not None:
                print(
                    f"[warming-worker] chromium exited with {code}; stopping the container",
                    file=sys.stderr,
                    flush=True,
                )
                return 1
            stop_event.wait(POLL_SECONDS)
        print("[warming-worker] stopping on signal", flush=True)
        _terminate(process)
        return 0
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()


def _terminate(process: Any) -> None:
    """Ask Chromium to exit, then insist; the profile must not be left half-written."""
    if process.poll() is not None:
        return
    try:
        process.terminate()
    except OSError:
        return
    deadline = time.monotonic() + SHUTDOWN_GRACE_SECONDS
    while process.poll() is None and time.monotonic() < deadline:
        time.sleep(0.1)
    if process.poll() is None:
        try:
            process.kill()
        except OSError:
            pass
        try:
            process.wait(timeout=5)
        except Exception:  # noqa: BLE001 - nothing left to do while exiting
            pass


def _install_signal_handlers(stop: threading.Event) -> None:
    def handle(signum: int, frame: Any) -> None:  # noqa: ARG001
        stop.set()

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, handle)
        except (ValueError, OSError):
            # Not the main thread (tests): the caller owns the stop event.
            return


def _split_args(raw: str) -> list[str]:
    if not raw.strip():
        return []
    try:
        return shlex.split(raw)
    except ValueError:
        return raw.split()


def _which(name: str) -> str | None:
    found = shutil.which(name)
    return found or None


if __name__ == "__main__":
    sys.exit(main())
