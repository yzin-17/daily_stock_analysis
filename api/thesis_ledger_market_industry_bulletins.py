"""读取财联社电报两个窗口的原始证券关联。"""

from datetime import datetime, timedelta, timezone
import json
import re
from threading import Lock
from time import monotonic, sleep

from curl_cffi import requests
from fastapi import APIRouter, Depends, Response

from api.thesis_ledger_auth import _error, require_contract_token
from data_provider.market_flash_news import MAX_BYTES, cls_roll_url
from src.data_config import DataConfigurationError
from src.services.thesis_ledger_current_data_route import (
    CurrentDataRouteError, current_data_route_key, select_current_data_targets,
)
from src.services.thesis_ledger_feature_policy import feature_provider_epoch
from src.services.thesis_ledger_news_feed_contract_v1 import FEED_SCOPE_SYMBOL
from src.services.thesis_ledger_price_route_access import configured_data_route
from src.services.thesis_ledger_provider_runtime import get_thesis_ledger_runtime

router = APIRouter(dependencies=[Depends(require_contract_token)])
_reading = Lock()
_page_size = 50
_page_limit = 48


def _active_feed(runtime):
    store = runtime.store
    effective = store.effective_policy_v3()
    target = {"providerId": "cls", "upstreamSource": "cls-roll"}
    key = current_data_route_key("NEWS_FEED", "STOCK", FEED_SCOPE_SYMBOL)
    try:
        available = select_current_data_targets(effective, capability="NEWS_FEED",
                                                instrument_type="STOCK", symbol=FEED_SCOPE_SYMBOL)
    except CurrentDataRouteError:
        _error("not_admitted", "财联社快讯来源未启用", 503)
    if ("cls", "cls-roll") not in [entry[:2] for entry in available]:
        _error("not_admitted", "财联社快讯来源未启用", 503)
    credential = store.provider_credential_snapshot("cls")
    admission = runtime._current_market_v3_admission(key, target, credential_snapshot=credential)
    if not configured_data_route(key, target) and (not admission or admission.get("admissionState") != "admitted"):
        _error("not_admitted", "财联社快讯来源尚未准入", 503)
    return (effective["revision"], feature_provider_epoch(store, ["cls"]), credential, admission)


def _read_page(session, cursor, deadline):
    timeout = min(deadline - monotonic(), 8)
    if timeout <= 0:
        raise TimeoutError()
    reply = session.get(cls_roll_url(_page_size, cursor), headers={"Referer": "https://www.cls.cn/"},
                        timeout=timeout, allow_redirects=False, stream=True)
    try:
        if reply.status_code != 200:
            raise ValueError("source_rate_limited" if reply.status_code == 429 else "source_unavailable")
        body = bytearray()
        for chunk in reply.iter_content():
            if len(body) + len(chunk) > MAX_BYTES or monotonic() >= deadline:
                raise ValueError("source_response_limit")
            body.extend(chunk)
        payload = json.loads(body)
        rows = payload["data"]["roll_data"]
        if payload.get("code", 0) != 0 or not isinstance(rows, list) or len(rows) > _page_size:
            raise ValueError("invalid_source_page")
        return rows
    finally:
        reply.close()


def _bulletin(row):
    stamp = row["ctime"]
    code = row["id"]
    if type(stamp) is not int or type(code) is not int or stamp <= 0 or code <= 0:
        raise ValueError("invalid_source_item")
    title = str(row.get("title") or row.get("brief") or "财联社电报").strip()[:240] or "财联社电报"
    brief = str(row.get("brief") or "").strip()[:600]
    symbols = set()
    for item in row.get("stock_list") or []:
        match = re.fullmatch(r"(sh|sz)([0-9]{6})", str(item.get("StockID", "")).lower())
        if match:
            symbols.add(f"{match[2]}.{match[1].upper()}")
    return {
        "id": str(code), "publishedAt": datetime.fromtimestamp(stamp, timezone.utc).isoformat(),
        "title": title, "summary": brief if brief != title else "",
        "url": f"https://www.cls.cn/detail/{code}", "symbols": sorted(symbols),
    }


def read_industry_bulletins(as_of, read_page, pace=sleep):
    start = as_of - timedelta(days=2)
    upper = int(as_of.timestamp()) + 1
    deadline = monotonic() + 70
    articles = {}
    pages = 0
    issue = "page_limit"
    for page in range(_page_limit):
        try:
            if page:
                pace(1)
            rows = read_page(upper, deadline)
            if not rows:
                issue = "window_start_unverified"
                break
            stamps = [row["ctime"] for row in rows]
            if any(type(stamp) is not int or stamp >= upper for stamp in stamps) or stamps != sorted(stamps, reverse=True):
                issue = "source_order_changed"
                break
            # 游标为秒，保留上一页的末秒并按来源 ID 去重，避免漏计同秒条目。
            next_upper = stamps[-1] + 1
            if next_upper >= upper:
                issue = "source_cursor_stalled"
                break
            for row in rows:
                item = _bulletin(row)
                time = datetime.fromisoformat(item["publishedAt"])
                if start < time <= as_of:
                    prior = articles.setdefault(item["id"], item)
                    if prior != item:
                        raise ValueError("conflicting_source_item")
            pages += 1
            upper = next_upper
            if stamps[-1] < start.timestamp():
                issue = None
                break
        except (ValueError, KeyError, TypeError, OSError, OverflowError, requests.RequestsError) as error:
            issue = str(error) if type(error) is ValueError and re.fullmatch("[a-z_]+", str(error)) else "source_unavailable"
            break
    return {
        "providerId": "cls", "asOf": as_of.isoformat(), "observedAt": datetime.now(timezone.utc).isoformat(),
        "pages": pages, "issue": issue, "items": list(articles.values()),
    }


@router.get("/market/cn-industry-bulletins")
def industry_bulletins(asOf: datetime, response: Response):
    now = datetime.now(timezone.utc)
    if asOf.utcoffset() is None or not now - timedelta(days=30) <= asOf <= now:
        _error("invalid_request", "仅查询近 30 天内已发生的电报", 422)
    if not _reading.acquire(blocking=False):
        _error("upstream_unavailable", "正在读取财联社电报", 503)
    try:
        runtime = get_thesis_ledger_runtime()
        admitted = _active_feed(runtime)
        with requests.Session(impersonate="chrome") as session:
            result = read_industry_bulletins(asOf, lambda cursor, deadline: _read_page(session, cursor, deadline))
        if _active_feed(runtime) != admitted:
            _error("policy_changed", "电报读取期间来源策略发生变化", 409)
        response.headers["Cache-Control"] = "no-store"
        return result
    except DataConfigurationError:
        _error("configuration_failure", "财联社快讯来源配置暂不可读", 503)
    finally:
        _reading.release()
