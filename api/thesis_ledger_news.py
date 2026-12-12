"""固定新闻合同的认证 POST 入口。"""

from uuid import uuid4

from fastapi import APIRouter, Body, Depends, Response
from pydantic import ValidationError

from api.thesis_ledger_auth import require_contract_token
from api.thesis_ledger_market_cn_industry_snapshot import get_cn_industry_snapshot
from api.thesis_ledger_market_errors import market_data_error_v3
from src.services.thesis_ledger_cn_industry_news import IndustryNewsRequest, industry_members, read_industry_news
from src.services.thesis_ledger_news_contract_v1 import NewsRequest
from src.services.thesis_ledger_news_feed_contract_v1 import NewsFeedRequest
from src.services.thesis_ledger_news_gateway import execute_news_request


def build_news_router(get_runtime):
    router = APIRouter()

    def parse(payload, request_type):
        request_id = payload.get("requestId")
        if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 128:
            request_id = str(uuid4())
        try:
            return request_type.model_validate(payload)
        except ValidationError:
            market_data_error_v3("invalid_request", 422, request_id)

    @router.post("/market/news", dependencies=[Depends(require_contract_token)])
    def read_news(payload: dict = Body(...)):
        query = parse(payload, NewsRequest)
        return execute_news_request(get_runtime(), query).model_dump()

    @router.post("/market/news-feed", dependencies=[Depends(require_contract_token)])
    def read_feed(payload: dict = Body(...)):
        query = parse(payload, NewsFeedRequest)
        return execute_news_request(get_runtime(), query).model_dump()

    @router.post("/market/cn-industry-news", dependencies=[Depends(require_contract_token)])
    def read_cn_industry_news(response: Response, payload: dict = Body(...)):
        query = parse(payload, IndustryNewsRequest)
        snapshot = get_cn_industry_snapshot()
        label, members = industry_members(snapshot, query.industryCode)
        if not members or (query.symbol is not None and query.symbol not in members):
            market_data_error_v3("invalid_request", 422, query.requestId)
        response.headers["Cache-Control"] = "no-store"
        return read_industry_news(get_runtime(), query, snapshot, label, members)

    return router
