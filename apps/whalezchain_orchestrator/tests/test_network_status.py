"""Private network metadata acceptance against an actual isolated ChainStore."""
from fastapi.testclient import TestClient

from whalezchain_orchestrator.main import app
from whalezchain_orchestrator.mainnet.chain_store import MainnetChainStore
from whalezchain_orchestrator.tests.test_mainnet_chain_store_persistence import _genesis

TOKEN = "synthetic-network-read-only-credential"
HEADERS = {"X-WHALEZ-NETWORK-READ-TOKEN": TOKEN}


def test_network_status_requires_independent_scope_and_genesis(tmp_path, monkeypatch):
    store = MainnetChainStore(tmp_path / "chain")
    genesis = _genesis()
    store.initialize_genesis(genesis)
    monkeypatch.setenv("WHALEZCHAIN_MAINNET_STORE_PATH", str(store.root))
    monkeypatch.setenv("WHALEZCHAIN_NETWORK_GENESIS_SHA256", genesis.genesis_hash)
    monkeypatch.setenv("WHALEZCHAIN_NETWORK_READ_TOKEN", TOKEN)
    monkeypatch.setenv("WHALEZCHAIN_NETWORK_GENESIS_MODE", "test")
    monkeypatch.setenv("WHALEZ_CHAIN_INTERNAL_TOKEN", "synthetic-separate-execution-credential")
    client = TestClient(app)
    assert client.get("/mainnet/network-status").status_code == 401
    assert client.get("/mainnet/network-status", headers=HEADERS).status_code == 200
    before = {p: p.read_bytes() for p in store.root.rglob("*.json")}
    data = client.get("/mainnet/network-status", headers=HEADERS).json()
    assert data["height"] == -1 and data["blocks_checked"] == 0
    assert data["genesis_hash"] == genesis.genesis_hash
    assert data["genesis_authority_mode"] == "test"
    assert data["synthetic_test_only"] is True
    monkeypatch.setenv("WHALEZCHAIN_NETWORK_GENESIS_MODE", "production")
    assert client.get("/mainnet/network-status", headers=HEADERS).status_code == 503
    monkeypatch.delenv("WHALEZCHAIN_NETWORK_GENESIS_MODE")
    assert client.get("/mainnet/network-status", headers=HEADERS).status_code == 503
    monkeypatch.setenv("WHALEZCHAIN_NETWORK_GENESIS_MODE", "test")
    assert data["local_replay_verified"] is True
    assert data["independent_consensus_finality_verified"] is False
    assert data["financial_execution_authority"] is False
    assert "state" not in data and "balances" not in data
    assert before == {p: p.read_bytes() for p in store.root.rglob("*.json")}
    monkeypatch.setenv("WHALEZCHAIN_NETWORK_GENESIS_SHA256", "0" * 64)
    assert client.get("/mainnet/network-status", headers=HEADERS).status_code == 503
    monkeypatch.setenv("WHALEZCHAIN_NETWORK_GENESIS_SHA256", genesis.genesis_hash)
    monkeypatch.setenv("WHALEZ_CHAIN_INTERNAL_TOKEN", TOKEN)
    assert client.get("/mainnet/network-status", headers=HEADERS).status_code == 503


def test_network_status_does_not_create_missing_store(tmp_path, monkeypatch):
    target = tmp_path / "missing"
    monkeypatch.setenv("WHALEZCHAIN_MAINNET_STORE_PATH", str(target))
    monkeypatch.setenv("WHALEZCHAIN_NETWORK_GENESIS_SHA256", "a" * 64)
    monkeypatch.setenv("WHALEZCHAIN_NETWORK_READ_TOKEN", TOKEN)
    monkeypatch.setenv("WHALEZCHAIN_NETWORK_GENESIS_MODE", "test")
    monkeypatch.delenv("WHALEZ_CHAIN_INTERNAL_TOKEN", raising=False)
    assert TestClient(app).get("/mainnet/network-status", headers=HEADERS).status_code == 503
    assert not target.exists()
