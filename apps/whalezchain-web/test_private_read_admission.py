from __future__ import annotations

from fastapi.testclient import TestClient
import app as web

READ_KEY = "synthetic-inbound-identity-key-abcdefghijklmnopqrstuvwxyz"
OUTBOUND = "synthetic-outbound-core-service-key-abcdefghijklmnopqrstuvwxyz"


def test_private_reads_fail_closed_when_no_distinct_key(monkeypatch):
    monkeypatch.setattr(web, "READ_KEY", "")
    monkeypatch.setattr(web, "KEY", OUTBOUND)
    client = TestClient(web.app)
    for endpoint in ("/api/ledger", "/api/accounts", "/api/balances", "/api/trades", "/ui", "/"):
        assert client.get(endpoint).status_code == 503, endpoint


def test_private_reads_reject_wrong_or_missing_token(monkeypatch):
    monkeypatch.setattr(web, "READ_KEY", READ_KEY)
    monkeypatch.setattr(web, "KEY", OUTBOUND)
    client = TestClient(web.app)
    for endpoint in ("/api/ledger", "/api/accounts", "/api/balances", "/api/trades", "/ui", "/"):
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
