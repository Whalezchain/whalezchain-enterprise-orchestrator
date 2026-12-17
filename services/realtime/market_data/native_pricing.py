"""Native asset market boundary. No issuance, settlement, or execution authority."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, localcontext
from statistics import median
import re

from apps.whalezchain_orchestrator.asset_authority.assets import get_asset, list_assets


def native_symbols():
    return frozenset(list_assets())


def reserved_pair(symbol: str) -> bool:
    parts = re.split(r"[/_:\-\s]+", symbol.strip().upper())
    symbols = native_symbols()
    if symbols.intersection(parts):
        return True
    # Provider tickers may be concatenated; conservatively reserve common pairs.
    quote_assets = {"USD", "USDT", "USDC", "BTC", "ETH", "EUR", "NGN", "GBP", "BNB"}
    return any(part == native + other or part == other + native
               for part in parts for native in symbols
               for other in quote_assets | symbols)


def reserved_quote(payload: dict) -> bool:
    """Defense in depth for legacy or incorrectly labelled provider rows."""
    return any(reserved_pair(str(payload.get(field, "")))
               for field in ("symbol", "base_asset", "quote_asset"))


def native_price_status(symbol: str) -> dict:
    symbol = symbol.strip().upper()
    asset = get_asset(symbol)
    return {
        "symbol": symbol,
        "canonical_asset_name": asset["canonical_asset_name"],
        "status": "market_price_unavailable",
        "quote_currency": "USD",
        "market_price": None,
        "instrument_id": None,
        "as_of": None,
        "source_provenance": [],
        "reason": "no_admitted_native_market_evidence",
        "methodology": "median_of_24h_venue_vwap_usd",
        "market_admission": "not_verified",
        "unverified_requirements": [
            "instrument_rights_and_legal_clearance",
            "authenticated_trade_provenance",
            "independent_venue_and_participant_identity",
            "settlement_finality",
            "liquidity_depth_spread_and_freshness",
            "market_integrity_and_audit",
        ],
        "execution_eligible": False,
        "settlement_eligible": False,
    }


def _decimal(value):
    if not isinstance(value, str) or len(value) > 64:
        raise ValueError("decimal_string_required")
    try:
        number = Decimal(value)
    except InvalidOperation as exc:
        raise ValueError("invalid_decimal") from exc
    if not number.is_finite() or not Decimal("1e-18") <= number <= Decimal("1e18"):
        raise ValueError("decimal_out_of_bounds")
    return number


def analyze_trade_observations(symbol, instrument_id, observations, *, as_of):
    """Calculate a candidate only. Input provenance is NOT authenticated here.

    This offline function cannot publish a market price. Its caller must not
    use candidate_price for execution, settlement, or public pricing.
    """
    get_asset(symbol)
    if not isinstance(instrument_id, str) or not instrument_id.strip():
        raise ValueError("instrument_identity_required")
    if not isinstance(as_of, datetime) or as_of.utcoffset() is None:
        raise ValueError("timezone_required")
    as_of = as_of.astimezone(timezone.utc)
    if not 1 <= len(observations) <= 10000:
        raise ValueError("observation_count_out_of_bounds")
    groups, seen = {}, set()
    with localcontext() as ctx:
        ctx.prec = 72
        for row in observations:
            if row["instrument_id"] != instrument_id or row["symbol"] != symbol or row["quote_currency"] != "USD":
                raise ValueError("instrument_mismatch")
            venue, trade_id = row["venue"], row["trade_id"]
            if not all(isinstance(v, str) and v.strip() and len(v) <= 128 for v in (venue, trade_id)):
                raise ValueError("trade_identity_required")
            venue, trade_id = venue.strip().casefold(), trade_id.strip()
            key = (venue, trade_id)
            if key in seen:
                raise ValueError("duplicate_trade")
            seen.add(key)
            stamp = row["timestamp"]
            if not isinstance(stamp, datetime) or stamp.utcoffset() is None or not as_of - timedelta(hours=24) <= stamp <= as_of:
                raise ValueError("trade_outside_window")
            p, q = _decimal(row["price"]), _decimal(row["quantity"])
            notional, volume, count = groups.get(venue, (Decimal(0), Decimal(0), 0))
            groups[venue] = (notional + p*q, volume + q, count + 1)
        if len(groups) < 2:
            raise ValueError("two_venue_labels_required")
        values = [n/q for n,q,_ in groups.values()]
        total_notional = sum(n for n,_,_ in groups.values())
        total_volume = sum(q for _,q,_ in groups.values())
        reference = median(values)
        return {
            "symbol": symbol, "instrument_id": instrument_id,
            "quote_currency": "USD", "status": "analysis_only_unverified",
            "candidate_price": str(reference), "market_price": None,
            "as_of": as_of.isoformat(), "trade_count": len(seen),
            "venue_count": len(groups),
            "volume": str(total_volume),
            "notional_usd": str(total_notional),
            "venue_dispersion_bps": str((max(values)-min(values))/reference*10000),
            "largest_venue_notional_share": str(max(n for n,_,_ in groups.values())/total_notional),
            "venue_metrics": {v: {"trade_count": c, "volume": str(q),
                                   "notional_usd": str(n)}
                              for v,(n,q,c) in sorted(groups.items())},
            "market_admission": "not_verified",
            "venue_vwaps": {v: str(n/q) for v,(n,q,_) in sorted(groups.items())},
            "execution_eligible": False, "settlement_eligible": False,
        }
