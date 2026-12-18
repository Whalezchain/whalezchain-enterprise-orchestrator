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


@pytest.fixture
def bundle_data(tmp_path, monkeypatch):
    import base64
    from apps.whalezchain_orchestrator.mainnet.operational_genesis_preflight import (
        BUNDLE_SCOPE, OPERATIONAL_NETWORK, exact_consensus_review_payload,
        consensus_validator_signing_bytes,
    )
    founder = Ed25519PrivateKey.generate()
    keys = {f"validator-{i}": Ed25519PrivateKey.generate() for i in range(4)}
    roster = {k:v.public_key().public_bytes_raw().hex() for k,v in keys.items()}
    genesis = build_genesis(genesis_timestamp="2026-12-18T00:00:00Z", initial_state={},
        validators=[GenesisValidator(k,v) for k,v in roster.items()], authority_config={"mode":"production"})
    comet = {"app_hash":"", "app_state":{"whalez_genesis_hash":genesis.genesis_hash},
        "chain_id":OPERATIONAL_NETWORK,"genesis_time":genesis.genesis_timestamp,"initial_height":"1",
        "consensus_params":{"validator":{"pub_key_types":["ed25519"]}},
        "validators":[{"name":k,"power":"1","address":hashlib.sha256(bytes.fromhex(v)).hexdigest()[:40].upper(),
                       "pub_key":{"type":"tendermint/PubKeyEd25519","value":base64.b64encode(bytes.fromhex(v)).decode()}} for k,v in roster.items()]}
    rp = tmp_path/"roster.json"; rp.write_text(json.dumps(roster)); rp.chmod(0o600)
    monkeypatch.setenv("WHALEZCHAIN_OPERATIONAL_ROSTER_FILE", str(rp))
    pins = {"governance_sha256":"a"*64,"change_control_sha256":"b"*64,"genesis_registry_sha256":"c"*64}
    context = {"schema":TRUST_SCHEMA,"enrolled_key_id":"test-only-founder","enrolled_public_key_hex":founder.public_key().public_bytes_raw().hex(),"effective_root_pins":pins,"revoked_key_ids":[],"approved_chain_id":genesis.chain_id}
    f=tmp_path/"founder.json";f.write_text(json.dumps(context));f.chmod(0o600)
    monkeypatch.setenv("WHALEZCHAIN_APPROVAL_TRUST_CONTEXT_FILE",str(f));monkeypatch.setenv("WHALEZCHAIN_MAINNET_EXECUTION_ENABLED","false")
    exact=exact_consensus_review_payload(genesis,comet)
    body={"schema":"whalez.founder.approval.receipt.v1","approval_id":"test-bundle","approved_by":"FOUNDER","authority":"FOUNDER_CONSOLE","decision":"approved","scope":BUNDLE_SCOPE,"chain_id":genesis.chain_id,"target_sha256":exact["target_sha256"],"execution_payload_sha256":hashlib.sha256(canonical_json(exact)).hexdigest(),"root_pins":pins,"signer_key_id":context["enrolled_key_id"],"nonce_sha256":"d"*64,"issued_at":NOW-1,"expires_at":NOW+120}
    return dict(genesis=genesis,comet_genesis=comet,validator_signatures={k:v.sign(consensus_validator_signing_bytes(genesis,comet,k)).hex() for k,v in keys.items()},signed_receipt_json=json.dumps({**body,"signature_hex":founder.sign(signing_bytes(body)).hex()}),expected_approval_id="test-bundle",now=NOW)


def test_consensus_bundle_review_is_read_only(bundle_data,tmp_path):
    from apps.whalezchain_orchestrator.mainnet.operational_genesis_preflight import preflight_consensus_genesis
    before={p.name:p.read_bytes() for p in tmp_path.iterdir()}
    result=preflight_consensus_genesis(**bundle_data)
    assert result["validator_signatures_verified"]==4
    for k in ("genesis_written","mainnet_activation_authorized","financial_execution_authorized","independent_validator_hosts_verified","atomic_nonce_consumption_verified","production_consensus_finality_verified"):
        assert result[k] is False
    assert before=={p.name:p.read_bytes() for p in tmp_path.iterdir()}


@pytest.mark.parametrize("case",["network","native_hash","power","address","duplicate","height","param_tamper","missing_roster","loose_permissions","symlink","wrong_roster","missing_sig","expired","enabled"])
def test_consensus_bundle_fail_closed(bundle_data,tmp_path,monkeypatch,case):
    from apps.whalezchain_orchestrator.mainnet.operational_genesis_preflight import preflight_consensus_genesis
    c=bundle_data["comet_genesis"]
    if case=="network": c["chain_id"]="whalezchain-internal-devnet-20261123"
    elif case=="native_hash": c["app_state"]["whalez_genesis_hash"]="0"*64
    elif case=="power": c["validators"][0]["power"]="4"
    elif case=="address": c["validators"][0]["address"]="0"*40
    elif case=="duplicate": c["validators"][1]=c["validators"][0]
    elif case=="height": c["initial_height"]="2"
    elif case=="param_tamper": c["consensus_params"]["block"]={"max_bytes":"10"}
    elif case=="missing_roster": monkeypatch.delenv("WHALEZCHAIN_OPERATIONAL_ROSTER_FILE")
    elif case=="loose_permissions": (tmp_path/"roster.json").chmod(0o644)
    elif case=="symlink":
        alias=tmp_path/"alias";alias.symlink_to(tmp_path/"roster.json");monkeypatch.setenv("WHALEZCHAIN_OPERATIONAL_ROSTER_FILE",str(alias))
    elif case=="wrong_roster":
        path=tmp_path/"roster.json";r=json.loads(path.read_text());r[next(iter(r))]="a"*64;path.write_text(json.dumps(r))
    elif case=="missing_sig": bundle_data["validator_signatures"].pop(next(iter(bundle_data["validator_signatures"])))
    elif case=="expired": bundle_data["now"]=NOW+121
    else: monkeypatch.setenv("WHALEZCHAIN_MAINNET_EXECUTION_ENABLED","true")
    with pytest.raises(ValueError): preflight_consensus_genesis(**bundle_data)
