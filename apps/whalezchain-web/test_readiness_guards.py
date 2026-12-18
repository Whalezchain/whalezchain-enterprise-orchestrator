import json

import pytest
from fastapi import HTTPException

import app as web


def test_core_bridge_requires_explicit_service_credential(monkeypatch):
    monkeypatch.setattr(web, "KEY", "")

    with pytest.raises(HTTPException) as raised:
        web.call_bridge("whalezchain.web:ledger_summary")

    assert raised.value.status_code == 503
    assert raised.value.detail == {"code": "core_bridge_not_configured"}


def test_core_bridge_does_not_accept_caller_actor_and_surfaces_governance_denial(monkeypatch):
    captured = {}
    monkeypatch.setattr(web, "KEY", "synthetic-test-only-credential-abcdefghijklmnopqrstuvwxyz")

    class FakeResponse:
        status_code = 200

        @staticmethod
        def json():
            return {
                "status": "error",
                "result": {"error": "governance_denied"},
                "request_id": "test-correlation",
            }

    class FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        @staticmethod
        def post(url, *, headers, json):
            captured["url"] = url
            captured["headers"] = headers
            captured["body"] = json
            return FakeResponse()

    monkeypatch.setattr(web.httpx, "Client", FakeClient)

    with pytest.raises(HTTPException) as raised:
        web.call_bridge("whalezchain.web:ledger_summary")

    assert "actor" not in captured["body"]
    assert captured["body"]["task"] == "whalezchain.web:ledger_summary"
    assert raised.value.status_code == 502
    assert raised.value.detail["code"] == "core_task_not_authorized_or_failed"
    assert raised.value.detail["reason"] == "governance_denied"


def test_health_does_not_claim_bridge_or_mainnet_readiness(monkeypatch, tmp_path):
    history = tmp_path / "trades.jsonl"
    history.write_text('{"type":"trade"}\n{"type":"mint_prn"}\n', encoding="utf-8")
    monkeypatch.setattr(web, "LEDGER_PATH", history)
    monkeypatch.setattr(web, "KEY", "")

    result = web.h()

    assert result["status"] == "degraded"
    assert result["bridge"] == "unconfigured"
    assert "historical_local_records" not in result
    assert result["execution_class"] == "historical_local_only"
    assert result["mainnet_live"] is False
    assert result["canonical_receipts_available"] is False


def test_local_trade_history_is_not_represented_as_canonical_execution(monkeypatch, tmp_path):
    history = tmp_path / "trades.jsonl"
    history.write_text(
        json.dumps({"type": "trade", "status": "executed", "trade_id": "PTN-TEST"}) + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(web, "LEDGER_PATH", history)

    result = web.list_trades()

    assert result["execution_class"] == "historical_local_only"
    assert result["mainnet_live"] is False
    assert result["count"] == 1
    assert result["trades"] == []
    assert result["details_available"] is False
    assert result["canonical_receipts_available"] is False
    assert "PTN-TEST" not in json.dumps(result)


def test_unavailable_receipt_returns_service_unavailable():
    response = web.receipt()

    assert response.status_code == 503
    assert json.loads(response.body)["error"] == "mainnet_not_live"


def test_cors_origins_are_explicit_and_non_wildcard():
    assert web.ALLOWED_ORIGINS
    assert "*" not in web.ALLOWED_ORIGINS


def test_bridge_rejects_development_key(monkeypatch):
    monkeypatch.setattr(web, "KEY", "dev-local-key")
    with pytest.raises(HTTPException) as raised:
        web.call_bridge("whalezchain.web:ledger_summary")
    assert raised.value.status_code == 503


def test_bridge_rejects_non_read_task(monkeypatch):
    monkeypatch.setattr(web, "KEY", "synthetic-test-only-credential-abcdefghijklmnopqrstuvwxyz")
    with pytest.raises(HTTPException) as raised:
        web.call_bridge("whalezchain.web:trade")
    assert raised.value.status_code == 403


def test_bridge_rejects_success_without_read_receipt(monkeypatch):
    monkeypatch.setattr(web, "KEY", "synthetic-test-only-credential-abcdefghijklmnopqrstuvwxyz")

    class Response:
        status_code = 200
        def json(self):
            return {"status": "success", "result": {"execution": {"ledger_commit": "unverified"}}}

    class Client:
        def __init__(self, *args, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *args): return False
        def post(self, *args, **kwargs): return Response()

    monkeypatch.setattr(web.httpx, "Client", Client)
    with pytest.raises(HTTPException) as raised:
        web.call_bridge("whalezchain.web:ledger_summary")
    assert raised.value.status_code == 502
    assert raised.value.detail["code"] == "core_bridge_invalid_read_contract"
