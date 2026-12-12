"""读取可按同花顺目录确认身份的概念异动解读。"""

from datetime import datetime, timedelta, timezone
import re
from threading import Lock
from urllib.parse import parse_qs, urlsplit

from fastapi import APIRouter, Depends, Response
import requests

from api.thesis_ledger_auth import _error, require_contract_token
from api.thesis_ledger_market_cn_overview import _credential, _stable_response
from data_provider.futu_cn_turnover import CN_ZONE
from src.services.thesis_ledger_hithink_quote import HiThinkQuoteError, HiThinkSnapshotAdapter
from src.services.thesis_ledger_probe_store import ReadOnlyProbeStore

router = APIRouter(dependencies=[Depends(require_contract_token)])
_acquisition = Lock()
_CODE = re.compile(r"[0-9]{6}\.TI")


def read_concept_catalog(catalog):
    rows = catalog.get("item")
    if not isinstance(rows, list) or not 1 <= len(rows) <= 2000:
        raise HiThinkQuoteError("invalid_response", "同花顺概念目录无效")
    boards = {}
    for row in rows:
        code = row.get("thscode") if isinstance(row, dict) else None
        name = row.get("name") if isinstance(row, dict) else None
        if (not isinstance(code, str) or not _CODE.fullmatch(code) or code in boards
                or not isinstance(name, str) or not name.strip() or len(name.strip()) > 120):
            raise HiThinkQuoteError("invalid_response", "同花顺概念目录身份无效")
        boards[code] = name.strip()
    return boards


def _link_code(link):
    if not isinstance(link, str) or len(link) > 2048:
        return None
    parts = urlsplit(link)
    if (parts.scheme, parts.netloc, parts.path) != ("https", "flow.10jqka.com.cn", "/app/anomaly_analysis/"):
        return None
    codes = parse_qs(parts.query).get("thsHqCode", [])
    if len(codes) != 1 or not re.fullmatch(r"[A-Z0-9._-]{1,24}", codes[0]):
        return None
    return f"{codes[0]}.TI"


def read_concept_events(catalog, raw, as_of):
    boards = read_concept_catalog(catalog)
    rows, truncated = raw.get("items"), raw.get("was_truncated")
    if not isinstance(rows, list) or len(rows) > 5000 or type(truncated) is not bool:
        raise HiThinkQuoteError("invalid_response", "同花顺异动解读列表或截断字段无效")
    start = as_of - timedelta(days=2)
    events = {}
    unresolved = 0
    for row in rows:
        if not isinstance(row, dict):
            raise HiThinkQuoteError("invalid_response", "同花顺异动解读记录无效")
        if row.get("domain") != "INDEX":
            continue
        link = row.get("link_url")
        code = _link_code(link)
        if code not in boards:
            if code is None:
                unresolved += 1
            continue
        stamp = row.get("first_publish_time")
        if type(stamp) is not int or not 0 < stamp <= 4_102_444_800_000:
            unresolved += 1
            continue
        published = datetime.fromtimestamp(stamp / 1000, tz=timezone.utc)
        if not start < published <= as_of:
            continue
        event_id = row.get("analysis_id")
        if not isinstance(event_id, str) or not re.fullmatch(r"[0-9]{1,32}", event_id):
            unresolved += 1
            continue
        label = row.get("tag_name")
        title = label.strip()[:120] if isinstance(label, str) and label.strip() else "异动解读"
        event = {"id": event_id, "conceptCode": code, "title": title, "url": link,
                 "publishedAt": published.isoformat()}
        if event_id in events and events[event_id] != event:
            raise HiThinkQuoteError("invalid_response", "同花顺异动解读标识重复且内容冲突")
        events[event_id] = event
    return {"providerId": "hithink", "dataset": "anomaly-analysis", "asOf": as_of.isoformat(),
            "observedAt": datetime.now(timezone.utc).isoformat(), "truncated": truncated,
            "unresolvedIndexRows": unresolved,
            "concepts": [{"code": code, "label": name} for code, name in sorted(boards.items())],
            "events": sorted(events.values(), key=lambda value: (value["publishedAt"], value["id"]), reverse=True)}


@router.get("/market/cn-concept-events")
def cn_concept_events(asOf: datetime, response: Response):
    now = datetime.now(timezone.utc)
    if asOf.utcoffset() is None or not now - timedelta(days=30) <= asOf <= now:
        _error("invalid_request", "请查询近 30 天内已发生的异动解读", 422)
    if not _acquisition.acquire(blocking=False):
        _error("upstream_unavailable", "同花顺板块异动解读正在读取", 503)
    try:
        store = ReadOnlyProbeStore()
        credential = _credential(store, "hithink")
        end = asOf.astimezone(CN_ZONE).date()
        start = (asOf - timedelta(days=2)).astimezone(CN_ZONE).date()
        with requests.Session() as session:
            adapter = HiThinkSnapshotAdapter(api_key=credential.values.get("apiKey"), http_get=session.get)
            result = read_concept_events(adapter.fetch_concept_catalog(),
                                         adapter.fetch_market_anomalies(start.isoformat(), end.isoformat()), asOf)
        return _stable_response(store, "hithink", credential, response, result)
    except (HiThinkQuoteError, ValueError) as error:
        _error(getattr(error, "code", "invalid_response"), "同花顺概念异动解读暂不可读", 503)
    finally:
        _acquisition.release()
