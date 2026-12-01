from dataclasses import replace

from fastapi.testclient import TestClient

import app.main as main


def test_authorization_task_is_visible_after_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "settings", replace(main.settings, data_dir=tmp_path))
    with TestClient(main.app) as client:
        created = client.post("/api/authorization-tasks", json={"note": "工作账号", "expected_username": "alice"})
        assert created.status_code == 201
        task = created.json()["item"]
        assert task["status"] == "pending"
        assert task["expected_username"] == "alice"
    with TestClient(main.app) as client:
        assert client.get("/api/authorization-tasks").json()["items"] == [task]
        assert client.get(f"/api/authorization-tasks/{task['id']}").json()["item"] == task
        assert client.get("/api/authorization-tasks/missing").status_code == 404


def test_workbench_offers_task_creation_and_explains_unavailable_authorization(tmp_path, monkeypatch):
    monkeypatch.setattr(main, "settings", replace(main.settings, data_dir=tmp_path))
    with TestClient(main.app) as client:
        page = client.get("/")
        assert page.status_code == 200
        assert 'id="authorization-form"' in page.text
        assert 'id="authorization-tasks"' in page.text
        assert "暂不可发起授权" in page.text
