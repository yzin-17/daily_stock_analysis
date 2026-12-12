"""港交所证券名单中的柜台分类、币种与基金身份。"""

from datetime import datetime
from io import BytesIO
import re
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException
import requests

HKEX_SECURITIES_URL = "https://www.hkex.com.hk/eng/services/trading/securities/securitieslists/ListOfSecurities.xlsx"


class HkexReferenceError(ValueError):
    pass


def parse_hkex_references(content, asset_types):
    try:
        workbook = load_workbook(BytesIO(content), read_only=True, data_only=True)
        try:
            sheet = workbook["ListOfSecurities"]
            # 港交所工作簿的 dimension 可能只涵盖开头几行。
            sheet.reset_dimensions()
            rows = sheet.values
            next(rows)
            heading = next(rows)[0]
            date_text = heading.removeprefix("Updated as at ")
            updated_on = datetime.strptime(date_text, "%d/%m/%Y").date()
            header = next(rows)
            fields = ("Stock Code", "Category", "Sub-Category", "Trading Currency", "ISIN")
            offsets = [header.index(field) for field in fields]
            securities = {kind: {} for kind in asset_types}
            for row in rows:
                code, category, subcategory, currency, isin = (row[offset] if offset < len(row) else None for offset in offsets)
                kind = "STOCK" if category == "Equity" else "ETF" if subcategory == "Exchange Traded Funds" else None
                if kind not in securities:
                    continue
                if not re.fullmatch(r"[0-9]{1,5}", str(code)) or not int(code):
                    raise ValueError("invalid counter")
                symbol = str(code).zfill(5) + ".HK"
                if symbol in securities[kind]:
                    raise ValueError("duplicate counter")
                if not re.fullmatch(r"[A-Z]{3}", str(currency)):
                    raise ValueError("invalid currency")
                securities[kind][symbol] = {"currency": "CNY" if currency == "RMB" else currency, "isin": isin or None}
            if any(not entries for entries in securities.values()):
                raise ValueError("empty universe")
            return updated_on, securities
        finally:
            workbook.close()
    except (AttributeError, BadZipFile, IndexError, InvalidFileException, KeyError, OSError, ParseError, StopIteration,
            TypeError, ValueError) as error:
        raise HkexReferenceError("港交所证券名单缺少可用的柜台分类或币种") from error


def parse_hkex_reference(content, asset_type):
    day, securities = parse_hkex_references(content, (asset_type,))
    return day, securities[asset_type]


def _download():
    try:
        with requests.get(HKEX_SECURITIES_URL, timeout=(3, 10)) as response:
            response.raise_for_status()
            return response.content
    except requests.RequestException as error:
        raise HkexReferenceError("港交所证券名单暂不可用") from error


def read_hkex_reference(asset_type):
    return parse_hkex_reference(_download(), asset_type)


def read_hkex_intraday_references():
    return parse_hkex_references(_download(), ("STOCK", "ETF"))
