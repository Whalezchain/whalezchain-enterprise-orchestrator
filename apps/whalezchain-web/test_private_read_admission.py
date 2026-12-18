from __future__ import annotations

from fastapi.testclient import TestClient
import app as web

READ_KEY = "synthetic-inbound-identity-key-abcdefghijklmnopqrstuvwxyz"
OUTBOUND = "synthetic-outbound-core-service-key-abcdefghijklmnopqrstuvwxyz"


def test_private_reads_fail_closed_when_no_distinct_key(monkeypatch):
    monkeypatch.setattr(web, "READ_KEY", "")
    monkeypatch.setattr(web, "KEY", OUTBOUND)
    client = TestClient(web.app)
    for endpoint in ("/api/network", "/api/ledger", "/api/accounts", "/api/balances", "/api/trades", "/ui", "/"):
        assert client.get(endpoint).status_code == 503, endpoint


def test_private_reads_reject_wrong_or_missing_token(monkeypatch):
    monkeypatch.setattr(web, "READ_KEY", READ_KEY)
    monkeypatch.setattr(web, "KEY", OUTBOUND)
    client = TestClient(web.app)
    for endpoint in ("/api/network", "/api/ledger", "/api/accounts", "/api/balances", "/api/trades", "/ui", "/"):
        assert client.get(endpoint).status_code == 401, endpoint
        assert client.get(endpoint, headers={"X-WHALEZ-CHAIN-TOKEN": "wrong"}).status_code == 401


def test_inbound_token_must_not_equal_outbound_core_key(monkeypatch):
    monkeypatch.setattr(web, "READ_KEY", OUTBOUND)
    monkeypatch.setattr(web, "KEY", OUTBOUND)
    client = TestClient(web.app)
    assert client.get("/api/ledger", headers={"X-WHALEZ-CHAIN-TOKEN": OUTBOUND}).status_code == 503


def test_authenticated_historical_read_does_not_activate_mainnet(monkeypatch):
    monkeypatch.setattr(web, "READ_KEY", READ_KEY)
    monkeypatch.setattr(web, "KEY", OUTBOUND)
    invoked = []
    def fake(task):
        invoked.append(task)
        return {"status": "success", "result": {
            "execution": {"execution_result": {
                "execution_class": "historical_local_read_only", "mainnet_live": False,
                "canonical_receipt_verified": False,
            }, "read_receipt": {
                "kind": "wsp.private_read_observation",
                "canonical_receipt_verified": False,
            }}
        }}
    monkeypatch.setattr(web, "call_bridge", fake)
    client = TestClient(web.app)
    response = client.get("/api/ledger", headers={"X-WHALEZ-CHAIN-TOKEN": READ_KEY})
    assert response.status_code == 200
    assert response.json()["result"]["execution"]["read_receipt"]["canonical_receipt_verified"] is False
    assert invoked == ["whalezchain.web:ledger_summary"]


def test_historical_trade_history_redacts_raw_records(monkeypatch, tmp_path):
    monkeypatch.setattr(web, "READ_KEY", READ_KEY)
    monkeypatch.setattr(web, "KEY", OUTBOUND)
    path = tmp_path / "trades.jsonl"
    path.write_text('{"account":"PRIVATE-ONE","amount":100}\n{"account":"PRIVATE-TWO","amount":200}\n')
    monkeypatch.setattr(web, "LEDGER_PATH", path)
    client = TestClient(web.app)
    response = client.get("/api/trades", headers={"X-WHALEZ-CHAIN-TOKEN": READ_KEY})
    assert response.status_code == 200
    assert response.json()["count"] == 2
    assert response.json()["trades"] == []
    assert "PRIVATE-ONE" not in response.text and "PRIVATE-TWO" not in response.text
    assert path.exists()


def test_browser_ui_disabled_even_with_private_header(monkeypatch):
    monkeypatch.setattr(web, "READ_KEY", READ_KEY)
    monkeypatch.setattr(web, "KEY", OUTBOUND)
    client = TestClient(web.app)
    response = client.get("/ui", headers={"X-WHALEZ-CHAIN-TOKEN": READ_KEY})
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "private_browser_session_not_integrated"


def test_canonical_network_read_never_falls_back_to_core(monkeypatch):
    monkeypatch.setattr(web, "KEY", OUTBOUND)
    monkeypatch.setattr(web, "READ_KEY", READ_KEY)
    monkeypatch.setattr(web, "ORCH", "http://127.0.0.1:8793")
    monkeypatch.delenv("WHALEZCHAIN_NETWORK_READ_TOKEN", raising=False)
    monkeypatch.setattr(web, "call_bridge", lambda _: (_ for _ in ()).throw(AssertionError("legacy bridge invoked")))
    client = TestClient(web.app)
    for endpoint in ("/", "/api/network"):
        assert client.get(endpoint, headers={"X-WHALEZ-CHAIN-TOKEN": READ_KEY}).status_code == 503


def test_canonical_network_read_validates_genesis_and_strips_private_fields(monkeypatch):
    monkeypatch.setattr(web, "KEY", OUTBOUND)
    monkeypatch.setattr(web, "READ_KEY", READ_KEY)
    monkeypatch.setattr(web, "ORCH", "http://127.0.0.1:8793")
    credential = "synthetic-network-read-credential-abcdefghijklmnopqrstuvwxyz"
    pinned = "a" * 64
    monkeypatch.setenv("WHALEZCHAIN_NETWORK_READ_TOKEN", credential)
    monkeypatch.setenv("WHALEZCHAIN_NETWORK_GENESIS_SHA256", pinned)
    monkeypatch.setenv("WHALEZCHAIN_NETWORK_GENESIS_MODE", "test")
    result = {
        "schema": "whalezchain.private.network-status.v1",
        "chain_id": "whalezchain-mainnet-v1", "genesis_hash": pinned,
        "height": -1, "block_hash": "", "blocks_checked": 0,
        "genesis_authority_mode": "test", "synthetic_test_only": True,
        "local_replay_verified": True, "independent_consensus_finality_verified": False,
        "production_mainnet_certified": False, "financial_execution_authority": False,
        "state": {"private": "not for web"},
    }
    class Response:
        status_code = 200
        def json(self): return result
    class Client:
        def __init__(self, *args, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def get(self, url, headers):
            assert url.endswith("/mainnet/network-status")
            assert headers == {"X-WHALEZ-NETWORK-READ-TOKEN": credential}
            return Response()
    monkeypatch.setattr(web.httpx, "Client", Client)
    client = TestClient(web.app)
    headers = {"X-WHALEZ-CHAIN-TOKEN": READ_KEY}
    response = client.get("/api/network", headers=headers)
    assert response.status_code == 200
    assert response.json()["local_replay_verified"] is True
    assert response.json()["synthetic_test_only"] is True
    monkeypatch.setenv("WHALEZCHAIN_NETWORK_GENESIS_MODE", "production")
    assert client.get("/api/network", headers=headers).status_code == 503
    monkeypatch.setenv("WHALEZCHAIN_NETWORK_GENESIS_MODE", "test")
    result["synthetic_test_only"] = False
    assert client.get("/api/network", headers=headers).status_code == 503
    result["synthetic_test_only"] = True
    assert "state" not in response.json()
    result["genesis_hash"] = "b" * 64
    assert client.get("/api/network", headers=headers).status_code == 503
    result["genesis_hash"] = pinned
    result["independent_consensus_finality_verified"] = True
    assert client.get("/api/network", headers=headers).status_code == 503
