from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


AUTHORIZATION_TASK_SCHEMA = """
CREATE TABLE authorization_tasks (
    id TEXT PRIMARY KEY,
    note TEXT NOT NULL,
    expected_username TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'waiting', 'awaiting_review', 'completed', 'canceled', 'expired', 'failed')),
    created_at TEXT NOT NULL,
    attempt_count INTEGER NOT NULL DEFAULT 1,
    review_reason TEXT,
    attention_required INTEGER NOT NULL DEFAULT 0,
    attention_reason TEXT,
    reason_code TEXT,
    auto_stage TEXT NOT NULL DEFAULT 'manual',
    proxy_label TEXT NOT NULL DEFAULT ''
)
"""


@contextmanager
def connect(path: Path) -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with connect(path) as conn:
        existing = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='authorization_tasks'").fetchone()
        if existing and "'completed'" not in existing[0]:
            legacy_rows = [dict(row) for row in conn.execute("SELECT * FROM authorization_tasks")]
            conn.execute("ALTER TABLE authorization_tasks RENAME TO authorization_tasks_legacy")
            conn.execute(AUTHORIZATION_TASK_SCHEMA)
            for row in legacy_rows:
                conn.execute(
                    """
                    INSERT INTO authorization_tasks
                        (id, note, expected_username, status, created_at, attempt_count,
                         review_reason, attention_required, attention_reason, auto_stage, proxy_label)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        row["id"], row["note"], row["expected_username"], row["status"], row["created_at"],
                        row.get("attempt_count") or 1, row.get("review_reason"), row.get("attention_required") or 0,
                        row.get("attention_reason"), row.get("auto_stage") or "manual", row.get("proxy_label") or "",
                    ),
                )
            conn.execute("DROP TABLE authorization_tasks_legacy")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS authorization_tasks (
                id TEXT PRIMARY KEY,
                note TEXT NOT NULL,
                expected_username TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('pending', 'waiting', 'awaiting_review', 'completed', 'canceled', 'expired', 'failed')),
                created_at TEXT NOT NULL,
                attempt_count INTEGER NOT NULL DEFAULT 1,
                review_reason TEXT,
                attention_required INTEGER NOT NULL DEFAULT 0,
                attention_reason TEXT,
                auto_stage TEXT NOT NULL DEFAULT 'manual',
                proxy_label TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS drafts (
                id TEXT PRIMARY KEY,
                original_filename TEXT NOT NULL,
                stored_filename TEXT NOT NULL,
                thumbnail_filename TEXT,
                mime_type TEXT NOT NULL,
                media_type TEXT NOT NULL CHECK (media_type IN ('video', 'image')),
                size_bytes INTEGER NOT NULL,
                sha256 TEXT NOT NULL,
                width INTEGER,
                height INTEGER,
                duration_seconds REAL,
                title TEXT NOT NULL DEFAULT '',
                body TEXT NOT NULL DEFAULT '',
                tags_json TEXT NOT NULL DEFAULT '[]',
                notes TEXT NOT NULL DEFAULT '',
                locale TEXT NOT NULL DEFAULT 'es-MX',
                status TEXT NOT NULL DEFAULT 'draft',
                publish_flow_id TEXT,
                publish_record_id TEXT,
                publish_asset_id TEXT,
                publish_asset_url TEXT,
                publish_account_ids_json TEXT NOT NULL DEFAULT '[]',
                publish_at TEXT,
                work_link TEXT,
                publish_error TEXT,
                last_ai_model TEXT,
                ai_visual_summary TEXT,
                ai_title_options_json TEXT NOT NULL DEFAULT '[]',
                ai_frame_count INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_drafts_created_at
                ON drafts(created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_drafts_sha256
                ON drafts(sha256);
            CREATE INDEX IF NOT EXISTS idx_drafts_status
                ON drafts(status);
            """
        )
        auth_columns = {row["name"] for row in conn.execute("PRAGMA table_info(authorization_tasks)")}
        if "attempt_count" not in auth_columns:
            conn.execute("ALTER TABLE authorization_tasks ADD COLUMN attempt_count INTEGER NOT NULL DEFAULT 1")
        if "review_reason" not in auth_columns:
            conn.execute("ALTER TABLE authorization_tasks ADD COLUMN review_reason TEXT")
        if "attention_required" not in auth_columns:
            conn.execute("ALTER TABLE authorization_tasks ADD COLUMN attention_required INTEGER NOT NULL DEFAULT 0")
        if "attention_reason" not in auth_columns:
            conn.execute("ALTER TABLE authorization_tasks ADD COLUMN attention_reason TEXT")
        if "reason_code" not in auth_columns:
            conn.execute("ALTER TABLE authorization_tasks ADD COLUMN reason_code TEXT")
        if "auto_stage" not in auth_columns:
            conn.execute("ALTER TABLE authorization_tasks ADD COLUMN auto_stage TEXT NOT NULL DEFAULT 'manual'")
        if "proxy_label" not in auth_columns:
            conn.execute("ALTER TABLE authorization_tasks ADD COLUMN proxy_label TEXT NOT NULL DEFAULT ''")
        columns = {
            row["name"] for row in conn.execute("PRAGMA table_info(drafts)").fetchall()
        }
        for column in ("publish_asset_id", "publish_asset_url"):
            if column not in columns:
                conn.execute(f"ALTER TABLE drafts ADD COLUMN {column} TEXT")
        if "ai_visual_summary" not in columns:
            conn.execute("ALTER TABLE drafts ADD COLUMN ai_visual_summary TEXT")
        if "ai_title_options_json" not in columns:
            conn.execute(
                "ALTER TABLE drafts ADD COLUMN ai_title_options_json TEXT NOT NULL DEFAULT '[]'"
            )
        if "ai_frame_count" not in columns:
            conn.execute(
                "ALTER TABLE drafts ADD COLUMN ai_frame_count INTEGER NOT NULL DEFAULT 0"
            )


def _decode_draft(row: sqlite3.Row | None) -> dict[str, Any] | None:
    if row is None:
        return None
    item = dict(row)
    item["tags"] = json.loads(item.pop("tags_json") or "[]")
    item["ai_title_options"] = json.loads(
        item.pop("ai_title_options_json") or "[]"
    )
    item["publish_account_ids"] = json.loads(
        item.pop("publish_account_ids_json") or "[]"
    )
    return item


def list_drafts(
    path: Path,
    *,
    query: str = "",
    media_type: str = "",
    status: str = "",
    limit: int = 60,
    offset: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    clauses: list[str] = []
    params: list[Any] = []
    if query:
        clauses.append(
            "(title LIKE ? OR body LIKE ? OR tags_json LIKE ? OR notes LIKE ? OR original_filename LIKE ?)"
        )
        needle = f"%{query}%"
        params.extend([needle] * 5)
    if media_type in {"video", "image"}:
        clauses.append("media_type = ?")
        params.append(media_type)
    if status:
        clauses.append("status = ?")
        params.append(status)
    where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
    with connect(path) as conn:
        total = conn.execute(
            f"SELECT COUNT(*) FROM drafts {where}", params
        ).fetchone()[0]
        rows = conn.execute(
            f"SELECT * FROM drafts {where} ORDER BY created_at DESC LIMIT ? OFFSET ?",
            [*params, limit, offset],
        ).fetchall()
    return [item for row in rows if (item := _decode_draft(row))], total


def get_draft(path: Path, draft_id: str) -> dict[str, Any] | None:
    with connect(path) as conn:
        row = conn.execute(
            "SELECT * FROM drafts WHERE id = ?", (draft_id,)
        ).fetchone()
    return _decode_draft(row)


def get_draft_by_hash(path: Path, sha256: str) -> dict[str, Any] | None:
    with connect(path) as conn:
        row = conn.execute(
            "SELECT * FROM drafts WHERE sha256 = ? ORDER BY created_at DESC LIMIT 1",
            (sha256,),
        ).fetchone()
    return _decode_draft(row)


def insert_draft(path: Path, values: dict[str, Any]) -> dict[str, Any]:
    now = utc_now()
    row = {
        "id": values["id"],
        "original_filename": values["original_filename"],
        "stored_filename": values["stored_filename"],
        "thumbnail_filename": values.get("thumbnail_filename"),
        "mime_type": values["mime_type"],
        "media_type": values["media_type"],
        "size_bytes": values["size_bytes"],
        "sha256": values["sha256"],
        "width": values.get("width"),
        "height": values.get("height"),
        "duration_seconds": values.get("duration_seconds"),
        "title": values.get("title", ""),
        "body": values.get("body", ""),
        "tags_json": json.dumps(values.get("tags", []), ensure_ascii=False),
        "notes": values.get("notes", ""),
        "locale": values.get("locale", "es-MX"),
        "status": "draft",
        "created_at": now,
        "updated_at": now,
    }
    columns = ", ".join(row)
    placeholders = ", ".join("?" for _ in row)
    with connect(path) as conn:
        conn.execute(
            f"INSERT INTO drafts ({columns}) VALUES ({placeholders})",
            list(row.values()),
        )
    result = get_draft(path, row["id"])
    assert result is not None
    return result


def update_draft(path: Path, draft_id: str, values: dict[str, Any]) -> dict[str, Any] | None:
    allowed = {
        "title",
        "body",
        "tags_json",
        "notes",
        "locale",
        "status",
        "publish_flow_id",
        "publish_record_id",
        "publish_asset_id",
        "publish_asset_url",
        "publish_account_ids_json",
        "publish_at",
        "work_link",
        "publish_error",
        "last_ai_model",
        "ai_visual_summary",
        "ai_title_options_json",
        "ai_frame_count",
    }
    clean = {key: value for key, value in values.items() if key in allowed}
    if not clean:
        return get_draft(path, draft_id)
    clean["updated_at"] = utc_now()
    assignments = ", ".join(f"{key} = ?" for key in clean)
    with connect(path) as conn:
        conn.execute(
            f"UPDATE drafts SET {assignments} WHERE id = ?",
            [*clean.values(), draft_id],
        )
    return get_draft(path, draft_id)


def delete_draft(path: Path, draft_id: str) -> dict[str, Any] | None:
    existing = get_draft(path, draft_id)
    if existing is None:
        return None
    with connect(path) as conn:
        conn.execute("DELETE FROM drafts WHERE id = ?", (draft_id,))
    return existing



_UNSET: Any = object()


def create_authorization_task(
    path: Path,
    task_id: str,
    note: str,
    expected_username: str,
    *,
    auto_stage: str = "manual",
    attention_reason: str | None = None,
    proxy_label: str = "",
) -> dict[str, Any]:
    with connect(path) as conn:
        conn.execute(
            "INSERT INTO authorization_tasks (id, note, expected_username, status, created_at, auto_stage, attention_required, attention_reason, proxy_label) VALUES (?, ?, ?, 'pending', ?, ?, 0, ?, ?)",
            (task_id, note, expected_username, utc_now(), auto_stage, attention_reason, proxy_label),
        )
    return get_authorization_task(path, task_id)


def get_authorization_task(path: Path, task_id: str) -> dict[str, Any] | None:
    with connect(path) as conn:
        row = conn.execute("SELECT * FROM authorization_tasks WHERE id = ?", (task_id,)).fetchone()
    return dict(row) if row else None


def list_authorization_tasks(path: Path) -> list[dict[str, Any]]:
    with connect(path) as conn:
        rows = conn.execute(
            """
            SELECT * FROM authorization_tasks
            ORDER BY
                CASE
                    WHEN attention_required = 1 AND status = 'waiting' THEN 0
                    WHEN status = 'awaiting_review' THEN 1
                    WHEN status = 'waiting' THEN 2
                    WHEN status = 'pending' AND auto_stage = 'queued' THEN 3
                    WHEN status = 'pending' THEN 4
                    ELSE 5
                END ASC,
                created_at DESC,
                rowid DESC
            """
        ).fetchall()
    return [dict(row) for row in rows]


def set_authorization_status(path: Path, task_id: str, status: str, *, reason_code: str | None = None) -> dict[str, Any] | None:
    with connect(path) as conn:
        if status in ("canceled", "expired", "failed", "awaiting_review", "completed"):
            conn.execute(
                "UPDATE authorization_tasks SET status = ?, reason_code = ?, attention_required = 0, auto_stage = CASE WHEN auto_stage = 'manual' THEN 'manual' ELSE 'done' END WHERE id = ?",
                (status, reason_code, task_id),
            )
        else:
            conn.execute("UPDATE authorization_tasks SET status = ? WHERE id = ?", (status, task_id))
    return get_authorization_task(path, task_id)


def update_authorization_attention(
    path: Path,
    task_id: str,
    *,
    auto_stage: Any = _UNSET,
    attention_required: Any = _UNSET,
    attention_reason: Any = _UNSET,
    reason_code: Any = _UNSET,
) -> dict[str, Any] | None:
    updates: list[str] = []
    params: list[Any] = []
    if auto_stage is not _UNSET:
        updates.append("auto_stage = ?")
        params.append(auto_stage)
    if attention_required is not _UNSET:
        updates.append("attention_required = ?")
        params.append(1 if attention_required else 0)
    if attention_reason is not _UNSET:
        updates.append("attention_reason = ?")
        params.append(attention_reason)
    if reason_code is not _UNSET:
        updates.append("reason_code = ?")
        params.append(reason_code)
    if updates:
        with connect(path) as conn:
            conn.execute(
                f"UPDATE authorization_tasks SET {', '.join(updates)} WHERE id = ?",
                [*params, task_id],
            )
    return get_authorization_task(path, task_id)


def retry_authorization_task(
    path: Path,
    task_id: str,
    *,
    auto_stage: str = "manual",
    attention_reason: str | None = None,
    proxy_label: str | None = None,
) -> dict[str, Any] | None:
    with connect(path) as conn:
        if proxy_label is not None:
            updated = conn.execute(
                "UPDATE authorization_tasks SET status = 'pending', reason_code = NULL, review_reason = NULL, attention_required = 0, attention_reason = ?, auto_stage = ?, proxy_label = ?, attempt_count = attempt_count + 1 WHERE id = ? AND status IN ('failed', 'expired', 'canceled')",
                (attention_reason, auto_stage, proxy_label, task_id),
            ).rowcount
        else:
            updated = conn.execute(
                "UPDATE authorization_tasks SET status = 'pending', reason_code = NULL, review_reason = NULL, attention_required = 0, attention_reason = ?, auto_stage = ?, attempt_count = attempt_count + 1 WHERE id = ? AND status IN ('failed', 'expired', 'canceled')",
                (attention_reason, auto_stage, task_id),
            ).rowcount
    return get_authorization_task(path, task_id) if updated else None


def set_authorization_review(path: Path, task_id: str, attempt: int, reason: str) -> bool:
    # The review reason is the terminal verdict.  Clear the in-flight
    # attention text in the same statement so a finished row never shows
    # "已完成" next to "正在等待同步" (a failed verdict re-sets its reason
    # right after this call).
    with connect(path) as conn:
        return bool(conn.execute(
            "UPDATE authorization_tasks SET review_reason = ?, attention_reason = NULL WHERE id = ? AND attempt_count = ? AND status = 'waiting'",
            (reason, task_id, attempt),
        ).rowcount)


def recover_authorization_tasks(path: Path) -> None:
    with connect(path) as conn:
        conn.execute(
            "UPDATE authorization_tasks SET status = 'expired', reason_code = NULL, attention_required = 0, attention_reason = NULL, auto_stage = CASE WHEN auto_stage = 'manual' THEN 'manual' ELSE 'done' END WHERE status IN ('waiting', 'pending')"
        )


def delete_authorization_task(path: Path, task_id: str) -> bool:
    with connect(path) as conn:
        return bool(conn.execute("DELETE FROM authorization_tasks WHERE id = ?", (task_id,)).rowcount)
