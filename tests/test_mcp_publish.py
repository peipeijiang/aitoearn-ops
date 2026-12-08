from __future__ import annotations

import json
import sys
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "mcp_publish.py"
DRAFT_ID = "a" * 32
FLOW_ID = "ops-aaaaaaaaaa-fake"
VIDEO = b"fixture video bytes"
ACCOUNT_ID = "tiktok-test"


@contextmanager
def mock_ops(*, publish_status: int = 200):
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def send_json(self, status, value):
            body = json.dumps(value).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

        def do_GET(self):
            requests.append(("GET", self.path, b""))
            if self.path == "/ops/api/accounts":
                self.send_json(200, {"items": [{
                    "id": ACCOUNT_ID, "type": "tiktok", "account": "example", "nickname": "例子",
                    "status": 1, "relayAccountRef": "not returned by the MCP tool",
                }]})
            elif self.path == f"/ops/api/drafts/{DRAFT_ID}":
                self.send_json(200, {
                    "id": DRAFT_ID, "status": "published", "publish_flow_id": FLOW_ID,
                    "publish_account_ids": [ACCOUNT_ID], "work_link": "https://www.tiktok.com/@example/video/1",
                })
            else:
                self.send_json(404, {"detail": "missing route"})

        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            requests.append(("POST", self.path, body))
            if self.path == "/ops/api/drafts":
                self.send_json(201, {"item": {"id": DRAFT_ID, "title": "video", "status": "draft"}})
            elif self.path == f"/ops/api/drafts/{DRAFT_ID}/ai":
                self.send_json(200, {"title": "Generated title", "body": "Generated caption", "tags": ["#test"]})
            elif self.path == f"/ops/api/drafts/{DRAFT_ID}/publish":
                if publish_status != 200:
                    self.send_json(publish_status, {"detail": "simulated publishing response"})
                else:
                    self.send_json(200, {
                        "item": {"id": DRAFT_ID, "status": "queued", "publish_flow_id": FLOW_ID,
                                 "publish_account_ids": [ACCOUNT_ID]},
                        "flow": {"flowId": FLOW_ID, "tasks": []},
                    })
            else:
                self.send_json(404, {"detail": "missing route"})

        def do_PATCH(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            requests.append(("PATCH", self.path, body))
            self.send_json(200, {"id": DRAFT_ID, **json.loads(body)})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/ops", requests
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def exercise(base_url, action):
    async def run():
        params = StdioServerParameters(
            command=sys.executable,
            args=[str(SCRIPT)],
            env={"AITOEARN_OPS_BASE_URL": base_url},
        )
        with anyio.fail_after(15):
            async with stdio_client(params) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    return await action(session)

    return anyio.run(run)


def test_publish_local_video_with_ai_then_read_status_over_stdio(tmp_path):
    video = tmp_path / "Mi cámara.mp4"
    video.write_bytes(VIDEO)

    async def call(session):
        tools = {tool.name: tool for tool in (await session.list_tools()).tools}
        assert tools["list_video_publish_accounts"].annotations.readOnlyHint
        assert tools["get_video_publish_status"].annotations.readOnlyHint
        assert not tools["publish_local_video"].annotations.readOnlyHint
        accounts = await session.call_tool("list_video_publish_accounts", {})
        assert not accounts.isError, accounts
        assert accounts.structuredContent["result"] == [
            {"id": ACCOUNT_ID, "handle": "example", "nickname": "例子", "status": 1}
        ]

        submitted = await session.call_tool("publish_local_video", {
            "local_path": str(video), "account_ids": [ACCOUNT_ID], "generate_copy": True,
            "publish_at": "2099-05-02T18:00:00-06:00",
        })
        assert not submitted.isError, submitted
        assert submitted.structuredContent["draft_id"] == DRAFT_ID
        assert submitted.structuredContent["flow_id"] == FLOW_ID
        assert submitted.structuredContent["status"] == "queued"
        assert submitted.structuredContent["work_link"] is None

        status = await session.call_tool("get_video_publish_status", {"draft_id": DRAFT_ID})
        assert not status.isError, status
        assert status.structuredContent["status"] == "published"
        assert status.structuredContent["work_link"] == "https://www.tiktok.com/@example/video/1"

    with mock_ops() as (base_url, requests):
        exercise(base_url, call)

    upload = next(body for method, path, body in requests if method == "POST" and path == "/ops/api/drafts")
    assert VIDEO in upload
    ai = [json.loads(body) for _, path, body in requests if path.endswith("/ai")]
    assert len(ai) == 1
    assert ai[0]["locale"] == "es-MX"
    publishes = [json.loads(body) for method, path, body in requests if method == "POST" and path.endswith("/publish")]
    assert publishes == [{
        "account_ids": [ACCOUNT_ID], "privacy": "SELF_ONLY", "publish_at": "2099-05-02T18:00:00-06:00"
    }]


def test_publish_response_is_unknown_on_502_without_resubmitting(tmp_path):
    video = tmp_path / "video.mp4"
    video.write_bytes(VIDEO)

    async def call(session):
        result = await session.call_tool("publish_local_video", {"local_path": str(video), "account_ids": [ACCOUNT_ID]})
        assert not result.isError, result
        assert result.structuredContent["draft_id"] == DRAFT_ID
        assert result.structuredContent["status"] == "unknown"
        assert "get_video_publish_status" in result.structuredContent["message"]

    with mock_ops(publish_status=502) as (base_url, requests):
        exercise(base_url, call)

    assert sum(path.endswith("/publish") for _, path, _ in requests) == 1


def test_rejects_missing_accounts_and_nonvideo_before_http(tmp_path):
    file = tmp_path / "document.txt"
    file.write_text("not for upload")

    async def call(session):
        for args in ({"local_path": str(file)}, {"local_path": str(file), "account_ids": [ACCOUNT_ID]}):
            invalid = await session.call_tool("publish_local_video", args)
            assert invalid.isError, invalid

    with mock_ops() as (base_url, requests):
        exercise(base_url, call)

    assert requests == []


def test_refuses_to_contact_an_implicit_deployment():
    async def call(session):
        result = await session.call_tool("list_video_publish_accounts", {})
        assert result.isError
        assert "AITOEARN_OPS_BASE_URL" in result.content[0].text

    exercise("", call)
