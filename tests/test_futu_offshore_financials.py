from types import SimpleNamespace

import pandas as pd
import pytest

from data_provider.futu_market import FutuMarketError
from data_provider.futu_offshore_financials import read_futu_offshore_financials


class FinancialContext:
    def __init__(self, report_date, stock_type="STOCK"):
        self.report_date = report_date
        self.stock_type = stock_type
        self.requests = []
        self.closed = False

    def get_stock_basicinfo(self, _market, *, stock_type, code_list):
        assert stock_type == "STOCK"
        return 0, pd.DataFrame([{"code": code_list[0], "stock_type": self.stock_type}])

    def get_financials_statements(self, code, *, statement_type, financial_type, num):
        assert code == "HK.00700" and num == 5
        self.requests.append((statement_type, financial_type))
        rows = [] if (statement_type, financial_type) == (3, 3) else [{
            "fiscal_year": 2026, "financial_type": financial_type, "date_time_str": self.report_date,
            "currency_code": "CNY", "period_text": "2026/Q3", "item_list": [{"field_id": 5001, "data": 0}],
        }]
        return 0, {"report_list": rows}

    def get_financials_earnings_price_move(self, _symbol, *, period_count):
        assert period_count == 16
        return 0, pd.DataFrame([{"fiscal_year": 2026, "financial_type": 3, "pub_trading_day_str": "2026-11-18"}])

    def close(self):
        self.closed = True


def sdk_for(context):
    return SimpleNamespace(RET_OK=0, Market=SimpleNamespace(HK="HK"),
                           SecurityType=SimpleNamespace(STOCK="STOCK"), OpenQuoteContext=lambda **_: context)


@pytest.mark.parametrize("provider_end,official_end", [("2026-09-30", "2026-09-30"), ("2026-09-29", None)])
def test_keeps_point_in_time_and_missing_quarter_and_does_not_borrow_unmatched_disclosure(provider_end, official_end):
    context = FinancialContext(provider_end)
    result = read_futu_offshore_financials(sdk_for(context), "test", 11111, "00700.HK", 2026, 3)
    assert context.closed
    assert context.requests == [(2, 6), (1, 3), (1, 6), (3, 3), (3, 6)]
    assert result["statements"]["cashFlowQuarter"] is None
    assert result["statements"]["balanceSheet"]["periodKind"] == "point_in_time"
    assert result["statements"]["balanceSheet"]["values"]["assets"] == "0"
    assert result["statements"]["balanceSheet"]["futuReportEndDate"] == provider_end
    assert result["disclosure"]["officialReportEndDate"] == official_end
    assert result["disclosure"]["futuEarningsTradingDate"] == "2026-11-18"


def test_rejects_fund_identity_before_requesting_stock_financials():
    context = FinancialContext("2026-09-30", stock_type="ETF")
    with pytest.raises(FutuMarketError, match="只接受港美股票"):
        read_futu_offshore_financials(sdk_for(context), "test", 11111, "00700.HK", 2026, 3)
    assert context.requests == []
    assert context.closed
