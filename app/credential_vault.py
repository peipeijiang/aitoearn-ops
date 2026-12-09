"""Encrypted, file-backed credential retention for batch authorization tasks.

The SQLite task table intentionally never stores TikTok passwords.  Batch
credentials are kept here so a process restart does not lose the ability to
retry an automatic login.  The vault is encrypted with a key file that lives
next to it, both readable only by the service account.
"""
from __future__ import annotations

import base64
import json
import logging
import os
import time
from pathlib import Path
from typing import Any

from cryptography.fernet import Fernet, InvalidToken

logger = logging.getLogger(__name__)

_KEY_NAME = ".credential-vault.key"
_VAULT_NAME = "credential-vault.json"


class CredentialVault:
    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        self.key_path = self.root / _KEY_NAME
        self.path = self.root / _VAULT_NAME

    # -- key / file plumbing -------------------------------------------------
    def _ensure_root(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.root, 0o700)
        except OSError:
            pass

    def _key(self) -> bytes:
        self._ensure_root()
        try:
            key = self.key_path.read_bytes().strip()
            if key:
                return key
        except FileNotFoundError:
            pass
        key = base64.urlsafe_b64encode(os.urandom(32))
        try:
            fd = os.open(self.key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            return self.key_path.read_bytes().strip()
        with os.fdopen(fd, "wb") as handle:
            handle.write(key)
        return key

    def _fernet(self) -> Fernet:
        return Fernet(self._key())

    def _read(self) -> dict[str, dict[str, Any]]:
        if not self.path.exists():
            return {}
        try:
            payload = self._fernet().decrypt(self.path.read_bytes())
            data = json.loads(payload.decode("utf-8"))
        except (InvalidToken, ValueError, OSError, json.JSONDecodeError):
            logger.warning("credential vault is unreadable; preserving it as a .corrupt file")
            try:
                self.path.replace(self.path.with_name(f"{_VAULT_NAME}.corrupt-{int(time.time())}"))
            except OSError:
                pass
            return {}
        items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(items, dict):
            return {}
        return {str(k): v for k, v in items.items() if isinstance(v, dict)}

    def _write(self, items: dict[str, dict[str, Any]]) -> None:
        self._ensure_root()
        payload = json.dumps({"version": 1, "items": items}, separators=(",", ":")).encode("utf-8")
        token = self._fernet().encrypt(payload)
        tmp = self.path.with_name(f".{_VAULT_NAME}.tmp-{os.getpid()}")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "wb") as handle:
                handle.write(token)
            os.replace(tmp, self.path)
            os.chmod(self.path, 0o600)
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass

    # -- public API ----------------------------------------------------------
    def put(
        self,
        task_id: str,
        login: str,
        password: str,
        explicit_proxy: dict[str, str] | None = None,
        two_factor_secret: str = "",
        workspace_id: str = "",
    ) -> None:
        if not task_id or not login or not password:
            return
        items = self._read()
        items[task_id] = {
            "login": login,
            "password": password,
            "explicit_proxy": dict(explicit_proxy) if explicit_proxy else None,
            "two_factor_secret": two_factor_secret or "",
            "workspace_id": workspace_id or "",
        }
        self._write(items)

    def get(self, task_id: str) -> dict[str, Any] | None:
        entry = self._read().get(task_id)
        if not entry:
            return None
        login = entry.get("login")
        password = entry.get("password")
        if not isinstance(login, str) or not isinstance(password, str) or not login or not password:
            return None
        proxy = entry.get("explicit_proxy")
        two_factor_secret = entry.get("two_factor_secret")
        workspace_id = entry.get("workspace_id")
        return {
            "login": login,
            "password": password,
            "explicit_proxy": dict(proxy) if isinstance(proxy, dict) else None,
            "two_factor_secret": two_factor_secret if isinstance(two_factor_secret, str) else "",
            "workspace_id": workspace_id if isinstance(workspace_id, str) else "",
        }

    def workspace_logins(self) -> list[tuple[str, str]]:
        """Return (workspace_id, login) for every saved batch credential.

        Only the account handle leaves the vault; passwords and proxy
        credentials stay sealed.
        """
        pairs: list[tuple[str, str]] = []
        for entry in self._read().values():
            workspace_id = entry.get("workspace_id")
            login = entry.get("login")
            if not isinstance(workspace_id, str) or not isinstance(login, str):
                continue
            if workspace_id.strip() and login.strip():
                pairs.append((workspace_id.strip(), login.strip()))
        return pairs

    def delete(self, task_id: str) -> None:
        items = self._read()
        if task_id in items:
            items.pop(task_id, None)
            self._write(items)
