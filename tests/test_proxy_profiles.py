from dataclasses import replace
from pathlib import Path

import yaml
from fastapi.testclient import TestClient

import app.main as main
import app.proxy_profiles as pp


def establish_session(client: TestClient) -> None:
    response = client.post('/api/authorization-session', json={})
    assert response.status_code == 200
    client.headers['Cookie'] = f"{main.OPERATOR_COOKIE}={response.cookies[main.OPERATOR_COOKIE]}"


SAMPLE_SUB_YAML = """
mode: rule
proxies:
  - { name: "日本-1", type: ss, server: 1.1.1.1, port: 443, cipher: aes-128-gcm, password: "sub-node-secret" }
  - { name: "新加坡-1", type: ss, server: 2.2.2.2, port: 443, cipher: aes-128-gcm, password: "sub-node-secret-2" }
proxy-groups:
  - { name: "三毛机场", type: select, proxies: ["新加坡-1", "日本-1"] }
rules:
  - "DOMAIN-SUFFIX,tiktok.com,三毛机场"
  - "MATCH,三毛机场"
""".strip()

SAMPLE_OLD_CONFIG = """
mixed-port: 7890
authentication:
  - ops:SuperSecretProxyAuth123
proxy-providers:
  sub_sg:
    type: http
    url: https://sub.example.com/subscribe?token=VerySecretSubToken999
    path: ./subscription.yaml
proxy-groups:
  - name: TikTok
    type: select
    use: [sub_sg]
rules:
  - DOMAIN-SUFFIX,tiktok.com,TikTok
  - MATCH,DIRECT
""".strip()


def test_bootstrap_and_profile_lifecycle_preserves_auth_and_masks_secrets(tmp_path, monkeypatch):
    proxy_dir = tmp_path / "proxy"
    proxy_dir.mkdir()
    (proxy_dir / "subscription.yaml").write_text(SAMPLE_SUB_YAML, encoding="utf-8")
    (proxy_dir / "config.yaml").write_text(SAMPLE_OLD_CONFIG, encoding="utf-8")

    reloads = []
    async def fake_reload():
        reloads.append(1)

    async def fake_fetch_group():
        return {"group_name": "节点选择", "now": "新加坡-1", "all": ["新加坡-1", "日本-1"], "delays": {"新加坡-1": 210}, "group_now": {}}

    async def fake_fetch_sub(url: str) -> str:
        return SAMPLE_SUB_YAML.replace("日本-1", "美国-新节点")

    monkeypatch.setattr(main, "settings", replace(main.settings, data_dir=tmp_path, proxy_config_dir=proxy_dir, public_base_url="http://testserver", viewer_allow_insecure_test=True))
    monkeypatch.setattr(main, "_reload_proxy_controller", fake_reload)
    monkeypatch.setattr(main, "_fetch_proxy_controller_group", fake_fetch_group)
    monkeypatch.setattr(pp, "fetch_subscription_yaml", fake_fetch_sub)

    with TestClient(main.app, headers={"Origin": "http://testserver"}) as client:
        # Public list must not expose subscription token or proxy auth password
        listing = client.get("/api/proxy-profiles")
        assert listing.status_code == 200
        assert "VerySecretSubToken999" not in listing.text
        assert "SuperSecretProxyAuth123" not in listing.text
        items = listing.json()["items"]
        ids = {p["id"] for p in items}
        assert {"sub-clash-full", "sub-all-proxy", "tiktok-rule-only"}.issubset(ids)

        # Mutations require operator session
        assert client.post("/api/proxy-profiles/sub-all-proxy/activate", json={}).status_code == 403
        establish_session(client)

        # Activate "all-proxy" profile -> writes config.yaml with preserved auth + external-ui + hot reload
        act = client.post("/api/proxy-profiles/sub-all-proxy/activate", json={})
        assert act.status_code == 200
        raw = client.post("/api/proxy-profiles/sub-all-proxy/raw", json={})
        assert raw.status_code == 200
        assert "新加坡-1" in raw.json()["yaml"]
        assert len(reloads) == 1
        rendered = yaml.safe_load((proxy_dir / "config.yaml").read_text(encoding="utf-8"))
        assert "external-ui" not in rendered
        assert rendered["external-controller"] == "0.0.0.0:9090"
        assert rendered["authentication"] == ["ops:SuperSecretProxyAuth123"]
        assert rendered["proxy-groups"][0]["name"] == "节点选择"
        assert rendered["proxy-groups"][0]["proxies"][0] == "新加坡-1"
        assert rendered["rules"][-1] == "MATCH,节点选择"

        # Sync active subscription updates nodes & triggers hot reload
        synced = client.post("/api/proxy-profiles/sub-all-proxy/sync", json={})
        assert synced.status_code == 200
        assert len(reloads) == 2
        rendered2 = yaml.safe_load((proxy_dir / "config.yaml").read_text(encoding="utf-8"))
        assert "美国-新节点" in rendered2["proxy-groups"][0]["proxies"]

        # Upload custom YAML profile & delete it
        custom_yaml = """
proxies:
  - { name: "自建节点-SG", type: ss, server: 3.3.3.3, port: 443, cipher: aes-128-gcm, password: "p" }
proxy-groups:
  - { name: "自定义组", type: select, proxies: ["自建节点-SG"] }
rules:
  - "MATCH,自定义组"
tun:
  enable: true
""".strip()
        created = client.post("/api/proxy-profiles/yaml", json={"name": "我的自定义YAML", "yaml": custom_yaml, "activate": True})
        assert created.status_code == 201
        new_id = created.json()["item"]["id"]
        rendered3 = yaml.safe_load((proxy_dir / "config.yaml").read_text(encoding="utf-8"))
        assert "tun" not in rendered3
        assert rendered3["authentication"] == ["ops:SuperSecretProxyAuth123"]

        # Cannot delete currently active profile
        assert client.delete(f"/api/proxy-profiles/{new_id}").status_code == 409
        # Switch back, then delete
        assert client.post("/api/proxy-profiles/sub-clash-full/activate", json={}).status_code == 200
        assert client.delete(f"/api/proxy-profiles/{new_id}").status_code == 200


def test_dynamic_selector_group_picker_handles_arbitrary_yaml_group_names():
    proxies = {
        "GLOBAL": {"type": "Selector", "all": ["DIRECT", "三毛机场"]},
        "DIRECT": {"type": "Direct"},
        "三毛机场": {"type": "Selector", "now": "新加坡-1", "all": ["新加坡-1", "日本-1"]},
        "♻️ 自动选择": {"type": "URLTest", "all": ["新加坡-1", "日本-1"]},
    }
    picked = main._pick_primary_selector_group(proxies)
    assert picked is not None
    assert picked[0] == "三毛机场"


def test_switching_profile_keeps_cloud_listeners_and_their_proxy_chain(tmp_path, monkeypatch):
    proxy_dir = tmp_path / "proxy"
    proxy_dir.mkdir()
    (proxy_dir / "subscription.yaml").write_text(SAMPLE_SUB_YAML, encoding="utf-8")
    (proxy_dir / "config.yaml").write_text(
        """
mixed-port: 7890
proxies:
  - { name: "SG-Relay", type: ss, server: relay.example.com, port: 13787, cipher: aes-256-gcm, password: "relay-secret" }
  - { name: "SG-Resi-3", type: http, server: 203.166.135.206, port: 443, username: u, password: "resi-secret", dialer-proxy: "SG-Relay" }
proxy-groups:
  - { name: "节点选择", type: select, proxies: ["SG-Resi-3"] }
rules:
  - "MATCH,节点选择"
listeners:
  - { name: "cloud-sg-3", type: http, listen: 0.0.0.0, port: 7903, proxy: "SG-Resi-3" }
""".strip(),
        encoding="utf-8",
    )

    async def fake_fetch_sub(url: str) -> str:
        return SAMPLE_SUB_YAML

    monkeypatch.setattr(pp, "fetch_subscription_yaml", fake_fetch_sub)
    pp.ensure_bootstrapped(proxy_dir)
    pp.render_runtime_config(proxy_dir, "sub-all-proxy")
    rendered = yaml.safe_load((proxy_dir / "config.yaml").read_text(encoding="utf-8"))
    listeners = rendered.get("listeners") or []
    assert [(l["name"], l["port"], l["proxy"]) for l in listeners] == [("cloud-sg-3", 7903, "SG-Resi-3")]
    names = {p["name"] for p in rendered.get("proxies") or []}
    # the listener's exit and the relay it dials through both survive the switch
    assert {"SG-Resi-3", "SG-Relay"}.issubset(names)
    assert "新加坡-1" in names
    assert (proxy_dir / "cloud_routes.yaml").is_file()

    # Even a config that lost its listeners (e.g. hand-edited profile render)
    # gets them back from the snapshot on the next switch.
    rendered.pop("listeners", None)
    (proxy_dir / "config.yaml").write_text(yaml.safe_dump(rendered, sort_keys=False), encoding="utf-8")
    pp.render_runtime_config(proxy_dir, "sub-clash-full")
    again = yaml.safe_load((proxy_dir / "config.yaml").read_text(encoding="utf-8"))
    assert [(l["name"], l["port"], l["proxy"]) for l in (again.get("listeners") or [])] == [("cloud-sg-3", 7903, "SG-Resi-3")]
