"""读取东方财富股吧公开总版的两个自然日样本。"""

from datetime import datetime, timedelta
from os import getenv
import re
from time import monotonic, sleep
from typing import Literal
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup
from fastapi import APIRouter, Depends, Query, Response
import requests

from api.thesis_ledger_auth import CONTRACT_VERSION, _error, require_contract_token
from api.thesis_ledger_market_xueqiu_sample import fetch_xueqiu_page, read_xueqiu_sample

router = APIRouter(dependencies=[Depends(require_contract_token)])
_TZ = ZoneInfo("Asia/Shanghai")
_ORIGIN = "https://guba.eastmoney.com"
_PAGES = 5
_POST_PATH = re.compile(r"/news,([a-z0-9]+),([1-9][0-9]{0,20})\.html", re.I)
_STOCK_BAR = re.compile(r"/list,([0-9]{6})\.html")
_CAIFUHAO = re.compile(r"/news/[0-9]{1,32}")


def _read_page(session, page, deadline):
    timeout = min(6, deadline - monotonic())
    if timeout <= 0:
        raise TimeoutError
    with session.get(
        f"{_ORIGIN}/o/default,0_{page}.html", headers={"User-Agent": "Mozilla/5.0"},
        timeout=timeout, stream=True, allow_redirects=False,
    ) as response:
        if response.status_code != 200:
            raise ValueError("source_unavailable")
        body = bytearray()
        for chunk in response.iter_content(65536):
            if monotonic() >= deadline or len(body) + len(chunk) > 2_000_000:
                raise ValueError("source_response_limit")
            body.extend(chunk)
    return bytes(body)


def _post(row, day):
    link = row.select_one("a.note[href]")
    forum = row.select_one("a.balink[href]")
    if link is None:
        return None
    url = urlsplit(urljoin(_ORIGIN, link["href"]))
    if url.scheme != "https":
        return None
    native = _POST_PATH.fullmatch(url.path) if url.netloc == "guba.eastmoney.com" else None
    external = url.netloc == "caifuhao.eastmoney.com" and _CAIFUHAO.fullmatch(url.path)
    if not native and not external:
        return None
    stock = None
    if native and forum:
        identity = urlsplit(urljoin(_ORIGIN, forum["href"]))
        matched = _STOCK_BAR.fullmatch(identity.path)
        if identity.netloc == "guba.eastmoney.com" and matched and matched[1] == native[1]:
            stock = matched[1]
    canonical = f"https://{url.netloc}{url.path}"
    title = str(link.get("title") or link.get_text(strip=True)).strip()[:240]
    return {"id": native[2] if native else canonical, "date": day, "stockCode": stock,
            "url": canonical, "title": title or "股吧帖子"}


def read_discussion_sample(observed_at, read_page, pace=sleep):
    today = observed_at.astimezone(_TZ).date()
    yesterday, previous = (today - timedelta(days=offset) for offset in (1, 2))
    dates = {label: day.isoformat() for day in (yesterday, previous)
             for label in (day.isoformat(), day.strftime("%m-%d"))}
    deadline = monotonic() + 28
    pages = rows = 0
    issue = None
    posts = {}
    for page in range(1, _PAGES + 1):
        try:
            if page > 1:
                pace(1)
            body = read_page(page, deadline)
            if not body:
                raise ValueError("source_page_unavailable")
            html = BeautifulSoup(body, "html.parser", from_encoding="utf-8")
            dates_on_page = html.select("li:has(cite.last) cite.date")
            if not dates_on_page:
                raise ValueError("source_page_unavailable")
            for stamp in dates_on_page:
                day = dates.get(stamp.get_text(strip=True))
                if day and (post := _post(stamp.find_parent("li"), day)):
                    posts.setdefault(post["id"], post)
            pages += 1
            rows += len(dates_on_page)
        except (ValueError, OSError, requests.RequestException):
            issue = "source_interrupted"
            break
    return {
        "contractVersion": CONTRACT_VERSION, "providerId": "eastmoney", "dataset": "guba-public-list",
        "observedAt": observed_at.isoformat(), "yesterday": yesterday.isoformat(), "previousDay": previous.isoformat(),
        "pages": pages, "pageLimit": _PAGES, "sourceRows": rows, "issue": issue, "items": list(posts.values()),
    }


@router.get("/market/cn-discussion-sample")
def discussion_sample(response: Response, source: Literal["eastmoney", "xueqiu"] = Query("eastmoney")):
    observed_at = datetime.now(_TZ)
    with requests.Session() as session:
        if source == "xueqiu":
            api_key = getenv("CN_OPEN_DATA_API_KEY", "").strip()
            if not api_key:
                _error("not_configured", "雪球讨论来源尚未配置 CnOpenData 凭据", 503)
            result = read_xueqiu_sample(
                observed_at, lambda params, deadline: fetch_xueqiu_page(session, api_key, params, deadline),
            )
        else:
            result = read_discussion_sample(observed_at, lambda page, deadline: _read_page(session, page, deadline))
    response.headers["Cache-Control"] = "no-store"
    return result
