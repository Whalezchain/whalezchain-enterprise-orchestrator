"""Independent endpoint security and canonical asset registry checks."""
import hashlib
import json
import os
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from apps.whalezchain_orchestrator.asset_authority.assets import ASSET_REGISTRY
from apps.whalezchain_public_catalog import main

@pytest.fixture
def client(monkeypatch):
    monkeypatch.delenv("WHALEZCHAIN_CANONICAL_CATALOG_URL",raising=False)
    monkeypatch.delenv("WHALEZCHAIN_CATALOG_ENGINE_PORT",raising=False)
    from apps.whalezchain_orchestrator.main import assets
    monkeypatch.setattr(main,"_fetch_origin",assets)
    with TestClient(main.app) as client:
        yield client,monkeypatch

def test_engine_identity_contract(client):
    c,m=client
    r=c.get("/v1/assets")
    assert r.status_code==200,r.text
    d=r.json()
    assert d["schema"]=="whalezchain.public-native-assets.v1"
    assert [x["symbol"] for x in d["assets"]]==["WHZ","PTN","PRN"]
    for a in d["assets"]:
        assert a["canonical_asset_name"]==("Whalez Mint" if a["symbol"] == "WHZ" else ASSET_REGISTRY[a["symbol"]]["canonical_asset_name"])
        assert a["identity_status"]=="CANONICAL"
    assert d["mainnet_execution_enabled"] is False
    assert d["settlement_enabled"] is False
    assert d["custody_or_balance_claims"] is False
    assert len(d["identity_contract_sha256"])==64
    assert r.headers["Cache-Control"]=="no-store, max-age=0"

def test_no_financial_or_model_routes(client):
    c,m=client
    for path in ("/testnet/transfer","/mainnet/settlement","/api/ledger","/api/balances",
                 "/api/mint/prn","/founder/shell","/debug/state","/docs","/openapi.json"):
        assert c.get(path).status_code==404,(path,c.get(path).status_code)
    assert c.post("/v1/assets",json={"amount":1000}).status_code==405
    assert c.post("/testnet/transfer",json={}).status_code==404

def test_upstream_extra_token_and_user_data_rejected(client):
    c,m=client
    data={"status":"ok","assets":dict(ASSET_REGISTRY),"account_id":"private"}
    m.setattr(main,"_fetch_origin",lambda:data)
    assert c.get("/v1/assets").status_code==503

def test_upstream_unknown_asset_rejected(client):
    c,m=client
    data={"status":"ok","assets":{**ASSET_REGISTRY,"USD":{"canonical_asset_name":"USD","asset_role_class":"fiat"}}}
    m.setattr(main,"_fetch_origin",lambda:data)
    assert c.get("/v1/assets").status_code==503

def test_upstream_divergent_identity_fails_closed(client):
    c,m=client
    changed={k:dict(v) for k,v in ASSET_REGISTRY.items()}
    changed["WHZ"]["canonical_asset_name"]="Fake Exchange Coin"
    m.setattr(main,"_fetch_origin",lambda:{"status":"ok","assets":changed})
    assert c.get("/v1/assets").status_code==503

def test_env_rejects_nonloopback_origin(client):
    c,m=client
    m.undo()
    m.setenv("WHALEZCHAIN_CANONICAL_CATALOG_URL","https://attacker.example.invalid/")
    assert c.get("/v1/assets").status_code==503

def test_inaccessible_origin_is_unavailable_not_stale(client):
    c,m=client
    m.setattr(main,"_fetch_origin",lambda: (_ for _ in ()).throw(ValueError("upstream_down")))
    r=c.get("/v1/assets")
    assert r.status_code==503
    assert "canonical_asset_identity_unavailable" in r.text

def test_idempotent_public_read_no_side_effect(client):
    c,m=client
    before=hashlib.sha256(json.dumps(ASSET_REGISTRY,sort_keys=True).encode()).hexdigest()
    x=c.get("/v1/assets").json()
    y=c.get("/v1/assets").json()
    assert x["identity_contract_sha256"]==y["identity_contract_sha256"]
    assert before==hashlib.sha256(json.dumps(ASSET_REGISTRY,sort_keys=True).encode()).hexdigest()

def test_health_does_not_disclose_topology(client):
    c,m=client
    r=c.get("/health")
    assert r.status_code==200
    assert r.json()=={"ok":True}
    assert "8793" not in r.text

def test_phone_registry_matches_public_contract(client):
    c,m=client
    old={k:{a:b for a,b in v.items() if a!="identity_status"} for k,v in ASSET_REGISTRY.items()}
    old["WHZ"]["canonical_asset_name"]="Whalez Mint"
    m.setattr(main,"ASSET_REGISTRY",old)
    m.setattr(main,"_fetch_origin",lambda:{"status":"ok","assets":old})
    response=c.get("/v1/assets")
    assert response.headers["X-Asset-Contract"]=="identity-v1"
    assert response.json()["identity_contract_sha256"]=="1c6a75bc399fe4516f90dbe9125e0de9e263e21742cb0374ccb6b9c09e558bdc"
    old["WHZ"]["canonical_asset_name"]="Unexpected"
    assert c.get("/v1/assets").status_code==503

def test_no_other_loopback_service(monkeypatch):
    monkeypatch.setenv("WHALEZCHAIN_CATALOG_ENGINE_PORT","3011")
    with pytest.raises(ValueError):
        main._fetch_origin()
