"""通过 CnOpenData 读取两个自然日同一时段的雪球股票讨论。"""

from datetime import datetime, time, timedelta
from html import unescape
import json
import re
from time import monotonic
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
import requests

from api.thesis_ledger_auth import CONTRACT_VERSION

_TZ = ZoneInfo("Asia/Shanghai")
_URL = "https://apiopendata.com/api/xueqiu_posts"
_START = time(10)
_END = time(10, 1)
_PAGE_LIMIT = 2
_PAGE_SIZE = 200
_ID = re.compile(r"[1-9][0-9]{0,23}")
_SYMBOL = re.compile(r"(SH|SZ)([0-9]{6})")


def fetch_xueqiu_page(session, api_key, params, deadline):
    timeout = min(6, deadline - monotonic())
    if timeout <= 0:
        raise TimeoutError
    with session.get(
        _URL, params=params, headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
        timeout=timeout, stream=True, allow_redirects=False,
    ) as response:
        if response.status_code != 200:
            raise ValueError("source_unavailable")
        body = bytearray()
        for chunk in response.iter_content(65536):
            if monotonic() >= deadline or len(body) + len(chunk) > 2_000_000:
                raise ValueError("source_response_limit")
            body.extend(chunk)
    return json.loads(body)


def _normalize_post(row, day, first_ms, last_ms):
    if not isinstance(row, dict) or row.get("discuss_type") != "stock-discuss":
        raise ValueError("invalid_discussion")
    post_id, author_id = str(row.get("id")), str(row.get("user_id"))
    published = str(row.get("create_time"))
    if (not _ID.fullmatch(post_id) or not _ID.fullmatch(author_id) or
            not re.fullmatch(r"[0-9]{13}", published) or not first_ms <= int(published) <= last_ms):
        raise ValueError("invalid_discussion_identity_or_time")
    stock = _SYMBOL.fullmatch(str(row.get("stock_code")).upper())
    content = row.get("content")
    title = content if isinstance(content, str) else ""
    if "<" in title:
        title = BeautifulSoup(title, "html.parser").get_text(" ", strip=True)
    else:
        title = unescape(title)
    return {
        "id": post_id, "date": day.isoformat(), "stockCode": f"{stock[2]}.{stock[1]}" if stock else None,
        "url": f"https://www.xueqiu.com/{author_id}/{post_id}", "title": " ".join(title.split())[:120] or "雪球讨论",
    }


def read_xueqiu_sample(observed_at, read_page):
    today = observed_at.astimezone(_TZ).date()
    previous, yesterday = today - timedelta(days=2), today - timedelta(days=1)
    deadline = monotonic() + 24
    issues = set()
    posts = {}
    pages = rows = 0
    for day in (previous, yesterday):
        first_ms = int(datetime.combine(day, _START, _TZ).timestamp() * 1000)
        last_ms = int(datetime.combine(day, _END, _TZ).timestamp() * 1000) - 1
        for page in range(1, _PAGE_LIMIT + 1):
            try:
                data = read_page({
                    "create_time_start": first_ms, "create_time_end": last_ms, "discuss_type": "stock-discuss",
                    "page": page, "pageSize": _PAGE_SIZE,
                }, deadline)
                if not isinstance(data, dict) or data.get("success") is not True:
                    raise ValueError("source_unavailable")
                items = data.get("data")
                if not isinstance(items, list) or len(items) > _PAGE_SIZE:
                    raise ValueError("invalid_discussion_page")
                normalized = [_normalize_post(row, day, first_ms, last_ms) for row in items]
            except (ValueError, OSError, requests.RequestException):
                issues.add("source_interrupted")
                break
            for post in normalized:
                posts.setdefault(post["id"], post)
            pages += 1
            rows += len(items)
            if len(items) < _PAGE_SIZE:
                break
        else:
            issues.add("page_limit_reached")
    issue = next((code for code in ("source_interrupted", "page_limit_reached") if code in issues), None)
    return {
        "contractVersion": CONTRACT_VERSION, "providerId": "cnopendata", "dataset": "xueqiu-posts",
        "observedAt": observed_at.isoformat(), "yesterday": yesterday.isoformat(), "previousDay": previous.isoformat(),
        "windowStart": _START.strftime("%H:%M"), "windowEnd": _END.strftime("%H:%M"),
        "pages": pages, "pageLimit": _PAGE_LIMIT, "sourceRows": rows, "issue": issue, "items": list(posts.values()),
    }
