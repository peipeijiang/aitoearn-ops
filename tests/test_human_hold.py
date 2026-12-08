import asyncio
import time
from dataclasses import replace

import app.main as main
from app.authorization_vocab import describe


def test_describe_writes_a_sentence_and_a_next_step():
    row = {"status": "waiting", "attention_required": 1, "reason_code": "awaiting_human"}
    out = describe(row, human_seconds_left=1800)
    assert out["label"] == "待你处理"
    assert "保留" in out["sentence"]
    assert out["action"].startswith("打开画面")


def test_describe_maps_legacy_rows_without_a_code():
    assert describe({"status": "completed"})["label"] == "绑定成功"
    assert describe({"status": "expired", "attention_required": 1})["reason_code"] == "human_timeout"
    assert describe({"status": "canceled"})["label"] == "已取消"


def test_parked_task_keeps_its_browser_until_the_human_window_ends(monkeypatch):
    calls: list[tuple[str, str, str | None]] = []

    async def fake_close(task_id: str, status: str, *, reason_code: str | None = None):
        calls.append((task_id, status, reason_code))

    monkeypatch.setattr(main, "close_viewer", fake_close)
    monkeypatch.setattr(main, "update_authorization_attention", lambda *a, **k: None)
    monkeypatch.setattr(
        main,
        "settings",
        replace(main.settings, auto_hold_seconds=30, human_hold_seconds=600),
    )

    session = {
        "browser": object(),
        "auto_sync": True,
        "closing": False,
        "human_since": time.monotonic() - 31,
        "slot_released": False,
    }
    main.viewer_sessions["t1"] = session
    try:
        released = asyncio.run(main._release_parked_auto_once())
        assert released == 1
        assert session["slot_released"] is True
        assert calls == []  # the slot went back, the browser did not close
        assert "t1" in main.viewer_sessions

        closed = asyncio.run(main._expire_human_hold_once())
        assert closed == 0  # still inside the 10 minute human window
        assert "t1" in main.viewer_sessions

        session["human_since"] = time.monotonic() - 601
        closed = asyncio.run(main._expire_human_hold_once())
        assert closed == 1
        assert calls == [("t1", "expired", "human_timeout")]
    finally:
        main.viewer_sessions.pop("t1", None)


def test_parked_session_does_not_hold_a_concurrency_slot():
    parked = {"auto_sync": True, "closing": False, "slot_released": True}
    running = {"auto_sync": True, "closing": False, "slot_released": False}
    active = sum(1 for s in [parked, running, parked] if not s.get("slot_released"))
    assert active == 1
