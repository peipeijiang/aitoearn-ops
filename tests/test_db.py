from pathlib import Path

from app.db import get_draft, init_db, insert_draft, list_drafts, update_draft


def test_draft_round_trip(tmp_path: Path):
    db = tmp_path / "ops.sqlite3"
    init_db(db)
    item = insert_draft(
        db,
        {
            "id": "draft-1",
            "original_filename": "demo.mp4",
            "stored_filename": "abc.mp4",
            "mime_type": "video/mp4",
            "media_type": "video",
            "size_bytes": 1234,
            "sha256": "a" * 64,
            "title": "Demo",
            "tags": ["#Mexico"],
        },
    )
    assert item["tags"] == ["#Mexico"]
    update_draft(
        db,
        "draft-1",
        {
            "status": "queued",
            "ai_visual_summary": "人物正在打开纸袋",
            "ai_title_options_json": '["标题一", "标题二"]',
            "ai_frame_count": 5,
        },
    )
    assert get_draft(db, "draft-1")["status"] == "queued"
    assert get_draft(db, "draft-1")["ai_title_options"] == ["标题一", "标题二"]
    items, total = list_drafts(db, query="Mexico")
    assert total == 1
    assert items[0]["id"] == "draft-1"



def test_authorization_schema_adds_completed_without_losing_tasks(tmp_path: Path):
    import sqlite3

    from app.db import get_authorization_task, set_authorization_status

    db = tmp_path / "ops.sqlite3"
    conn = sqlite3.connect(db)
    conn.execute(
        """
        CREATE TABLE authorization_tasks (
            id TEXT PRIMARY KEY,
            note TEXT NOT NULL,
            expected_username TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('pending', 'waiting', 'awaiting_review', 'canceled', 'expired', 'failed')),
            created_at TEXT NOT NULL,
            attempt_count INTEGER NOT NULL DEFAULT 1,
            review_reason TEXT,
            attention_required INTEGER NOT NULL DEFAULT 0,
            attention_reason TEXT,
            auto_stage TEXT NOT NULL DEFAULT 'manual',
            proxy_label TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute(
        "INSERT INTO authorization_tasks (id, note, expected_username, status, created_at, review_reason) VALUES (?, ?, ?, ?, ?, ?)",
        ("task-old", "mrmarpvf6k1", "", "awaiting_review", "2026-12-03T10:00:00+00:00", "本地账号映射缺失或不唯一"),
    )
    conn.commit()
    conn.close()

    init_db(db)
    item = get_authorization_task(db, "task-old")
    assert item["note"] == "mrmarpvf6k1"
    assert item["review_reason"] == "本地账号映射缺失或不唯一"
    assert item["attempt_count"] == 1

    updated = set_authorization_status(db, "task-old", "completed")
    assert updated["status"] == "completed"
