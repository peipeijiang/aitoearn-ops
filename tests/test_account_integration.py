from dataclasses import replace

from fastapi.testclient import TestClient

import app.main as main
from app.aitoearn import AiToEarnClient


def test_two_account_mappings_reach_material_library_without_publishing(tmp_path, monkeypatch):
    upstream = AiToEarnClient(main.settings)
    async def request(method, path, **kwargs):
        assert (method, path) == ("GET", "/v2/channels/accounts")
        return {"list": [
            {"id": "local-a", "type": "tiktok", "uid": "platform-uid-a", "account": "alice", "relayAccountRef": "relay-a"},
            {"id": "local-b", "type": "tiktok", "uid": "platform-uid-b", "account": "bob", "relayAccountRef": "relay-b"},
        ]}
    monkeypatch.setattr(upstream, "_request", request)
    monkeypatch.setattr(main, "settings", replace(main.settings, data_dir=tmp_path))
    monkeypatch.setattr(main.client, "list_accounts", upstream.list_accounts)
    with TestClient(main.app) as client:
        items = client.get('/api/accounts').json()['items']
        assert [(x['id'], x['relayAccountRef']) for x in items] == [
            ('local-a', 'relay-a'), ('local-b', 'relay-b')]
        assert [x['uid'] for x in items] == ['platform-uid-a', 'platform-uid-b']
        page_script = client.get('/static/app.js').text
        assert 'escapeHTML(account.id)' in page_script
