import hmac
import os
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.responses import JSONResponse

from .bootstrap import initialize_runtime
from .models import (
    TestnetTransferRequest,
    TestnetTransferResponse,
)
from .services.execution_service import execute
from .asset_authority import asset_authority
from .asset_authority.assets import list_assets
from .mainnet.external_settlement import (
    ExternalSettlementError,
    prepare_external_settlement,
    preflight_external_settlement_approval,
    finalize_external_settlement,
)
from .mainnet.chain_store import MainnetChainStore, ChainStoreError
from .mainnet.settlement_bond import (
    SettlementBondStateError,
    get_settlement_bond_state,
)
from pathlib import Path


# Load canonical execution registrations before serving requests.
initialize_runtime()

app = FastAPI(
    title="Whalezchain Orchestrator"
)


@app.exception_handler(ValueError)
async def validation_error_handler(
    request: Request,
    exc: ValueError,
):
    return JSONResponse(
        status_code=400,
        content={
            "status": "error",
            "error": "validation_error",
            "detail": str(exc),
        },
    )



def _require_mainnet_token(token: str | None) -> None:
    expected = os.getenv("WHALEZ_CHAIN_INTERNAL_TOKEN", "").strip()
    if not expected or not token or not hmac.compare_digest(expected, token):
        raise HTTPException(status_code=401, detail="unauthorized")


@app.get("/health")
def health():
    return {
        "status": "ok",
        "service": "whalezchain-orchestrator",
    }


@app.get("/mainnet/network-status")
def network_status(x_whalez_network_read_token: str | None = Header(default=None)):
    """Private replay-verified chain metadata; not consensus certification."""
    expected = os.getenv("WHALEZCHAIN_NETWORK_READ_TOKEN", "").strip()
    execution_token = os.getenv("WHALEZ_CHAIN_INTERNAL_TOKEN", "").strip()
    if len(expected) < 32 or (execution_token and hmac.compare_digest(expected, execution_token)):
        raise HTTPException(status_code=503, detail="network_read_not_configured")
    if not x_whalez_network_read_token or not hmac.compare_digest(expected, x_whalez_network_read_token):
        raise HTTPException(status_code=401, detail="unauthorized")
    configured = os.getenv("WHALEZCHAIN_MAINNET_STORE_PATH", "").strip()
    pinned = os.getenv("WHALEZCHAIN_NETWORK_GENESIS_SHA256", "").strip()
    genesis_mode = os.getenv("WHALEZCHAIN_NETWORK_GENESIS_MODE", "").strip()
    root = Path(configured)
    if (
        not configured or not root.is_absolute() or root.is_symlink()
        or genesis_mode not in ("test", "production")
        or len(pinned) != 64 or any(c not in "0123456789abcdef" for c in pinned)
        or not all((root / name).is_file() for name in (
            "genesis.json", ".write.lock", "meta/finalized_head.json", "meta/tx_index.json"
        ))
        or not (root / "blocks").is_dir()
    ):
        raise HTTPException(status_code=503, detail="network_state_unavailable")
    try:
        store = MainnetChainStore(root)
        genesis = store.load_genesis()
        if (genesis["genesis_hash"] != pinned
                or genesis["authority_config"].get("mode") != genesis_mode):
            raise ChainStoreError("untrusted_genesis")
        snapshot = store.verified_snapshot()
        if store.load_genesis()["genesis_hash"] != pinned:
            raise ChainStoreError("genesis_changed")
        return {
            "schema": "whalezchain.private.network-status.v1",
            "chain_id": store.chain_id,
            "genesis_hash": pinned,
            "genesis_authority_mode": genesis_mode,
            "synthetic_test_only": genesis_mode == "test",
            "height": snapshot["height"],
            "block_hash": snapshot["block_hash"],
            "blocks_checked": snapshot["blocks_checked"],
            "local_replay_verified": snapshot["verified"] is True,
            "independent_consensus_finality_verified": False,
            "production_mainnet_certified": False,
            "financial_execution_authority": False,
        }
    except (ValueError, OSError, KeyError, TypeError):
        raise HTTPException(status_code=503, detail="network_state_unavailable") from None


@app.get("/assets")
def assets():
    return {
        "status": "ok",
        "assets": list_assets(),
    }


@app.post(
    "/testnet/transfer",
    response_model=TestnetTransferResponse,
)
def testnet_transfer(
    request: TestnetTransferRequest,
):
    result = execute(
        from_account=request.from_account,
        to_account=request.to_account,
        asset_symbol=request.asset_symbol,
        amount=request.amount,
    )

    return TestnetTransferResponse(
        proposal_id=result["proposal_id"],
        execution=result["execution"],
        ledger_receipt=result["ledger_receipt"],
    )


@app.get("/debug/state")
def debug_state():
    from .whalezchain_testnet_engine.runtime import engine
    return engine.state()


@app.get("/mainnet/settlement/account/{account_id:path}/settlement-bond")
def mainnet_settlement_bond_state(
    account_id: str,
    required_whz: str | None = None,
    x_whalez_chain_token: str | None = Header(default=None),
    x_whalez_correlation_id: str | None = Header(default=None),
):
    _require_mainnet_token(x_whalez_chain_token)

    if not x_whalez_correlation_id:
        raise HTTPException(
            status_code=400,
            detail="correlation_id_required",
        )
    if not required_whz:
        raise HTTPException(
            status_code=400,
            detail="required_whz_required",
        )

    configured = os.getenv("WHALEZCHAIN_MAINNET_STORE_PATH", "").strip()
    store_path = (
        Path(configured)
        if configured
        else Path("data") / "whalezchain-mainnet"
    )

    try:
        store = MainnetChainStore(store_path)
        verification = store.verify_chain()
        economic_state = store._replay_economic_state()
        head = store.finalized_head()
        result = get_settlement_bond_state(
            economic_state,
            account_id=account_id,
            correlation_id=x_whalez_correlation_id,
            required_whz=required_whz,
            chain_id=store.chain_id,
            finalized_head=head,
        )
        result["chain_verification"] = verification
        return result
    except SettlementBondStateError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail=str(exc),
        ) from exc
    except ChainStoreError as exc:
        raise HTTPException(
            status_code=503,
            detail="canonical_chain_state_unavailable",
        ) from exc


@app.post("/mainnet/settlement/prepare")
def mainnet_settlement_prepare(
    payload: dict[str, Any],
    x_whalez_chain_token: str | None = Header(default=None),
):
    _require_mainnet_token(x_whalez_chain_token)
    try:
        return prepare_external_settlement(payload)
    except ExternalSettlementError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.post("/mainnet/settlement/approval-preflight")
def mainnet_settlement_approval_preflight(
    payload: dict[str, Any],
    x_whalez_chain_token: str | None = Header(default=None),
):
    # Private, authenticated, NON-EXECUTING approval verification only.
    _require_mainnet_token(x_whalez_chain_token)
    try:
        return preflight_external_settlement_approval(payload)
    except ExternalSettlementError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.post("/mainnet/settlement/finalize")
def mainnet_settlement_finalize(
    payload: dict[str, Any],
    x_whalez_chain_token: str | None = Header(default=None),
):
    _require_mainnet_token(x_whalez_chain_token)
    try:
        return finalize_external_settlement(payload)
    except ExternalSettlementError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc