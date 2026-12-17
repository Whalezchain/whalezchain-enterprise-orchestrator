"""Public-safe, *non-financial* WhalezChain canonical identity bridge.

Only routes: GET /health, GET /v1/assets. Upstream is a pinned loopback
canonical Chain registry. No wallet, balance, ledger, mint, transfer,
settlement, Founder information, or arbitrary proxy support.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from urllib.error import HTTPError, URLError
from urllib.request import Request, build_opener, ProxyHandler, HTTPRedirectHandler

from fastapi import FastAPI, HTTPException
from fastapi.responses import JSONResponse

from apps.whalezchain_orchestrator.asset_authority.assets import ASSET_REGISTRY

app = FastAPI(
    title="Native Asset Identity Read",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

CANONICAL_SOURCE = "http://127.0.0.1:8793/assets"
REQUIRED_SYMBOLS = frozenset({"WHZ", "PTN", "PRN"})
REQUIRED_FIELDS = frozenset({"canonical_asset_name", "asset_role_class", "identity_status"})
MAX_SIZE = 4_096

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, newurl):
        return None

_CLIENT = build_opener(ProxyHandler({}), NoRedirect())

@app.middleware("http")
async def fixed_headers(request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store, max-age=0"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = "default-src 'none'; frame-ancestors 'none'"
    return response

def _fetch_origin() -> dict:
    port = os.environ.get("WHALEZCHAIN_CATALOG_ENGINE_PORT", "8793")
    if not port.isascii() or not port.isdecimal() or not 1 <= int(port) <= 65535:
        raise ValueError("catalog_origin_port_invalid")
    allowed = f"http://127.0.0.1:{int(port)}/assets"
    source = os.environ.get("WHALEZCHAIN_CANONICAL_CATALOG_URL", allowed)
    if source != allowed:
        raise ValueError("catalog_source_not_allowlisted")
    req = Request(source, headers={"Accept": "application/json", "User-Agent": "WhalezChain-Catalog-Read/1.0"}, method="GET")
    try:
        with _CLIENT.open(req,timeout=2.5) as response:
            if response.status!=200:
                raise ValueError("catalog_origin_http_unexpected")
            raw=response.read(MAX_SIZE+1)
    except (URLError, HTTPError, TimeoutError, OSError) as exc:
        raise ValueError("canonical_origin_unavailable") from exc
    if len(raw)>MAX_SIZE:
        raise ValueError("canonical_origin_response_oversized")
    try:
        result=json.loads(raw)
    except (ValueError,UnicodeDecodeError) as exc:
        raise ValueError("canonical_origin_payload_invalid") from exc
    return result

def _canonical_assets(payload:dict) -> dict:
    if not isinstance(payload,dict) or set(payload)!={"status","assets"} or payload.get("status")!="ok":
        raise ValueError("canonical_payload_contract_invalid")
    assets=payload["assets"]
    if not isinstance(assets,dict) or set(assets)!=REQUIRED_SYMBOLS:
        raise ValueError("asset_identity_count_mismatch")
    for symbol,identity in assets.items():
        if not isinstance(identity,dict) or set(identity)!=REQUIRED_FIELDS:
            raise ValueError("asset_identity_schema_invalid")
        if any(not isinstance(value,str) or not value or len(value)>64 for value in identity.values()):
            raise ValueError("asset_identity_field_invalid")
        if identity != ASSET_REGISTRY[symbol]:
            raise ValueError("canonical_asset_authority_divergence")
    result={
        "schema":"whalezchain.public-native-assets.v1",
        "source":"canonical_whalezchain_registry",
        "network":"identity_only",
        "asset_count":3,
        "assets":[
            {"symbol":symbol,"canonical_asset_name":assets[symbol]["canonical_asset_name"],
             "asset_role_class":assets[symbol]["asset_role_class"],
             "identity_status":"CANONICAL"}
            for symbol in ("WHZ","PTN","PRN")
        ],
        "price_claims":False,
        "custody_or_balance_claims":False,
        "mainnet_execution_enabled":False,
        "settlement_enabled":False,
    }
    digest=hashlib.sha256(json.dumps(result,sort_keys=True,separators=(",",":")).encode()).hexdigest()
    result["identity_contract_sha256"]=digest
    result["read_verified_utc"]=datetime.now(timezone.utc).isoformat()
    return result

@app.get("/health")
def health():
    return JSONResponse({"ok":True},headers={"Cache-Control":"no-store"})

@app.get("/v1/assets")
def native_assets():
    try:
        canonical=_canonical_assets(_fetch_origin())
    except (ValueError,TypeError,KeyError,OverflowError):
        raise HTTPException(status_code=503,detail="canonical_asset_identity_unavailable") from None
    return JSONResponse(canonical)
