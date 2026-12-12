"""读取 BaoStock 最近一期沪深行业分类及实际来源覆盖。"""

from datetime import date, datetime, timezone
import re
from zoneinfo import ZoneInfo

_FIELDS = {"updateDate", "code", "code_name", "industry", "industryClassification"}
_SHANGHAI = ZoneInfo("Asia/Shanghai")


def normalize_industry_snapshot(fields, rows, observed_at: datetime) -> dict:
    if len(set(fields)) != len(fields) or not _FIELDS.issubset(fields):
        raise ValueError("BaoStock 行业分类字段不完整")
    dates, classifications, symbols = set(), set(), set()
    observed_day = observed_at.astimezone(_SHANGHAI).date()
    items = []
    coverage = {
        "scope": "source_only",
        "sourceRows": len(rows),
        "byExchange": {"SH": 0, "SZ": 0},
        "classifiedByExchange": {"SH": 0, "SZ": 0},
        "unclassified": 0,
        "excludedOutsideScope": 0,
    }
    for values in rows:
        if len(values) != len(fields) or not all(isinstance(value, str) for value in values):
            raise ValueError("BaoStock 行业分类行格式无效")
        row = dict(zip(fields, values))
        identity = re.fullmatch(r"(sh|sz|bj)\.([0-9]{6})", row["code"])
        if identity is None or row["code"] in symbols:
            raise ValueError("BaoStock 行业分类包含无效或重复代码")
        symbols.add(row["code"])
        exchange, code = identity.groups()
        if exchange == "bj":
            coverage["excludedOutsideScope"] += 1
            continue
        updated_on = date.fromisoformat(row["updateDate"])
        name, industry, classification = (row[key].strip() for key in ("code_name", "industry", "industryClassification"))
        if updated_on > observed_day or not name or (industry and not classification):
            raise ValueError("BaoStock 行业分类的更新日期、名称或分类标准无效")
        dates.add(updated_on)
        if classification:
            classifications.add(classification)
        exchange = exchange.upper()
        coverage["byExchange"][exchange] += 1
        if industry:
            coverage["classifiedByExchange"][exchange] += 1
        else:
            coverage["unclassified"] += 1
        items.append({"symbol": f"{code}.{exchange}", "name": name, "industry": industry or None})

    if not items:
        raise RuntimeError("BaoStock 尚无沪深行业分类快照")
    if len(dates) != 1 or len(classifications) != 1:
        raise ValueError("BaoStock 行业截面的更新日期或分类标准不一致")
    return {
        "updatedOn": dates.pop().isoformat(),
        "classification": classifications.pop(),
        "source": {"providerId": "baostock", "dataset": "query_stock_industry", "observedAt": observed_at.isoformat()},
        "coverage": coverage,
        "items": sorted(items, key=lambda item: item["symbol"]),
    }


def read_industry_snapshot(adapter) -> dict:
    with adapter._baostock_session() as sdk:
        result = sdk.query_stock_industry()
        if result.error_code != "0":
            raise RuntimeError("BaoStock 行业分类暂不可用")
        rows = []
        while result.next():
            rows.append(result.get_row_data())
            if len(rows) > 12_000:
                raise ValueError("BaoStock 行业分类行数超过容量")
        # SDK 的下一页网络错误也可返回 False，并沿用上一完整页的成功码。
        if result.error_code != "0" or (rows and len(result.data) == int(result.per_page_count)):
            raise RuntimeError("BaoStock 行业分类分页未读完")
        return normalize_industry_snapshot(result.fields, rows, datetime.now(timezone.utc))
