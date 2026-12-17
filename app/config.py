from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _bool_env(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _int_env(name: str, default: int) -> int:
    value = os.getenv(name, str(default))
    try:
        return int(value)
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    data_dir: Path = Path(os.getenv("OPS_DATA_DIR", "/data"))
    aitoearn_api_base: str = os.getenv(
        "AITOEARN_API_BASE", "http://aitoearn-server:3002"
    ).rstrip("/")
    aitoearn_ai_base: str = os.getenv(
        "AITOEARN_AI_BASE", "http://aitoearn-ai:3010"
    ).rstrip("/")
    aitoearn_token_file: Path = Path(
        os.getenv("AITOEARN_TOKEN_FILE", "/run/aitoearn/token.txt")
    )
    public_base_url: str = os.getenv(
        "OPS_PUBLIC_BASE_URL", "https://152.136.42.128:8080/ops"
    ).rstrip("/")
    viewer_idle_seconds: int = max(60, min(86400, _int_env("OPS_VIEWER_IDLE_SECONDS", 1800)))
    viewer_limit: int = max(1, min(20, _int_env("OPS_VIEWER_LIMIT", 10)))
    # A batch slot is a real Chromium and a real login.  Two knobs keep a
    # 20-row CSV from turning into 20 simultaneous sign-ins on one egress IP:
    # starts are spaced, and a task parked on a human check gives its slot back
    # after this long instead of blocking the queue for viewer_idle_seconds.
    auto_stagger_seconds: float = max(
        0.0, min(60.0, float(os.getenv("OPS_AUTO_STAGGER_SECONDS", "4")))
    )
    # Minimum seconds between two sign-in starts sharing one exit.  A batch
    # sheet often puts two accounts behind the same proxy; firing them back to
    # back from one IP reads as scripted.  0 disables the per-exit pacing.
    auto_exit_gap_seconds: float = max(
        0.0, min(3600.0, float(os.getenv("OPS_AUTO_EXIT_GAP_SECONDS", "60")))
    )
    # How long a parked browser waits for a human before the slot is handed
    # back.  The browser itself stays until human_hold_seconds.
    auto_hold_seconds: int = max(30, min(3600, _int_env("OPS_AUTO_HOLD_SECONDS", 90)))
    human_hold_seconds: int = max(
        120, min(7200, _int_env("OPS_HUMAN_HOLD_SECONDS", 1800))
    )
    proxy_controller_base: str = os.getenv(
        "OPS_AUTH_PROXY_CONTROLLER", "http://aitoearn-auth-proxy:9090"
    ).rstrip("/")
    proxy_group_name: str = os.getenv("OPS_AUTH_PROXY_GROUP", "TikTok")
    proxy_config_dir: Path = Path(os.getenv("OPS_AUTH_PROXY_DIR", "/etc/aitoearn-proxy"))
    # Only tests may override this explicitly; deployment defaults to HTTPS only.
    viewer_allow_insecure_test: bool = False
    ai_model: str = os.getenv("AITOEARN_AI_MODEL", "DeepSeek-V4.1-Flash")
    max_upload_bytes: int = _int_env("OPS_MAX_UPLOAD_BYTES", 1024 * 1024 * 1024)
    request_timeout_seconds: float = float(os.getenv("OPS_REQUEST_TIMEOUT", "90"))
    # Warming is opt-in: a session opens a real browser with a real account.
    warming_enabled: bool = _bool_env("OPS_WARMING_ENABLED", False)
    warming_interval_seconds: int = max(
        60, min(86400, _int_env("OPS_WARMING_INTERVAL_SECONDS", 900))
    )
    warming_max_sessions_per_tick: int = max(
        1, min(10, _int_env("OPS_WARMING_MAX_SESSIONS", 3))
    )

    @property
    def db_path(self) -> Path:
        return self.data_dir / "ops.sqlite3"

    @property
    def media_dir(self) -> Path:
        return self.data_dir / "media"

    @property
    def thumbnail_dir(self) -> Path:
        return self.data_dir / "thumbnails"


settings = Settings()

