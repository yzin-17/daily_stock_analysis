"""腾讯官方网页使用的沪深分钟 K 线，保留原生时间和缺失成交额。"""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pandas as pd
import requests
from data_provider.intraday_projection import cn_identity, project_intraday
from src.services.thesis_ledger_capability_contracts import CapabilityContractError


def project_payload(payload, query):
    code, exchange = cn_identity(query)
    identity = exchange.lower() + code
    try:
        if payload['code'] != 0:
            raise ValueError('upstream status')
        data = payload['data'][identity]
        if data['qt'][identity][2] != code:
            raise ValueError('security mismatch')
        values = data['m' + query.timeframe[:-1]]
        if not isinstance(values, list) or any(not isinstance(row, list) or len(row) < 6 for row in values):
            raise ValueError('minute rows')
        raw = pd.DataFrame([{'timestamp': pd.to_datetime(row[0], format='%Y%m%d%H%M', errors='raise'),
            'open': row[1], 'close': row[2], 'high': row[3], 'low': row[4], 'volume': row[5]} for row in values])
    except (KeyError, TypeError, ValueError, IndexError):
        raise CapabilityContractError('invalid_response', '腾讯分钟证券、周期或字段无效') from None
    return project_intraday(raw, query, 'tencent', convention='source-native', volume_unit='hand')


def fetch_minute_payload(query, context):
    if query.timeframe not in {'5m', '15m', '30m', '60m'}:
        raise CapabilityContractError('not_adapted', '腾讯分钟 K 线仅接入 5/15/30/60 分钟')
    code, exchange = cn_identity(query)
    response = requests.get('https://ifzq.gtimg.cn/appstock/app/kline/mkline',
        params={'param': exchange.lower() + code + ',m' + query.timeframe[:-1] + ',,320'},
        headers={'Referer': 'https://gu.qq.com/'}, timeout=context.timeout_seconds, allow_redirects=False)
    response.raise_for_status()
    return response.json()


def read_minute(query, context):
    return project_payload(fetch_minute_payload(query, context), query)


def collect_five_minute_closes(query, context, *, labels, finished_at=None):
    """为指定收线采一份独立的原生回执，并写入 DSA 的候选行情观察。"""
    from src.data.tencent_minute_postgres import record_observation

    if query.instrument_type != 'STOCK' or query.timeframe != '5m':
        raise ValueError('腾讯收线确认仅接受五分钟股票请求')
    now = finished_at or (lambda: datetime.now(timezone.utc))
    cn_identity(query)
    labels = tuple(labels)
    zone = ZoneInfo('Asia/Shanghai')
    if not labels or any(label.utcoffset() is None or not query.start <= label.astimezone(zone).date().isoformat()
                         <= query.end for label in labels):
        raise ValueError('待确认的收线必须在本次请求的日期窗口内')
    try:
        result = read_minute(query, context)
    except (requests.RequestException, CapabilityContractError):
        record_observation(query.symbol, now(), None, dict.fromkeys(labels))
        raise
    by_time = {datetime.fromisoformat(row.timestamp): row for row in result.rows}
    return record_observation(query.symbol, now(), max(by_time),
                              {label: by_time.get(label) for label in labels})
