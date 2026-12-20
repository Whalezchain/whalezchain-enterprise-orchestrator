"""Live-catalog contract tests; canonical identities, never finance authority."""
from copy import deepcopy
from datetime import datetime, timezone, timedelta
import json

import pytest
from fastapi import HTTPException
import app as web


def contract():
    return {
        "schema": web.CATALOG_SCHEMA,
        "source": "canonical_whalezchain_registry",
        "network": "identity_only",
        "asset_count": 3,
        "identity_contract_sha256": web.CATALOG_SHA256,
        "price_claims": False,
        "custody_or_balance_claims": False,
        "mainnet_execution_enabled": False,
        "settlement_enabled": False,
        "read_verified_utc": datetime.now(timezone.utc).isoformat(),
        "assets": [
            {
                "symbol": symbol,
                "canonical_asset_name": web.CANONICAL_NAMES[symbol],
                "asset_role_class": role,
                "identity_status": "CANONICAL",
                "balance": 1_000_000,
            }
            for symbol, role in web.CANONICAL_ROLES.items()
        ],
    }


def mock_catalog(monkeypatch, payload, status=200):
    class Response:
        status_code = status
        def json(self):
            return payload
    class Client:
        def __init__(self, *args, **kwargs):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def get(self, url):
            assert url == web.CATALOG_URL
            return Response()
    monkeypatch.setattr(web.httpx, "Client", Client)


def test_canonical_catalog_returns_pinned_nonfinancial_identity(monkeypatch):
    mock_catalog(monkeypatch, contract())
    result = web.assets()
    assert result["status"] == "pinned_local_identity_read"
    assert result["identity_contract_sha256"] == web.CATALOG_SHA256
    assert set(result["assets"]) == {"WHZ", "PTN", "PRN"}
    assert result["mainnet_execution_enabled"] is False
    assert result["settlement_enabled"] is False
    assert result["independent_finality_certified"] is False
    assert all("balance" not in row for row in result["assets"].values())


@pytest.mark.parametrize("modifier", [
    lambda d: d.update(identity_contract_sha256="0"*64),
    lambda d: d.update(mainnet_execution_enabled=True),
    lambda d: d.update(custody_or_balance_claims=True),
    lambda d: d.update(asset_count=4),
    lambda d: d["assets"].append(dict(d["assets"][0])),
    lambda d: d["assets"][0].update(identity_status="UNKNOWN"),
    lambda d: d["assets"][0].update(asset_role_class="external_financial_asset"),
    lambda d: d.update(network="mainnet"),
    lambda d: d.update(read_verified_utc=(datetime.now(timezone.utc)-timedelta(hours=2)).isoformat()),
    lambda d: d.update(schema="untrusted"),
    lambda d: d["assets"][0].update(canonical_asset_name="Wrong product"),
])
def test_unverified_asset_contract_fails_closed(monkeypatch, modifier):
    body=contract()
    modifier(body)
    mock_catalog(monkeypatch, body)
    with pytest.raises(HTTPException) as error:
        web.assets()
    assert error.value.status_code == 503
    assert error.value.detail == {"code": "canonical_asset_identity_read_unverified"}


def test_catalog_http_failure_fails_closed(monkeypatch):
    mock_catalog(monkeypatch,contract(),status=403)
    with pytest.raises(HTTPException) as error:
        web.assets()
    assert error.value.status_code==503


def test_financial_execution_stays_disabled():
    for action in [lambda:web.trade({"amount":1}),lambda:web.mint_prn({"amount":1}),web.receipt]:
        reply=action()
        assert reply.status_code==503
        data=json.loads(reply.body)
        assert data["error"]=="mainnet_not_live"


def test_internal_whz_spelling_cannot_replace_published_v1_name(monkeypatch):
    body = contract()
    next(row for row in body["assets"] if row["symbol"] == "WHZ")["canonical_asset_name"] = "Whalez-Mint"
    mock_catalog(monkeypatch, body)
    with pytest.raises(HTTPException) as error:
        web.assets()
    assert error.value.status_code == 503


def test_directory_projects_only_verified_names(monkeypatch):
    from fastapi.testclient import TestClient
    client = TestClient(web.app)
    data = contract()
    mock_catalog(monkeypatch, data)
    result = client.get("/assets")
    assert result.status_code == 200
    assert result.headers["cache-control"] == "no-store"
    assert all(name in result.text for name in web.CANONICAL_NAMES.values())
    assert "1000000" not in result.text
    data["mainnet_execution_enabled"] = True
    assert client.get("/assets").status_code == 503
