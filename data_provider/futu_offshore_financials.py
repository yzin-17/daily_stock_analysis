"""读取富途港美股票三表，按财季和报表范围保留来源口径。"""

from datetime import date, datetime, timezone
from decimal import Decimal
import re

from .futu_market import FutuMarketError, _unique_row, futu_security


# 富途科目编号按市场和报表类型解释，同一编号可对应不同科目。
FIELDS = {
    "HK": {
        1: {"revenue": 5001, "netProfit": 5045, "parentProfit": 5051, "basicEps": 5054},
        2: {"assets": 5001, "liabilities": 5060, "parentEquity": 5110},
        3: {"operating": 5001, "investing": 5069, "financing": 5086},
    },
    "US": {
        1: {"revenue": 8001, "netProfit": 8037, "parentProfit": 8043, "basicEps": 8047},
        2: {"assets": 8001, "liabilities": 8048, "parentEquity": 8085},
        3: {"operating": 8015, "investing": 8042, "financing": 8056},
    },
}
CUMULATIVE = {1: 1, 2: 5, 3: 6, 4: 7}

# 单期核对的正式披露。匹配证券、财年、财季和已核对的富途期末。
OFFICIAL_DISCLOSURES = {
    ("00700.HK", 2026, 3): {
        "futuEndDate": "2026-09-30",
        "officialReportEndDate": "2026-09-30",
        "earningsPublishedDate": "2026-11-18",
        "earningsUrl": "https://www.hkexnews.hk/listedco/listconews/sehk/2026/1118/2026111800449_c.pdf",
        "filingDate": None,
        "filingUrl": None,
    },
    ("AAPL.US", 2026, 3): {
        "futuEndDate": "2026-06-26",
        "officialReportEndDate": "2026-06-27",
        "earningsPublishedDate": "2026-07-30",
        "earningsUrl": "https://www.apple.com/newsroom/2026/07/apple-reports-third-quarter-results/",
        "filingDate": "2026-07-31",
        "filingUrl": "https://www.sec.gov/Archives/edgar/data/320193/000032019326000020/0000320193-26-000020-index.htm",
    },
}


def _source_date(value):
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return None
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        return None


def _decimal_text(value):
    if value is None:
        return None
    if type(value) not in (int, float):
        raise FutuMarketError("invalid_response", "富途财报科目值格式无效")
    decimal = Decimal(str(value))
    if not decimal.is_finite():
        raise FutuMarketError("invalid_response", "富途财报科目值无效")
    return format(decimal, "f")


def _statement(context, sdk, code, fields, fiscal_year, table, selector, period_kind):
    status, payload = context.get_financials_statements(code, statement_type=table,
                                                       financial_type=selector, num=5)
    if status != sdk.RET_OK:
        raise FutuMarketError("upstream_failure", "富途财报读取失败，请核对 OpenD 或数据权限")
    reports = payload.get("report_list") if isinstance(payload, dict) else None
    if not isinstance(reports, list) or any(not isinstance(row, dict) for row in reports):
        raise FutuMarketError("invalid_response", "富途财报回包格式无效")
    candidates = [row for row in reports if row.get("fiscal_year") == fiscal_year
                  and row.get("financial_type") == selector]
    if not candidates:
        return None
    if len(candidates) != 1:
        raise FutuMarketError("invalid_response", "富途财报包含多个同口径报表")
    report = candidates[0]
    period_end = _source_date(report.get("date_time_str"))
    currency = report.get("currency_code")
    label = report.get("period_text")
    items = report.get("item_list")
    if (not period_end or not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency)
            or not isinstance(label, str) or not label.strip() or not isinstance(items, list)):
        raise FutuMarketError("invalid_response", "富途财报缺少有效期末、报表标签或原币")
    seen = {}
    for item in items:
        if not isinstance(item, dict) or type(item.get("field_id")) is not int:
            raise FutuMarketError("invalid_response", "富途财报科目标识无效")
        field_id = item["field_id"]
        if field_id not in fields.values():
            continue
        if field_id in seen:
            raise FutuMarketError("invalid_response", "富途财报含重复科目")
        seen[field_id] = _decimal_text(item.get("data"))
    amounts = {key: seen.get(field_id) for key, field_id in fields.items()}
    if not any(value is not None for value in amounts.values()):
        return None
    return {"periodKind": period_kind, "futuReportEndDate": period_end, "futuPeriodLabel": label,
            "futuFinancialType": selector, "currency": currency, "amountUnit": "currency_unit",
            "values": amounts}


def _earnings_trading_date(context, sdk, code, fiscal_year, quarter):
    status, history = context.get_financials_earnings_price_move(code, period_count=16)
    if status != sdk.RET_OK or not hasattr(history, "to_dict"):
        return None
    dates = {_source_date(entry.get("pub_trading_day_str")) for entry in history.to_dict(orient="records")
             if entry.get("fiscal_year") == fiscal_year and entry.get("financial_type") == quarter}
    return next(iter(dates)) if len(dates) == 1 else None


def read_futu_offshore_financials(sdk, host, port, symbol, fiscal_year, quarter):
    code, market, _ = futu_security(symbol)
    if market not in FIELDS or quarter not in CUMULATIVE:
        raise FutuMarketError("invalid_request", "财报读取须指定港美证券和有效财季")
    cumulative = CUMULATIVE[quarter]
    cumulative_kind = "full_year" if quarter == 4 else "year_to_date"
    context = sdk.OpenQuoteContext(host=host, port=port)
    try:
        identity = _unique_row(*context.get_stock_basicinfo(
            getattr(sdk.Market, market), stock_type=sdk.SecurityType.STOCK, code_list=[code],
        ), sdk, code)
        if identity.get("stock_type") != "STOCK":
            raise FutuMarketError("invalid_request", "财报入口只接受港美股票")

        def read(table, selector, period_kind):
            return _statement(context, sdk, code, FIELDS[market][table], fiscal_year, table, selector, period_kind)

        balance_selector = cumulative if market == "HK" else quarter
        balance = read(2, balance_selector, "point_in_time")
        other_balance = quarter if market == "HK" else cumulative
        if balance is None and other_balance != balance_selector:
            balance = read(2, other_balance, "point_in_time")
        statements = {
            "balanceSheet": balance,
            "incomeQuarter": read(1, quarter, "single_quarter"),
            "incomeCumulative": read(1, cumulative, cumulative_kind) if quarter > 1 else None,
            "cashFlowQuarter": read(3, quarter, "single_quarter"),
            "cashFlowCumulative": read(3, cumulative, cumulative_kind) if quarter > 1 else None,
        }
        report_ends = {row["futuReportEndDate"] for row in statements.values() if row is not None}
        if not report_ends:
            raise FutuMarketError("not_found", "富途本次读取没有选定财季的可用三表")
        futu_release = _earnings_trading_date(context, sdk, code, fiscal_year, quarter)
    finally:
        context.close()

    evidence = OFFICIAL_DISCLOSURES.get((symbol, fiscal_year, quarter))
    if evidence and not report_ends <= {evidence["futuEndDate"], evidence["officialReportEndDate"]}:
        evidence = None
    official = {key: (evidence or {}).get(key) for key in (
        "officialReportEndDate", "earningsPublishedDate", "earningsUrl", "filingDate", "filingUrl",
    )}
    return {
        "symbol": symbol, "market": market, "fiscalYear": fiscal_year, "fiscalQuarter": quarter,
        "source": {"providerId": "futu", "dataset": "financial-statements",
                   "observedAt": datetime.now(timezone.utc).isoformat()},
        "disclosure": {**official, "futuEarningsTradingDate": futu_release},
        "basicEpsUnit": "currency_per_share",
        "statements": statements,
    }
