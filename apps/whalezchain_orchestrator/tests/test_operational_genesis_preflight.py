"""Offline synthetic signatures only; never generate operational keys/state."""
import hashlib
import json
from dataclasses import replace

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from apps.whalezchain_orchestrator.mainnet.genesis import build_genesis, GenesisValidator
from apps.whalezchain_orchestrator.mainnet.approval_provenance import canonical_json, signing_bytes
from apps.whalezchain_orchestrator.mainnet.approval_preflight import TRUST_SCHEMA
from apps.whalezchain_orchestrator.mainnet.operational_genesis_preflight import (
    SCOPE, OperationalGenesisError, exact_review_payload,
    validator_signing_bytes, preflight_operational_genesis,
)

NOW = 1797552000


@pytest.fixture
def request_data(tmp_path, monkeypatch):
    founder = Ed25519PrivateKey.generate()
    keys = {f"test-validator-{i}": Ed25519PrivateKey.generate() for i in range(4)}
    roster = {k: v.public_key().public_bytes_raw().hex() for k, v in keys.items()}
    genesis = build_genesis(
        genesis_timestamp="2026-12-18T00:00:00Z", initial_state={},
        validators=[GenesisValidator(k, v) for k, v in roster.items()],
        authority_config={"mode": "production"},
    )
    pins = {"governance_sha256": "a"*64, "change_control_sha256": "b"*64,
            "genesis_registry_sha256": "c"*64}
    context = {"schema": TRUST_SCHEMA, "enrolled_key_id": "synthetic-test-founder",
               "enrolled_public_key_hex": founder.public_key().public_bytes_raw().hex(),
               "effective_root_pins": pins, "revoked_key_ids": [],
               "approved_chain_id": genesis.chain_id}
    f = tmp_path/"test-context.json"
    f.write_text(json.dumps(context)); f.chmod(0o600)
    monkeypatch.setenv("WHALEZCHAIN_APPROVAL_TRUST_CONTEXT_FILE", str(f))
    monkeypatch.setenv("WHALEZCHAIN_MAINNET_EXECUTION_ENABLED", "false")
    body = {"schema": "whalez.founder.approval.receipt.v1", "approval_id": "test-review",
            "approved_by": "FOUNDER", "authority": "FOUNDER_CONSOLE", "decision": "approved",
            "scope": SCOPE, "chain_id": genesis.chain_id, "target_sha256": genesis.genesis_hash,
            "execution_payload_sha256": hashlib.sha256(canonical_json(exact_review_payload(genesis))).hexdigest(),
            "root_pins": pins, "signer_key_id": context["enrolled_key_id"], "nonce_sha256": "d"*64,
            "issued_at": NOW-1, "expires_at": NOW+120}
    return dict(genesis=genesis, trusted_validator_roster=roster,
        validator_signatures={k: v.sign(validator_signing_bytes(genesis,k)).hex() for k,v in keys.items()},
        signed_receipt_json=json.dumps({**body,"signature_hex":founder.sign(signing_bytes(body)).hex()}),
        expected_approval_id="test-review", now=NOW)


def test_preflight_never_activates_or_creates_state(request_data, tmp_path):
    before = {p.name:p.read_bytes() for p in tmp_path.iterdir()}
    r = preflight_operational_genesis(**request_data)
    assert r["validator_signatures_verified"] == 4
    assert r["approval_provenance_verified"]
    for k in ("genesis_written", "mainnet_activation_authorized", "financial_execution_authorized",
              "independent_validator_hosts_verified", "atomic_nonce_consumption_verified",
              "production_consensus_finality_verified"):
        assert r[k] is False
    assert before == {p.name:p.read_bytes() for p in tmp_path.iterdir()}


@pytest.mark.parametrize("case", ["missing_validator", "wrong_roster", "forged_signature",
                                   "expired", "wrong_approval", "missing_trust", "enabled_execution"])
def test_fail_closed(request_data, monkeypatch, case):
    if case == "missing_validator":
        request_data["validator_signatures"].pop(next(iter(request_data["validator_signatures"])))
    elif case == "wrong_roster":
        request_data["trusted_validator_roster"] = {}
    elif case == "forged_signature":
        request_data["validator_signatures"][next(iter(request_data["validator_signatures"]))] = "0"*128
    elif case == "expired":
        request_data["now"] = NOW+121
    elif case == "wrong_approval":
        request_data["expected_approval_id"] = "other"
    elif case == "missing_trust":
        monkeypatch.delenv("WHALEZCHAIN_APPROVAL_TRUST_CONTEXT_FILE")
    else:
        monkeypatch.setenv("WHALEZCHAIN_MAINNET_EXECUTION_ENABLED","true")
    with pytest.raises(ValueError):
        preflight_operational_genesis(**request_data)


@pytest.mark.parametrize("changes", [
    {"authority_config":{"mode":"test"}},
    {"authority_config":{"mode":"production","prn_issuance_policy":{"authorized_issuers":[],"max_supply":"1"}}},
    {"initial_state":{"synthetic":{"PTN":"1.00000000"}}},
])
def test_nonempty_or_synthetic_genesis_denied(request_data, changes):
    old = request_data["genesis"]
    inputs = dict(genesis_timestamp=old.genesis_timestamp, initial_state={}, validators=old.validator_config,
                  authority_config={"mode":"production"})
    inputs.update(changes)
    with pytest.raises(OperationalGenesisError):
        exact_review_payload(build_genesis(**inputs))


def test_single_validator_and_tampered_genesis_denied(request_data):
    g = request_data["genesis"]
    with pytest.raises(OperationalGenesisError):
        exact_review_payload(build_genesis(genesis_timestamp=g.genesis_timestamp,
            initial_state={},validators=g.validator_config[:1],authority_config={"mode":"production"}))
    with pytest.raises(ValueError):
        exact_review_payload(replace(g, genesis_hash="0"*64))
