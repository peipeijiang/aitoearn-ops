from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from fastapi.testclient import TestClient

from app import main
from app.aitoearn import AiToEarnError
from app.db import get_draft, init_db, insert_draft, update_draft


def _setup_test_env(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(
        main,
        "settings",
        replace(
            main.settings,
            data_dir=tmp_path,
            public_base_url="https://152.136.42.128:8080/ops",
        ),
    )
    monkeypatch.setattr(main, "publish_sync_last_run", 0.0)
    init_db(main.settings.db_path)


def _insert_video_draft(
    draft_id: str,
    *,
    original_filename: str,
    stored_filename: str,
    title: str,
    body: str,
    tags: list[str] | None = None,
    created_at: str | None = None,
) -> dict:
    item = insert_draft(
        main.settings.db_path,
        {
            "id": draft_id,
            "original_filename": original_filename,
            "stored_filename": stored_filename,
            "mime_type": "video/mp4",
            "media_type": "video",
            "size_bytes": 1024,
            "sha256": draft_id.ljust(64, "0")[:64],
            "title": title,
            "body": body,
            "tags": tags or [],
        },
    )
    if created_at:
        from app.db import connect

        with connect(main.settings.db_path) as conn:
            conn.execute("UPDATE drafts SET created_at = ? WHERE id = ?", (created_at, draft_id))
        item = get_draft(main.settings.db_path, draft_id)
    return item


def test_on_read_sync_updates_in_flight_and_reconciles_mcp_records(tmp_path: Path, monkeypatch):
    _setup_test_env(tmp_path, monkeypatch)

    queued = _insert_video_draft(
        "queued00001",
        original_filename="queued.mp4",
        stored_filename="aaaa11112222333344445555.mp4",
        title="Queued test video",
        body="Waiting for TikTok completion",
        created_at="2026-12-04T09:00:00+00:00",
    )
    update_draft(
        main.settings.db_path,
        queued["id"],
        {"status": "queued", "publish_flow_id": "ops-queued0000-123456"},
    )

    # Case 1: MCP publish matching stored_filename stem in flowId (video-01-bilingual.mp4)
    mcp_stem = _insert_video_draft(
        "3568d603ed7547aca1b59daa72b12222",
        original_filename="video-01-bilingual.mp4",
        stored_filename="d35a175ad3c403d67332c1d7.mp4",
        title="Una cámara pequeñita para grandes recuerdos 📸",
        body="Una camarita que cabe en tu bolsillo y te acompaña a guardar los momentos de cada día ✨",
        tags=["#GodoxC100", "#CamaraRetro"],
        created_at="2026-12-04T10:05:09+00:00",
    )

    # Case 2: MCP publish with slightly tweaked copy within 24h (godox-c100-plan1-final.mp4)
    mcp_similar = _insert_video_draft(
        "277967c1cad143618bbe3f3017c5d67e",
        original_filename="godox-c100-plan1-final.mp4",
        stored_filename="f67225e72faf3ebe728a5756.mp4",
        title="Cámara retro de bolsillo de 65g ✨ Godox C100",
        body="¿Una cámara retro tan ligera que cabe en tu bolsillo? 😍 La nueva Godox C100 pesa solo 65g, trae visor transparente, cambia entre foto y video con un toque y pasa tus recuerdos directo al celular por USB-C. 📷✨ ¿Te la llevarías a tu próximo viaje?",
        tags=["#GodoxC100", "#CamaraRetro", "#CamaraPortatil", "#CamaraDeBolsillo", "#FotografiaVintage", "#CamaraDigital"],
        created_at="2026-12-03T10:21:38+00:00",
    )

    async def fake_get_publish_flow(flow_id: str):
        if flow_id == "ops-queued0000-123456":
            return {
                "flowId": flow_id,
                "tasks": [
                    {
                        "id": "rec-queued-1",
                        "accountId": "tiktok_acc1",
                        "status": 1,
                        "workLink": "https://www.tiktok.com/@u/video/111",
                        "publishTime": "2026-12-04T09:02:00Z",
                    }
                ],
            }
        raise AiToEarnError("Publish flow not found", status_code=404)

    async def fake_list_publish_records():
        return [
            {
                "id": "6b1290894fef9a42c64f9f7a",
                "flowId": "mcp-godox-bilingual-d35a175ad3c4",
                "accountId": "tiktok_acc1",
                "type": "video",
                "status": 1,
                "title": "Una cámara pequeñita para grandes recuerdos 📸",
                "desc": "Una camarita que cabe en tu bolsillo y te acompaña a guardar los momentos de cada día ✨\n\n#GodoxC100 #CamaraRetro",
                "publishTime": "2026-12-04T10:06:49.800Z",
                "workLink": "https://www.tiktok.com/@user2797522066056/video/7715388034719534356",
                "createdAt": "2026-12-04T10:06:01.267Z",
            },
            {
                "id": "6b118c6f3aa1fea948173c06",
                "flowId": "mcp-godox-c100-24fade06f3",
                "accountId": "tiktok_acc1",
                "type": "video",
                "status": 1,
                "title": "Mini cámara retro de bolsillo de 65g ✨ Godox C100",
                "desc": "¿Una mini cámara retro de 65g que cabe en tu bolsillo? 😍 Esta Godox C100 en estilo plastilina trae visor transparente, cambia entre foto y video con un toque y pasa tus fotos directo al celular por USB-C. 📷✨ ¿Te la llevarías a tu próximo viaje?\n\n#GodoxC100 #MiniCamara #CamaraRetro #CamaraPortatil #CamaraDeBolsillo #FotografiaVintage #CamaraDigital",
                "publishTime": "2026-12-03T15:39:11.223Z",
                "workLink": "https://www.tiktok.com/@user2797522066056/video/7715102608142241032",
                "createdAt": "2026-12-03T15:36:15.002Z",
            },
            {
                "id": "rec-canceled",
                "flowId": "mcp-canceled-smoke",
                "accountId": "tiktok_acc1",
                "type": "video",
                "status": 9,
                "title": "Canceled smoke test",
                "desc": "Should never attach",
                "createdAt": "2026-12-04T11:00:00Z",
            },
        ]

    monkeypatch.setattr(main.client, "get_publish_flow", fake_get_publish_flow)
    monkeypatch.setattr(main.client, "list_publish_records", fake_list_publish_records)

    with TestClient(main.app) as tc:
        resp = tc.get("/api/drafts")
        assert resp.status_code == 200
        by_id = {item["id"]: item for item in resp.json()["items"]}

    assert by_id[queued["id"]]["status"] == "published"
    assert by_id[queued["id"]]["work_link"] == "https://www.tiktok.com/@u/video/111"
    assert by_id[queued["id"]]["publish_record_id"] == "rec-queued-1"

    assert by_id[mcp_stem["id"]]["status"] == "published"
    assert by_id[mcp_stem["id"]]["publish_flow_id"] == "mcp-godox-bilingual-d35a175ad3c4"
    assert by_id[mcp_stem["id"]]["publish_record_id"] == "6b1290894fef9a42c64f9f7a"
    assert by_id[mcp_stem["id"]]["work_link"] == "https://www.tiktok.com/@user2797522066056/video/7715388034719534356"
    assert by_id[mcp_stem["id"]]["publish_account_ids"] == ["tiktok_acc1"]

    assert by_id[mcp_similar["id"]]["status"] == "published"
    assert by_id[mcp_similar["id"]]["publish_flow_id"] == "mcp-godox-c100-24fade06f3"
    assert by_id[mcp_similar["id"]]["publish_record_id"] == "6b118c6f3aa1fea948173c06"
    assert by_id[mcp_similar["id"]]["work_link"] == "https://www.tiktok.com/@user2797522066056/video/7715102608142241032"


def test_sync_is_conservative_and_resilient_to_upstream_errors(tmp_path: Path, monkeypatch):
    _setup_test_env(tmp_path, monkeypatch)

    # Draft uploaded AFTER an older publish record should not link to it
    newer_draft = _insert_video_draft(
        "newer00001",
        original_filename="new.mp4",
        stored_filename="999988887777666655554444.mp4",
        title="Old published title exact match",
        body="This body existed on an older record before the draft was uploaded",
        created_at="2026-12-04T12:00:00+00:00",
    )

    async def fake_records_older():
        return [
            {
                "id": "rec-old",
                "flowId": "mcp-old-flow",
                "accountId": "tiktok_acc1",
                "type": "video",
                "status": 1,
                "title": "Old published title exact match",
                "desc": "This body existed on an older record before the draft was uploaded",
                "createdAt": "2026-12-03T08:00:00Z",
            }
        ]

    monkeypatch.setattr(main.client, "list_publish_records", fake_records_older)
    with TestClient(main.app) as tc:
        resp = tc.get("/api/drafts")
        assert resp.status_code == 200
        item = resp.json()["items"][0]
        assert item["id"] == newer_draft["id"]
        assert item["status"] == "draft"
        assert item["publish_flow_id"] is None

    # Upstream error must not break GET /api/drafts
    async def fake_records_fail():
        raise AiToEarnError("Upstream down", status_code=502)

    monkeypatch.setattr(main.client, "list_publish_records", fake_records_fail)
    monkeypatch.setattr(main, "publish_sync_last_run", 0.0)
    with TestClient(main.app) as tc:
        resp = tc.get("/api/drafts")
        assert resp.status_code == 200
        assert resp.json()["total"] == 1
