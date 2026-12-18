"""Offline, zero-value operational genesis review. No activation or state writes.

The trusted roster is supplied by the independently authorized operator, never
by a public request. A signature proves possession, not independent hosting.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import stat
from pathlib import Path
import re
import time
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .approval_preflight import load_trusted_context
from .approval_provenance import parse_signed_receipt, verify_receipt, canonical_json
from .genesis import MAINNET_CHAIN_ID, MAINNET_NETWORK_CLASS, MainnetGenesis, verify_genesis
from .genesis_economic_state import empty_economic_state

SCOPE = "whalezchain.mainnet.genesis.review"
BUNDLE_SCOPE = "whalezchain.mainnet.consensus_genesis.review"
BUNDLE_DOMAIN = b"WHALEZ/VALIDATOR-CONSENSUS-GENESIS-REVIEW/V1" + bytes([0])
OPERATIONAL_NETWORK = "whalezchain-operational-v1"
DOMAIN = b"WHALEZ/VALIDATOR-GENESIS-REVIEW/V1" + bytes([0])
HEX_KEY = re.compile(r"[0-9a-f]{64}")
HEX_SIGNATURE = re.compile(r"[0-9a-f]{128}")


class OperationalGenesisError(ValueError):
    pass


def exact_review_payload(genesis: MainnetGenesis) -> dict[str, Any]:
    """Use canonical native genesis; prohibit financial state at this stage."""
    verify_genesis(genesis)
    if (genesis.chain_id != MAINNET_CHAIN_ID
            or genesis.network_class != MAINNET_NETWORK_CLASS
            or genesis.authority_config != {"mode": "production"}
            or genesis.initial_state != {}
            or genesis.economic_state != empty_economic_state()):
        raise OperationalGenesisError("zero_value_operational_genesis_required")
    validators = genesis.validator_config
    if len(validators) != 4:
        raise OperationalGenesisError("four_validator_roster_required")
    if any(not HEX_KEY.fullmatch(v.public_key) or v.public_key == "0" * 64 for v in validators):
        raise OperationalGenesisError("canonical_validator_key_required")
    return {
        "scope": SCOPE,
        "target_sha256": genesis.genesis_hash,
        "chain_id": genesis.chain_id,
        "genesis": genesis.to_dict(),
        "financial_execution_enabled": False,
    }


def validator_signing_bytes(genesis: MainnetGenesis, validator_id: str) -> bytes:
    payload = exact_review_payload(genesis)
    if validator_id not in {v.validator_id for v in genesis.validator_config}:
        raise OperationalGenesisError("unknown_validator")
    return DOMAIN + canonical_json({
        "chain_id": genesis.chain_id,
        "genesis_hash": payload["target_sha256"],
        "validator_id": validator_id,
        "scope": SCOPE,
    })


def preflight_operational_genesis(
    *, genesis: MainnetGenesis, trusted_validator_roster: dict[str, str],
    validator_signatures: dict[str, str], signed_receipt_json: str,
    expected_approval_id: str, now: int | None = None,
) -> dict[str, Any]:
    """Verify independently supplied public keys and exact Founder review receipt.

    Does not enroll signers, reserve nonce, write genesis, certify hosts, or
    authorize activation. The existing owner-only Founder trust file is required.
    """
    if os.getenv("WHALEZCHAIN_MAINNET_EXECUTION_ENABLED", "false").lower() != "false":
        raise OperationalGenesisError("financial_execution_must_remain_disabled")
    exact = exact_review_payload(genesis)
    roster = {v.validator_id: v.public_key for v in genesis.validator_config}
    if type(trusted_validator_roster) is not dict or roster != trusted_validator_roster:
        raise OperationalGenesisError("independently_pinned_validator_roster_mismatch")
    if type(validator_signatures) is not dict or set(validator_signatures) != set(roster):
        raise OperationalGenesisError("four_validator_signatures_required")
    for validator_id, key in roster.items():
        sig = validator_signatures[validator_id]
        if type(sig) is not str or not HEX_SIGNATURE.fullmatch(sig):
            raise OperationalGenesisError("invalid_validator_signature_encoding")
        try:
            Ed25519PublicKey.from_public_bytes(bytes.fromhex(key)).verify(
                bytes.fromhex(sig), validator_signing_bytes(genesis, validator_id))
        except (InvalidSignature, ValueError) as exc:
            raise OperationalGenesisError("invalid_validator_genesis_signature") from exc
    context = load_trusted_context()
    if context["approved_chain_id"] != genesis.chain_id:
        raise OperationalGenesisError("chain_not_approved_by_private_context")
    verified = verify_receipt(
        parse_signed_receipt(signed_receipt_json),
        enrolled_public_key_hex=context["enrolled_public_key_hex"],
        enrolled_key_id=context["enrolled_key_id"],
        expected_approval_id=expected_approval_id,
        execution_payload=exact,
        expected_chain_id=genesis.chain_id,
        effective_root_pins=context["effective_root_pins"],
        revoked_key_ids=frozenset(context["revoked_key_ids"]),
        now=int(time.time()) if now is None else now,
    )
    return {
        "schema": "whalezchain.operational_genesis_preflight.v1",
        "genesis_hash": genesis.genesis_hash,
        "validator_signatures_verified": 4,
        "approval_receipt_sha256": verified["receipt_sha256"],
        "approval_provenance_verified": True,
        "independent_validator_hosts_verified": False,
        "atomic_nonce_consumption_verified": False,
        "production_consensus_finality_verified": False,
        "genesis_written": False,
        "mainnet_activation_authorized": False,
        "financial_execution_authorized": False,
    }


def _read_private_roster() -> dict[str, str]:
    """Read separately provisioned roster; no request-controlled trust path."""
    path = Path(os.getenv("WHALEZCHAIN_OPERATIONAL_ROSTER_FILE", ""))
    if not path.is_absolute():
        raise OperationalGenesisError("operational_roster_not_configured")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as f:
            info = os.fstat(f.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                    or stat.S_IMODE(info.st_mode) & 0o077 or not 1 <= info.st_size <= 8192):
                raise OperationalGenesisError("operational_roster_owner_mode_or_size_invalid")
            raw = f.read(8193)
    except OSError as exc:
        raise OperationalGenesisError("operational_roster_unavailable") from exc
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise OperationalGenesisError("duplicate_roster_key")
            result[key] = value
        return result
    try:
        roster = json.loads(raw, object_pairs_hook=unique)
    except (ValueError, UnicodeError) as exc:
        raise OperationalGenesisError("operational_roster_invalid") from exc
    if (type(roster) is not dict or len(roster) != 4
            or any(type(k) is not str or not k or type(v) is not str
                   or not HEX_KEY.fullmatch(v) for k,v in roster.items())
            or len(set(roster.values())) != 4):
        raise OperationalGenesisError("operational_roster_invalid")
    return roster


def exact_consensus_review_payload(genesis: MainnetGenesis, comet_genesis: dict) -> dict:
    """Bind consensus configuration and every validator to native zero-value state."""
    native = exact_review_payload(genesis)
    if (type(comet_genesis) is not dict or set(comet_genesis) != {
            "app_hash", "app_state", "chain_id", "consensus_params", "genesis_time",
            "initial_height", "validators"}):
        raise OperationalGenesisError("comet_genesis_fields_invalid")
    if (comet_genesis["chain_id"] != OPERATIONAL_NETWORK
            or comet_genesis["app_state"] != {"whalez_genesis_hash": genesis.genesis_hash}
            or comet_genesis["app_hash"] != ""
            or comet_genesis["initial_height"] != "1"
            or comet_genesis["genesis_time"] != genesis.genesis_timestamp):
        raise OperationalGenesisError("comet_genesis_native_binding_invalid")
    params = comet_genesis["consensus_params"]
    if (type(params) is not dict or params.get("validator") != {"pub_key_types": ["ed25519"]}):
        raise OperationalGenesisError("comet_validator_parameters_invalid")
    rows = comet_genesis["validators"]
    if type(rows) is not list or len(rows) != 4:
        raise OperationalGenesisError("comet_four_validator_roster_required")
    seen = {}
    for row in rows:
        if (type(row) is not dict or set(row) != {"address", "name", "power", "pub_key"}
                or row["power"] != "1" or type(row["name"]) is not str
                or row["name"] in seen or type(row["pub_key"]) is not dict
                or set(row["pub_key"]) != {"type", "value"}
                or row["pub_key"]["type"] != "tendermint/PubKeyEd25519"):
            raise OperationalGenesisError("comet_validator_identity_or_power_invalid")
        try:
            key = base64.b64decode(row["pub_key"]["value"], validate=True)
        except (ValueError, TypeError) as exc:
            raise OperationalGenesisError("comet_validator_key_invalid") from exc
        if len(key) != 32 or row["address"] != hashlib.sha256(key).hexdigest()[:40].upper():
            raise OperationalGenesisError("comet_validator_address_mismatch")
        seen[row["name"]] = key.hex()
    if seen != {v.validator_id:v.public_key for v in genesis.validator_config}:
        raise OperationalGenesisError("comet_native_validator_roster_mismatch")
    return {"scope": BUNDLE_SCOPE, "chain_id": genesis.chain_id,
            "target_sha256": hashlib.sha256(canonical_json({"native": native, "comet": comet_genesis})).hexdigest(),
            "native_genesis": native, "comet_genesis": comet_genesis,
            "financial_execution_enabled": False}


def consensus_validator_signing_bytes(genesis: MainnetGenesis, comet_genesis: dict, validator_id: str) -> bytes:
    exact = exact_consensus_review_payload(genesis, comet_genesis)
    if validator_id not in {v.validator_id for v in genesis.validator_config}:
        raise OperationalGenesisError("unknown_validator")
    return BUNDLE_DOMAIN + canonical_json({"scope": BUNDLE_SCOPE, "validator_id": validator_id,
                                          "target_sha256": exact["target_sha256"]})


def preflight_consensus_genesis(*, genesis: MainnetGenesis, comet_genesis: dict,
                                validator_signatures: dict[str,str], signed_receipt_json: str,
                                expected_approval_id: str, now: int | None = None) -> dict:
    """Offline bundle review only; no daemon launch, nonce consumption or financial authority."""
    if os.getenv("WHALEZCHAIN_MAINNET_EXECUTION_ENABLED", "false").lower() != "false":
        raise OperationalGenesisError("financial_execution_must_remain_disabled")
    exact = exact_consensus_review_payload(genesis, comet_genesis)
    roster = _read_private_roster()
    if roster != {v.validator_id:v.public_key for v in genesis.validator_config}:
        raise OperationalGenesisError("independently_pinned_validator_roster_mismatch")
    if type(validator_signatures) is not dict or set(validator_signatures) != set(roster):
        raise OperationalGenesisError("four_validator_signatures_required")
    for name,key in roster.items():
        sig = validator_signatures[name]
        if type(sig) is not str or not HEX_SIGNATURE.fullmatch(sig):
            raise OperationalGenesisError("invalid_validator_signature_encoding")
        try:
            Ed25519PublicKey.from_public_bytes(bytes.fromhex(key)).verify(
                bytes.fromhex(sig), consensus_validator_signing_bytes(genesis, comet_genesis, name))
        except (InvalidSignature, ValueError) as exc:
            raise OperationalGenesisError("invalid_validator_bundle_signature") from exc
    context = load_trusted_context()
    if context["approved_chain_id"] != genesis.chain_id:
        raise OperationalGenesisError("chain_not_approved_by_private_context")
    checked = verify_receipt(parse_signed_receipt(signed_receipt_json),
        enrolled_public_key_hex=context["enrolled_public_key_hex"], enrolled_key_id=context["enrolled_key_id"],
        expected_approval_id=expected_approval_id, execution_payload=exact, expected_chain_id=genesis.chain_id,
        effective_root_pins=context["effective_root_pins"], revoked_key_ids=frozenset(context["revoked_key_ids"]),
        now=int(time.time()) if now is None else now)
    return {"schema":"whalezchain.consensus_genesis_preflight.v1", "bundle_sha256":exact["target_sha256"],
            "native_genesis_hash":genesis.genesis_hash, "network_chain_id":OPERATIONAL_NETWORK,
            "validator_signatures_verified":4, "approval_receipt_sha256":checked["receipt_sha256"],
            "independent_validator_hosts_verified":False, "genesis_written":False,
            "atomic_nonce_consumption_verified":False, "production_consensus_finality_verified":False,
            "mainnet_activation_authorized":False, "financial_execution_authorized":False}
