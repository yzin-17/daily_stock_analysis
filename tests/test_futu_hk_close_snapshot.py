from datetime import date, datetime, timezone
from io import BytesIO
from types import SimpleNamespace
from zipfile import ZipFile

from fastapi import FastAPI, testclient
from openpyxl import Workbook
import pandas as pd
import pytest

from api import thesis_ledger_market_hk_close_snapshot as endpoint
from data_provider.futu_hk_close_snapshot import read_futu_hk_close_snapshot
from data_provider.futu_market import FutuMarketError
from data_provider.hkex_close_reference import parse_hkex_reference

DAY = date(2026, 12, 7)
NOW = datetime(2026, 12, 7, 16, 37, tzinfo=timezone.utc)
ROUTE = "/api/v1/thesis-ledger/market/hk-close-snapshot"
AUTH = {"Authorization": "Bearer hk-close-test"}


def _workbook():
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "ListOfSecurities"
    sheet.append(["List of Securities"])
    sheet.append(["Updated as at 08/12/2026"])
    sheet.append(["Stock Code", "Category", "Sub-Category", "Trading Currency", "ISIN"])
    for row in (
        ["00700", "Equity", "Equity Securities (Main Board)", "HKD", "KYG875721634"],
        ["02800", "Exchange Traded Products", "Exchange Traded Funds", "HKD", "HK2800008867"],
        ["02899", "Exchange Traded Products", "Leveraged and Inverse", "HKD", None],
        ["00405", "Equity Trusts", "Real Estate Investment Trusts", "HKD", None],
        ["82800", "Exchange Traded Products", "Exchange Traded Funds", "RMB", "HK2800008867"],
    ):
        sheet.append(row)
    normal = BytesIO()
    workbook.save(normal)
    broken = BytesIO()
    with ZipFile(normal) as source, ZipFile(broken, "w") as target:
        for name in source.namelist():
            data = source.read(name)
            if name == "xl/worksheets/sheet1.xml":
                data = data.replace(b'dimension ref="A1:E8"', b'dimension ref="A1:E4"')
            target.writestr(name, data)
    return broken.getvalue()


def _quote(code, **overrides):
    return {"code": code, "update_time": "2026-12-07 16:08:01", "last_price": 11, "prev_close_price": 10,
            "volume": 100, "turnover": 1100, "suspension": False, "turnover_rate": 1.0,
            "equity_valid": True, "outstanding_shares": 10000, "trust_valid": True, "trust_outstanding_units": 10000,
            **overrides}


def _sdk(asset_type, quotes, *, listing_dates=None, market_state="CLOSED"):
    class QuoteContext:
        def __init__(self, **settings):
            self.closed = False

        def get_global_state(self):
            return 0, {"market_hk": market_state}

        def get_stock_basicinfo(self, market, stock_type):
            assert (market, stock_type) == ("HK", asset_type)
            return 0, pd.DataFrame([{"code": key, "stock_type": asset_type, "delisting": False,
                                     "listing_date": (listing_dates or {}).get(key, "1999-11-11")} for key in quotes])

        def get_market_snapshot(self, codes):
            return 0, pd.DataFrame([quotes[c] for c in codes])

        def close(self):
            self.closed = True

    context = QuoteContext()
    sdk = SimpleNamespace(RET_OK=0, OpenQuoteContext=lambda **_: context, Market=SimpleNamespace(HK="HK"),
                          SecurityType=SimpleNamespace(STOCK="STOCK", ETF="ETF"))
    return sdk, context


def test_workbook_reads_beyond_reported_dimensions_and_retains_counter_currency():
    workbook = _workbook()
    assert list(parse_hkex_reference(workbook, "STOCK")[1]) == ["00700.HK"]
    updated_on, etfs = parse_hkex_reference(workbook, "ETF")
    assert updated_on == date(2026, 12, 8)
    assert etfs == {"02800.HK": {"currency": "HKD", "isin": "HK2800008867"},
                    "82800.HK": {"currency": "CNY", "isin": "HK2800008867"}}


def test_close_retains_first_day_stock_trade_and_excludes_stale_and_future_quotes():
    codes = ["HK.00700", "HK.03364", "HK.00977", "HK.04333"]
    quotes = {code: _quote(code) for code in codes}
    quotes["HK.04333"]["update_time"] = "2026-12-04 16:00:00"
    dates = {"HK.00700": "1970-01-01", "HK.03364": DAY.isoformat(), "HK.00977": "2026-12-08"}
    sdk, context = _sdk("STOCK", quotes, listing_dates=dates)
    symbols = [code[3:] + ".HK" for code in codes] + ["04335.HK"]
    result = read_futu_hk_close_snapshot(sdk, "fixture.invalid", 11111, symbols, DAY, "STOCK", clock=lambda: NOW)
    listed, debut, stale = result["items"]
    assert listed["listingDate"] is None and listed["pctChange"] == "10.0"
    assert debut["hasTrade"] and debut["previousClose"] is None and debut["pctChange"] is None
    assert debut["amount"] == "1100" and debut["turnoverRatePct"] == "1.0"
    assert stale["tradingStatus"] == "stale" and stale["amount"] is None and stale["close"] is None
    assert result["listedAfterTradeDate"] == ["00977.HK"]
    assert result["missingFromFutuCatalog"] == ["04335.HK"]
    assert context.closed


@pytest.mark.parametrize("status,quoted_at", [("AFTERNOON", "2026-12-07 15:58:00"), ("CLOSED", "2026-12-08 16:08:00")])
def test_close_rejects_intraday_or_subsequent_snapshot(status, quoted_at):
    sdk, context = _sdk("STOCK", {"HK.00700": _quote("HK.00700", update_time=quoted_at)}, market_state=status)
    with pytest.raises(FutuMarketError) as captured:
        read_futu_hk_close_snapshot(sdk, "fixture.invalid", 11111, ["00700.HK"], DAY, "STOCK", clock=lambda: NOW)
    assert captured.value.code == "window_unavailable"
    assert context.closed


def test_hk_etf_endpoint_preserves_unrankable_turnover_and_directory_gaps(monkeypatch):
    sdk, _ = _sdk("ETF", {"HK.02800": _quote("HK.02800"), "HK.82800": _quote("HK.82800", trust_outstanding_units=0,
                                                                           turnover_rate=0)})
    credential = SimpleNamespace(config_version=1, source="control", values={"host": "fixture.invalid", "port": 11111})
    store = SimpleNamespace(provider_credential_snapshot=lambda _: credential,
                            provider_registry=lambda: [{"providerId": "futu", "enabled": True, "configVersion": 1}])
    adapter = SimpleNamespace(get_hk_close_snapshot=lambda symbols, day, asset_type: read_futu_hk_close_snapshot(
        sdk, "fixture.invalid", 11111, symbols, day, asset_type, clock=lambda: NOW))
    monkeypatch.setenv("THESIS_LEDGER_DSA_TOKEN", "hk-close-test")
    monkeypatch.setattr(endpoint, "multimarket_calendar_fact", lambda *_: {
        "holidays": [], "sessionOverrides": [], "sessions": [{"endMinute": 960}],
    })
    monkeypatch.setattr(endpoint, "ReadOnlyProbeStore", lambda: store)
    monkeypatch.setattr(endpoint, "FutuMarketAdapter", lambda **_: adapter)
    monkeypatch.setattr(endpoint, "read_hkex_reference", lambda asset_type: parse_hkex_reference(_workbook(), asset_type))
    app = FastAPI()
    app.include_router(endpoint.router, prefix="/api/v1/thesis-ledger")
    client = testclient.TestClient(app)
    body = {"tradeDate": DAY.isoformat(), "assetType": "ETF", "directorySymbols": ["02800.HK"]}
    assert client.post(ROUTE, json=body).status_code == 401
    reply = client.post(ROUTE, json=body, headers=AUTH)
    assert reply.status_code == 200
    assert reply.headers["Cache-Control"] == "no-store"
    data = reply.json()
    assert data["coverage"]["eligibleByField"] == {"pctChange": 2, "amount": 1, "turnoverRatePct": 1}
    assert data["coverage"]["missingFromLocalDirectory"] == ["82800.HK"]
    hkd, cny = data["items"]
    assert hkd["currency"] == "HKD" and hkd["turnoverRatePct"] == "1.0"
    assert cny["currency"] == "CNY" and cny["amount"] == "1100"
    assert cny["turnoverRatePct"] is None and cny["turnoverDenominator"] is None and cny["inLocalDirectory"] is False
    assert cny["isin"] == hkd["isin"]
