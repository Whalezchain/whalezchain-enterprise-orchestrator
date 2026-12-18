"""Restricted ASGI entrypoint for private network-read federation.

Launch only on an approved loopback listener. The full orchestrator is not
mounted: neither historical testnet mutations nor private debug/settlement
routes can be reached through this application.
"""
from fastapi import FastAPI, Request

from .main import assets, health, network_status

app = FastAPI(
    title="WhalezChain private network reader",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
    redirect_slashes=False,
)


@app.middleware("http")
async def prevent_cache(request: Request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "private, no-store"
    return response


@app.get("/health")
def reader_health():
    return {
        **health(),
        "surface": "private_network_read_only",
        "financial_execution_authority": False,
    }


# Exact existing handlers: no second ledger, state projection or auth policy.
app.add_api_route("/assets", assets, methods=["GET"])
app.add_api_route("/mainnet/network-status", network_status, methods=["GET"])
