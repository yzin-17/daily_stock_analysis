"""Nasdaq Trader 美国挂牌参考名单及可识别的证券分类。"""

import csv
from datetime import datetime
import re
from zoneinfo import ZoneInfo

import requests

US_ZONE = ZoneInfo("America/New_York")
DIRECTORY_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/"
DIRECTORY_FILES = {"nasdaqlisted.txt": "Symbol", "otherlisted.txt": "ACT Symbol"}
ADR_NAME = re.compile(r"\b(?:american deposit[ao]ry (?:shares?|receipts?)|adrs?|adss?)\b", re.I)
EQUITY_NAME = re.compile(
    r"\b(?:(?:common|ordinary|ord|capital) (?:shares?|stock)|class [A-Z] shares?|"
    r"new york registry shares?|subordinate voting shares?)\b", re.I,
)
OTHER_SECURITY_NAME = re.compile(
    r"\b(?:warrants?|rights|notes|debentures?|certificates|preferred (?:stock|shares?|units)|"
    r"units(?:,? each| consisting| of beneficial interest|$)|exchange.traded|closed.end fund)\b", re.I,
)
NOTE_NAME = re.compile(r"\b(?:ETNs?|exchange.traded notes?|index plus trust certificates|senior notes?)\b", re.I)


class NasdaqReferenceError(ValueError):
    pass


def _classification(symbol, name, etf_flag):
    if etf_flag == "Y":
        if NOTE_NAME.search(name) and not re.search(r"\bETF$", name, re.I):
            return "non_etf_product"
        return "ETF"
    description = name.rsplit(" - ", 1)[-1]
    adr = ADR_NAME.search(description)
    if OTHER_SECURITY_NAME.search(description) and not (adr and "preferred" in description.lower()):
        return "other"
    # Nasdaq 的 TSM 挂牌名称没有证券类型，发行人明确确认这是纽约挂牌 ADS。
    if adr or EQUITY_NAME.search(description) or (symbol == "TSM" and name == "Taiwan Semiconductor Manufacturing Company Ltd."):
        return "STOCK"
    return "unclassified_stock_name"


def parse_nasdaq_close_reference(files):
    securities = {"STOCK": {}, "ETF": {}}
    excluded = {"non_etf_product": [], "unclassified_stock_name": []}
    generated = {}
    seen = set()
    try:
        for filename, key in DIRECTORY_FILES.items():
            lines = files[filename].splitlines()
            footer = re.fullmatch(r"File Creation Time: (\d{10}:\d{2})\|*", lines[-1])
            if not footer:
                raise ValueError("missing file timestamp")
            generated[filename] = datetime.strptime(footer[1], "%m%d%Y%H:%M").replace(tzinfo=US_ZONE)
            records = csv.DictReader(lines[:-1], delimiter="|")
            if not {key, "Test Issue", "ETF", "Security Name"} <= set(records.fieldnames or ()):
                raise ValueError("missing required columns")
            for row in records:
                if row["Test Issue"] == "Y" or row.get("NextShares") == "Y":
                    continue
                symbol, name = row[key], row["Security Name"]
                if not symbol or not name or row["Test Issue"] != "N" or row["ETF"] not in {"Y", "N"}:
                    raise ValueError("invalid directory row")
                if symbol in seen:
                    raise ValueError("duplicate symbol")
                seen.add(symbol)
                name = name.strip()
                kind = _classification(symbol, name, row["ETF"])
                if kind in securities:
                    aliases = list(dict.fromkeys(filter(None, (symbol, row.get("CQS Symbol"), row.get("NASDAQ Symbol")))))
                    securities[kind][symbol] = {"name": name, "aliases": aliases,
                                                 "listingExchange": row.get("Exchange", "NASDAQ")}
                elif kind in excluded:
                    excluded[kind].append({"symbol": symbol, "name": name})
        if not all(securities.values()):
            raise ValueError("empty reference")
        return {"securities": securities, "generated": generated, "excluded": excluded}
    except (IndexError, KeyError, TypeError, ValueError, csv.Error) as error:
        raise NasdaqReferenceError("Nasdaq Trader 名单无法核对挂牌分类或生成时间") from error


def read_nasdaq_close_reference():
    files = {}
    try:
        for filename in DIRECTORY_FILES:
            with requests.get(DIRECTORY_URL + filename, timeout=(3, 10)) as response:
                response.raise_for_status()
                files[filename] = response.content.decode("utf-8-sig")
    except (requests.RequestException, UnicodeError) as error:
        raise NasdaqReferenceError("Nasdaq Trader 挂牌名单暂不可用") from error
    return parse_nasdaq_close_reference(files)
