"""Offline, zero-value operational genesis review. No activation or state writes.

The trusted roster is supplied by the independently authorized operator, never
by a public request. A signature proves possession, not independent hosting.
"""
from __future__ import annotations

import os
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
