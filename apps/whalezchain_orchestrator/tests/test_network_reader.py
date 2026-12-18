"""Exercise the narrow reader against canonical replay and denied routes."""
import pytest
from fastapi.testclient import TestClient

from whalezchain_orchestrator.main import app as full_app
from whalezchain_orchestrator.mainnet.chain_store import MainnetChainStore
from whalezchain_orchestrator.network_reader import app
from whalezchain_orchestrator.tests.test_mainnet_chain_store_persistence import _genesis


TOKEN = "synthetic-network-read-only-credential"
EXEC = "synthetic-distinct-execution-credential"
HEADERS = {"X-WHALEZ-NETWORK-READ-TOKEN": TOKEN}
PATH = "/mainnet/network-status"


@pytest.fixture
def configured_reader(tmp_path, monkeypatch):
    store = MainnetChainStore(tmp_path / "chain")
    genesis = _genesis()
    store.initialize_genesis(genesis)
    monkeypatch.setenv("WHALEZCHAIN_MAINNET_STORE_PATH", str(store.root))
    monkeypatch.setenv("WHALEZCHAIN_NETWORK_GENESIS_SHA256", genesis.genesis_hash)
    monkeypatch.setenv("WHALEZCHAIN_NETWORK_GENESIS_MODE", "test")
    monkeypatch.setenv("WHALEZCHAIN_NETWORK_READ_TOKEN", TOKEN)
    monkeypatch.setenv("WHALEZ_CHAIN_INTERNAL_TOKEN", EXEC)
    return store


def test_reader_exact_route_inventory_and_public_metadata():
    assert {(route.path, frozenset(route.methods)) for route in app.routes} == {
        ("/health", frozenset({"GET"})),
        ("/assets", frozenset({"GET"})),
        (PATH, frozenset({"GET"})),
    }
    with TestClient(app) as client:
        assert client.get("/health").json()["financial_execution_authority"] is False
        assert client.get("/health").json()["surface"] == "private_network_read_only"
        assert client.get("/assets").status_code == 200


def test_reader_canonical_parity_and_no_state_writes(configured_reader):
    before = {p: p.read_bytes() for p in configured_reader.root.rglob("*") if p.is_file()}
    with TestClient(app) as client, TestClient(full_app) as canonical:
        response = client.get(PATH, headers=HEADERS)
        assert response.status_code == 200
        assert response.json() == canonical.get(PATH, headers=HEADERS).json()
        assert response.json()["synthetic_test_only"] is True
        assert response.json()["financial_execution_authority"] is False
        assert response.headers["cache-control"] == "private, no-store"
    assert before == {p: p.read_bytes() for p in configured_reader.root.rglob("*") if p.is_file()}


def test_reader_credential_and_pin_fail_closed(configured_reader, monkeypatch):
    with TestClient(app) as client:
        for headers in ({}, {"X-WHALEZ-NETWORK-READ-TOKEN": EXEC},
                        {"X-WHALEZ-CHAIN-TOKEN": EXEC}):
            response = client.get(PATH, headers=headers)
            assert response.status_code == 401
            assert response.headers["cache-control"] == "private, no-store"
        monkeypatch.setenv("WHALEZCHAIN_NETWORK_GENESIS_SHA256", "0" * 64)
        assert client.get(PATH, headers=HEADERS).status_code == 503
        monkeypatch.setenv("WHALEZ_CHAIN_INTERNAL_TOKEN", TOKEN)
        assert client.get(PATH, headers=HEADERS).status_code == 503


@pytest.mark.parametrize("method,path", [
    ("POST", "/testnet/transfer"),
    ("POST", "/mainnet/settlement/prepare"),
    ("POST", "/mainnet/settlement/approval-preflight"),
    ("POST", "/mainnet/settlement/finalize"),
    ("GET", "/debug/state"),
    ("GET", "/mainnet/settlement/account/test/settlement-bond"),
    ("GET", "/docs"),
    ("GET", "/redoc"),
    ("GET", "/openapi.json"),
    ("POST", PATH),
    ("PUT", PATH),
    ("DELETE", "/assets"),
    ("GET", PATH + "/"),
])
def test_reader_never_mounts_mutation_or_debug_routes(method, path):
    # Even an execution credential does not grant a route on this listener.
    with TestClient(app) as client:
        response = client.request(method, path, headers={
            **HEADERS, "X-WHALEZ-CHAIN-TOKEN": EXEC,
        }, follow_redirects=False)
        assert response.status_code in (404, 405)
