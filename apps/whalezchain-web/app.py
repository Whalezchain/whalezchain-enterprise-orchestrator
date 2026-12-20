"""Whalezchain Web - read surface with fail-closed Mainnet execution."""
from fastapi import FastAPI, Depends, Header
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi import HTTPException
import httpx, os, hmac, hashlib, json
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

app = FastAPI(title="Whalezchain Web", version="23.1")

_DEFAULT_ALLOWED_ORIGINS = (
    "http://127.0.0.1:8788",
    "http://localhost:8788",
    "https://console.deltaalpha-trade-pro.com",
)
_origins_setting = os.getenv("WHALEZCHAIN_WEB_ALLOWED_ORIGINS", "").strip()
ALLOWED_ORIGINS = tuple(
    item.strip() for item in (_origins_setting.split(",") if _origins_setting else _DEFAULT_ALLOWED_ORIGINS)
    if item.strip()
)
if not ALLOWED_ORIGINS or "*" in ALLOWED_ORIGINS:
    raise RuntimeError("WHALEZCHAIN_WEB_ALLOWED_ORIGINS must be an explicit origin allowlist")
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(ALLOWED_ORIGINS),
    allow_methods=["GET", "POST"],
    allow_headers=["Content-Type", "X-WHALEZ-CHAIN-TOKEN"],
    allow_credentials=False,
)

CORE = os.getenv("WHALEZ_CORE_URL", "http://127.0.0.1:3011").rstrip("/")
# No development credential fallback. A service-specific credential must be injected privately.
KEY = os.getenv("WHALEZ_API_KEY", "").strip()
# Separate credential for inbound private Chain Web reads. Never reuse the
# outbound Core service key, nor infer Founder identity from a public route.
READ_KEY = os.getenv("WHALEZCHAIN_WEB_READ_TOKEN", "").strip()

def require_private_read(
    token: str | None = Header(default=None, alias="X-WHALEZ-CHAIN-TOKEN"),
) -> None:
    if len(READ_KEY) < 32 or (KEY and hmac.compare_digest(READ_KEY, KEY)):
        raise HTTPException(status_code=503, detail={"code": "private_read_auth_unconfigured"})
    if not token or not hmac.compare_digest(token, READ_KEY):
        raise HTTPException(status_code=401, detail={"code": "private_read_not_authorized"})

ORCH = os.getenv("WHALEZCHAIN_ORCH_URL", "http://127.0.0.1:8793").rstrip("/")
LEDGER_PATH = Path.home() / "whalez/ledger/whalezchain-trades.jsonl"


def call_bridge(task):
    if len(KEY) < 32 or KEY == "dev-local-key":
        raise HTTPException(
            status_code=503,
            detail={"code": "core_bridge_not_configured"},
        )

    if task not in {"whalezchain.web:ledger_summary", "whalezchain.web:account_state"}:
        raise HTTPException(status_code=403, detail={"code": "bridge_task_not_allowlisted"})

    request_body = {
        "task": task,
        "request": {
            "resource": task.split(":")[-1],
            "mode": "read",
            "risk": "read_sensitive",
            "justification": "WhalezChain read-only UI bridge",
        },
    }
    try:
        with httpx.Client(timeout=httpx.Timeout(5.0, connect=2.0), trust_env=False, follow_redirects=False) as client:
            response = client.post(
                f"{CORE}/v1/tasks/dispatch",
                headers={"X-API-Key": KEY, "Content-Type": "application/json"},
                json=request_body,
            )
        try:
            body = response.json()
        except ValueError as exc:
            raise HTTPException(
                status_code=502,
                detail={"code": "core_bridge_invalid_response"},
            ) from exc

        if response.status_code >= 400:
            raise HTTPException(
                status_code=502,
                detail={
                    "code": "core_bridge_rejected_request",
                    "upstream_status": response.status_code,
                },
            )
        if isinstance(body, dict) and body.get("status") == "error":
            result = body.get("result") if isinstance(body.get("result"), dict) else {}
            raise HTTPException(
                status_code=502,
                detail={
                    "code": "core_task_not_authorized_or_failed",
                    "reason": result.get("error", "core_task_failed"),
                    "request_id": body.get("request_id"),
                },
            )
        result = body.get("result") if isinstance(body, dict) else None
        execution = result.get("execution") if isinstance(result, dict) else None
        receipt = execution.get("read_receipt") if isinstance(execution, dict) else None
        if not (
            isinstance(body, dict) and body.get("status") == "success"
            and isinstance(execution, dict)
            and isinstance(execution.get("execution_result"), dict)
            and "ledger_commit" in execution and execution["ledger_commit"] is None
            and execution.get("canonical_receipt_verified") is False
            and isinstance(receipt, dict)
            and receipt.get("kind") == "wsp.private_read_observation"
            and receipt.get("canonical_receipt_verified") is False
            and receipt.get("financial_state_changed") is False
            and isinstance(receipt.get("executor_signature"), str)
            and receipt["executor_signature"]
        ):
            raise HTTPException(status_code=502, detail={"code": "core_bridge_invalid_read_contract"})
        return body
    except HTTPException:
        raise
    except httpx.TimeoutException as exc:
        raise HTTPException(
            status_code=504,
            detail={"code": "core_bridge_timeout"},
        ) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=502,
            detail={"code": "core_bridge_unavailable"},
        ) from exc

@app.get("/health")
def h():
    bridge_status = "unconfigured" if len(KEY) < 32 or KEY == "dev-local-key" else "configured_unverified"
    return {
        "status": "degraded",
        "service": "whalezchain-web",
        "bridge": bridge_status,
        "phase": "23.1",
        "execution_class": "historical_local_only",
        "mainnet_live": False,
        "canonical_receipts_available": False,
    }

@app.get("/api/network")
def network(_private: None = Depends(require_private_read)):
    """Read canonical engine metadata, never fall back to historical Core data."""
    credential = os.getenv("WHALEZCHAIN_NETWORK_READ_TOKEN", "").strip()
    pinned = os.getenv("WHALEZCHAIN_NETWORK_GENESIS_SHA256", "").strip()
    genesis_mode = os.getenv("WHALEZCHAIN_NETWORK_GENESIS_MODE", "").strip()
    try:
        endpoint = urlsplit(ORCH)
        if (
            len(credential) < 32 or credential in (KEY, READ_KEY)
            or genesis_mode not in ("test", "production")
            or len(pinned) != 64 or any(c not in "0123456789abcdef" for c in pinned)
            or endpoint.scheme != "http" or endpoint.hostname not in ("127.0.0.1", "::1")
            or endpoint.username or endpoint.password or endpoint.query or endpoint.fragment
            or endpoint.path not in ("", "/") or not endpoint.port
        ):
            raise HTTPException(status_code=503, detail={"code": "canonical_network_read_unconfigured"})
        with httpx.Client(timeout=httpx.Timeout(8, connect=2), trust_env=False, follow_redirects=False) as client:
            response = client.get(
                ORCH + "/mainnet/network-status",
                headers={"X-WHALEZ-NETWORK-READ-TOKEN": credential},
            )
        if response.status_code != 200:
            raise ValueError("canonical_network_unavailable")
        data = response.json()
        if not (
            isinstance(data, dict)
            and data.get("schema") == "whalezchain.private.network-status.v1"
            and data.get("chain_id") == "whalezchain-mainnet-v1"
            and data.get("genesis_hash") == pinned
            and data.get("genesis_authority_mode") == genesis_mode
            and data.get("synthetic_test_only") is (genesis_mode == "test")
            and type(data.get("height")) is int and data["height"] >= -1
            and type(data.get("blocks_checked")) is int and data["blocks_checked"] == data["height"] + 1
            and isinstance(data.get("block_hash"), str)
            and ((data["height"] == -1 and data["block_hash"] == "") or
                 (data["height"] >= 0 and len(data["block_hash"]) == 64
                  and all(c in "0123456789abcdef" for c in data["block_hash"])))
            and data.get("local_replay_verified") is True
            and data.get("independent_consensus_finality_verified") is False
            and data.get("production_mainnet_certified") is False
            and data.get("financial_execution_authority") is False
        ):
            raise ValueError("canonical_network_contract_invalid")
        return {k: data[k] for k in (
            "schema", "chain_id", "genesis_hash", "genesis_authority_mode",
            "synthetic_test_only", "height", "block_hash",
            "blocks_checked", "local_replay_verified",
            "independent_consensus_finality_verified", "production_mainnet_certified",
            "financial_execution_authority",
        )}
    except HTTPException:
        raise
    except (ValueError, TypeError, httpx.HTTPError):
        raise HTTPException(status_code=503, detail={"code": "canonical_network_read_unavailable"}) from None


@app.get("/api/ledger")
def ledger(_private: None = Depends(require_private_read)):
    return call_bridge("whalezchain.web:ledger_summary")
@app.get("/api/accounts")
def acc(_private: None = Depends(require_private_read)):
    return call_bridge("whalezchain.web:account_state")
_catalog_port = os.getenv("WHALEZCHAIN_WEB_CATALOG_PORT", "8824")
if not _catalog_port.isascii() or not _catalog_port.isdecimal() or not 1 <= int(_catalog_port) <= 65535:
    raise RuntimeError("invalid loopback catalog port")
CATALOG_URL = f"http://127.0.0.1:{int(_catalog_port)}/v1/assets"
CATALOG_SCHEMA = "whalezchain.public-native-assets.v1"
CATALOG_SHA256 = "1c6a75bc399fe4516f90dbe9125e0de9e263e21742cb0374ccb6b9c09e558bdc"
CANONICAL_NAMES = {"WHZ": "Whalez Mint", "PTN": "Plutonium", "PRN": "Plutoranium"}
CANONICAL_ROLES = {
    "WHZ": "ecosystem_policy_unit",
    "PTN": "platform_trade_note",
    "PRN": "platform_receipt_note",
}


@app.get("/api/assets")
def assets():
    """Pinned, local native-asset identity read. Never infer balances or finality."""
    try:
        with httpx.Client(timeout=httpx.Timeout(4, connect=2), trust_env=False, follow_redirects=False) as client:
            response = client.get(CATALOG_URL)
        if response.status_code != 200:
            raise ValueError("canonical_catalog_non_200")
        data = response.json()
        if not isinstance(data, dict):
            raise ValueError("canonical_catalog_invalid")
        valid_header = (
            data.get("schema") == CATALOG_SCHEMA
            and data.get("source") == "canonical_whalezchain_registry"
            and data.get("network") == "identity_only"
            and data.get("identity_contract_sha256") == CATALOG_SHA256
            and type(data.get("asset_count")) is int
            and data["asset_count"] == 3
            and data.get("price_claims") is False
            and data.get("custody_or_balance_claims") is False
            and data.get("mainnet_execution_enabled") is False
            and data.get("settlement_enabled") is False
        )
        if not valid_header:
            raise ValueError("canonical_catalog_identity_contract_mismatch")
        rows = data.get("assets")
        if not isinstance(rows, list) or len(rows) != 3:
            raise ValueError("canonical_catalog_asset_count_mismatch")
        canonical = {}
        for row in rows:
            if not isinstance(row, dict):
                raise ValueError("canonical_catalog_row_invalid")
            symbol = row.get("symbol")
            if (
                symbol not in CANONICAL_ROLES
                or symbol in canonical
                or row.get("asset_role_class") != CANONICAL_ROLES[symbol]
                or row.get("identity_status") != "CANONICAL"
                or row.get("canonical_asset_name") != CANONICAL_NAMES[symbol]
            ):
                raise ValueError("canonical_catalog_asset_identity_invalid")
            canonical[symbol] = {
                "symbol": symbol,
                "canonical_asset_name": CANONICAL_NAMES[symbol],
                "asset_role_class": CANONICAL_ROLES[symbol],
                "identity_status": "CANONICAL",
            }
        if set(canonical) != set(CANONICAL_ROLES):
            raise ValueError("canonical_catalog_symbols_incomplete")
        projection = {k: data[k] for k in ("schema", "source", "network", "asset_count", "price_claims", "custody_or_balance_claims", "mainnet_execution_enabled", "settlement_enabled")}
        projection["assets"] = [canonical[s] for s in ("WHZ", "PTN", "PRN")]
        if hashlib.sha256(json.dumps(projection, sort_keys=True, separators=(",", ":")).encode()).hexdigest() != CATALOG_SHA256:
            raise ValueError("canonical_catalog_digest_mismatch")
        verified_at = datetime.fromisoformat(
            str(data.get("read_verified_utc", "")).replace("Z", "+00:00")
        )
        if verified_at.tzinfo is None:
            raise ValueError("canonical_catalog_timestamp_requires_timezone")
        age = (datetime.now(timezone.utc) - verified_at.astimezone(timezone.utc)).total_seconds()
        if not 0 <= age <= 120:
            raise ValueError("canonical_catalog_observation_stale")
        return {
            "status": "pinned_local_identity_read",
            "schema": CATALOG_SCHEMA,
            "network": "identity_only",
            "assets": canonical,
            "asset_count": 3,
            "identity_contract_sha256": CATALOG_SHA256,
            "read_verified_utc": data["read_verified_utc"],
            "provenance": "local_pinned_contract_not_independent_consensus",
            "canonical_chain_connected": False,
            "mainnet_execution_enabled": False,
            "settlement_enabled": False,
            "balances_available": False,
            "custody_available": False,
            "independent_finality_certified": False,
        }
    except (ValueError, TypeError, OverflowError, httpx.HTTPError):
        raise HTTPException(
            status_code=503,
            detail={"code": "canonical_asset_identity_read_unverified"},
        )

@app.get("/api/receipt")
def receipt(_private: None = Depends(require_private_read)):
    return JSONResponse(
        status_code=503,
        content={
            "status": "unavailable",
            "error": "mainnet_not_live",
            "canonical_receipt_verified": False,
            "detail": "Canonical Mainnet receipts are unavailable until authorized block finalization is implemented.",
        },
    )

@app.get("/api/balances")
def balances(_private: None = Depends(require_private_read)):
    b=call_bridge("whalezchain.web:account_state")
    return b.get("result",{}).get("execution",{}).get("execution_result",{}) or b

@app.get("/api/trades")
def list_trades(_private: None = Depends(require_private_read)):
    if not LEDGER_PATH.exists():
        return {
            "trades": [],
            "count": 0,
            "execution_class": "historical_local_only",
            "mainnet_live": False,
        }

    with open(LEDGER_PATH, encoding="utf-8") as handle:
        count = sum(1 for line in handle if line.strip())
    return {
        "count": count,
        "trades": [],
        "details_available": False,
        "execution_class": "historical_local_only",
        "mainnet_live": False,
        "canonical_receipts_available": False,
    }


@app.post("/api/trade")
def trade(payload: dict):
    return JSONResponse(
        status_code=503,
        content={
            "status": "unavailable",
            "error": "mainnet_not_live",
            "detail": "Trade execution is disabled until the canonical Mainnet runtime and authorized finalization path are live.",
        },
    )


@app.post("/api/mint/prn")
def mint_prn(payload: dict):
    return JSONResponse(
        status_code=503,
        content={
            "status": "unavailable",
            "error": "mainnet_not_live",
            "detail": "PRN issuance is disabled until the canonical Mainnet issuance and finalization path are live.",
        },
    )


@app.get("/ui", response_class=HTMLResponse)
def ui(_private: None = Depends(require_private_read)):
    raise HTTPException(
        status_code=503,
        detail={"code": "private_browser_session_not_integrated"},
    )

@app.get("/")
def root(_private: None = Depends(require_private_read)):
    return network(_private)


@app.get("/assets", response_class=HTMLResponse)
def asset_directory():
    from html import escape

    catalog = assets()
    entries = "".join(
        f"<article><strong>{symbol}</strong><h2>{escape(catalog['assets'][symbol]['canonical_asset_name'])}</h2></article>"
        for symbol in ("PTN", "PRN", "WHZ")
    )
    stamp = escape(catalog["read_verified_utc"])
    return HTMLResponse(
        """<!doctype html><html lang=en><meta charset=utf-8>
        <meta name=viewport content="width=device-width,initial-scale=1">
        <title>Native assets · WhalezChain</title>
        <style>body{background:#071524;color:#eff6ff;font:1rem/1.6 system-ui;margin:8vh auto;padding:0 6vw;max-width:60rem}
        strong,a{color:#62e3d1}main{display:grid;grid-template-columns:repeat(auto-fit,minmax(14rem,1fr));gap:1rem}
        article{border:1px solid #34516a;border-radius:1rem;padding:1.4rem;background:#102639}
        h1{font-size:clamp(2rem,6vw,4rem);line-height:1.1}footer{margin-top:2rem;color:#bbcee1}</style>
        <header>WhalezChain<h1>Native assets</h1>
        <p>This directory verifies asset identities only. Prices, balances and settlement are unavailable.</p></header>"""
        f"<main>{entries}</main><footer>Registry checked <time>{stamp}</time>"
        ' · <a href="/api/assets">View registry data</a></footer></html>',
        headers={"Cache-Control": "no-store", "Content-Security-Policy":
                 "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'"},
    )
