"""Read-only execution reporting against a temporary SQLite database."""
from base64 import b64encode
from datetime import datetime, timezone

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import cloudspace, cloudspace_api
from app.db import connect


@pytest.fixture
def report(tmp_path, monkeypatch):
    path = tmp_path / "report.sqlite3"
    cloudspace.init_cloud_schema(path)
    monkeypatch.setattr(cloudspace_api, "_paths", lambda: (path, tmp_path))
    monkeypatch.setenv("OPS_CLOUD_USERNAME", "report-test")
    monkeypatch.setenv("OPS_CLOUD_PASSWORD", "fixture-only")
    app = FastAPI()
    app.include_router(cloudspace_api.router)
    client = TestClient(app, base_url="https://testserver")
    client.headers["Authorization"] = "Basic " + b64encode(b"report-test:fixture-only").decode()
    space = cloudspace.create_space(path, name="Synthetic reporting workspace")
    execution = cloudspace.create_execution(path, space_id=space["id"], script_id="tiktok-web-warmup", params={})
    with connect(path) as conn:
        conn.execute("UPDATE cloud_executions SET status='running', started_at=? WHERE id=?", (datetime.now(timezone.utc).isoformat(), execution["id"]))
    yield path, client, space["id"], execution["id"]
    client.close()


def record(path, execution_id, seq, *, liked=False, reason="not_confirmed", dwell=1000):
    cloudspace.record_execution_item(path, execution_id, {
        "seq": seq, "item_key": f"fixture-{seq}", "author": "Fixture author", "text": f"Fixture {seq}",
        "dwell_ms": dwell, "likeable": True, "liked": liked, "skipped_reason": reason,
    })


def responses(client, space_id, execution_id):
    url = f"/api/cloud-spaces/{space_id}/rpa/executions"
    listed = client.get(url)
    detailed = client.get(f"{url}/{execution_id}")
    assert listed.status_code == detailed.status_code == 200
    return listed.json()["items"][0], detailed.json()


def test_active_execution_reports_persisted_counts_in_list_and_detail(report):
    path, client, space_id, execution_id = report
    record(path, execution_id, 1, liked=True, dwell=2000)
    record(path, execution_id, 2, dwell=4000)
    listing, detail = responses(client, space_id, execution_id)
    observed = [(row["items_done"], row["likes_done"]) for row in (listing, detail)]
    assert observed == [(2, 1), (2, 1)]
    assert detail["stats"]["avg_dwell_ms"] == 3000
