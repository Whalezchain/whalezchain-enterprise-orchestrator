from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from .app import app
from .models import MarketQuote
from .native_pricing import analyze_trade_observations, native_price_status
from .store import MarketDataStore

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)

def trade(venue, tid, p, q, **overrides):
    row = dict(venue=venue, trade_id=tid, price=p, quantity=q,
               symbol="WHZ", instrument_id="test:whz", quote_currency="USD",
               timestamp=NOW)
    row.update(overrides)
    return row

def analyze(rows):
    return analyze_trade_observations("WHZ", "test:whz", rows, as_of=NOW)

@pytest.mark.parametrize("symbol", ["WHZ", "PTN", "PRN"])
def test_no_market_without_evidence(symbol):
    r = native_price_status(symbol)
    assert r["market_price"] is None and r["instrument_id"] is None
    assert not r["execution_eligible"] and not r["settlement_eligible"]

def test_decimal_vwap_not_publishable():
    r = analyze([trade("a","1","10","2"), trade("a","2","16","1"),
                 trade("b","1","14","1")])
    assert r["candidate_price"] == "13"
    assert r["market_price"] is None
    assert r["notional_usd"] == "50"
    assert r["status"] == "analysis_only_unverified"

@pytest.mark.parametrize("changes", [
    {"price":"NaN"}, {"price":"Infinity"}, {"price":"0"}, {"quantity":"-1"},
    {"price":1.5}, {"price":"1e100"}, {"instrument_id":"other"},
    {"symbol":"BTC"}, {"quote_currency":"EUR"},
    {"timestamp":NOW-timedelta(hours=25)}, {"timestamp":NOW+timedelta(seconds=1)},
    {"timestamp":NOW.replace(tzinfo=None)}, {"trade_id":""},
])
def test_reject_bad_observation(changes):
    with pytest.raises(ValueError):
        analyze([trade("a","1","10","2",**changes), trade("b","2","14","1")])

def test_duplicate_and_single_venue():
    t=trade("a","1","10","2")
    with pytest.raises(ValueError):
        analyze([t,t,trade("b","1","14","1")])
    with pytest.raises(ValueError):
        analyze([t])

def test_api_boundary(monkeypatch, tmp_path):
    token="test-token-not-a-real-credential"
    monkeypatch.setenv("MARKET_DATA_RUNTIME_TOKEN", token)
    path=tmp_path/"market.sqlite3"
    monkeypatch.setenv("MARKET_DATA_STORE_PATH", str(path))
    store=MarketDataStore(path)
    for base in ("WHZ","PTN","PRN","BTC"):
        store.put_quote(MarketQuote("test.source","TEST","crypto",base+"/USD",
                                   base,"USD",None,None,Decimal("123"),
                                   NOW.isoformat(), NOW.isoformat()))
    client=TestClient(app)
    headers={"x-whalez-market-data-token":token}
    assert client.get("/v1/market/native/WHZ").status_code == 401
    assert client.get("/v1/market/native/WHZ",headers={"x-whalez-market-data-token":"wrong"}).status_code == 401
    for symbol in ("PTN","PRN","WHZ"):
        r=client.get("/v1/market/native/"+symbol.lower(),headers=headers)
        assert r.status_code==200 and r.json()["market_price"] is None
        for pair in (symbol,symbol+"/USD","BTC/"+symbol):
            assert client.get("/v1/market/quote",params={"symbol":pair},headers=headers).status_code==409
    assert client.get("/v1/market/native/BTC",headers=headers).status_code==404
    r=client.get("/v1/market/quote",params={"symbol":"BTC/USD"},headers=headers)
    assert r.status_code==200 and r.json()["quotes"][0]["last"]=="123"


@pytest.mark.parametrize("pair", ["PTNUSD", "USDTWHZ", "prn usd", "BTC-PTN", "PRN_USDC"])
def test_reserved_alias(pair):
    from .native_pricing import reserved_pair
    assert reserved_pair(pair)


def test_venue_label_variants_are_not_independent():
    with pytest.raises(ValueError):
        analyze([trade("a","1","10","2"), trade(" A ","2","14","1")])


def test_quality_metrics_not_admission():
    r = analyze([trade("a","1","10","2"), trade("b","1","20","1")])
    assert r["largest_venue_notional_share"] == "0.5"
    assert r["venue_metrics"]["a"]["trade_count"] == 1
    assert Decimal(r["venue_dispersion_bps"]) > 0
    assert r["market_admission"] == "not_verified"
    assert r["market_price"] is None


def test_mislabeled_legacy_quote_cannot_escape_boundary(monkeypatch, tmp_path):
    token = "test-token-not-a-real-credential"
    monkeypatch.setenv("MARKET_DATA_RUNTIME_TOKEN", token)
    path = tmp_path / "market.sqlite3"
    monkeypatch.setenv("MARKET_DATA_STORE_PATH", str(path))
    store = MarketDataStore(path)
    store.put_quote(MarketQuote("test.source","TEST","crypto","ALIAS/USD",
                               "PTN","USD",None,None,Decimal("123"),
                               NOW.isoformat(),NOW.isoformat()))
    client = TestClient(app)
    headers = {"x-whalez-market-data-token": token}
    assert client.get("/v1/market/quote",params={"symbol":"ALIAS/USD"},
                      headers=headers).status_code == 409
    for symbol in ("PTN","PRN","WHZ"):
        r = client.get("/v1/market/native/"+symbol,headers=headers).json()
        assert r["market_price"] is None
        assert r["market_admission"] == "not_verified"
        assert len(r["unverified_requirements"]) == 6
