"""按欧洲央行同日欧元参考值生成后台估值汇率。"""

import csv
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

from data_provider.market_reference_public_common import PublicRead
from src.services.fx_rate_service import FX_MAX_AGE_DAYS

_CURRENCIES = ('CNY', 'HKD', 'USD')
_ECB_URL = 'https://data-api.ecb.europa.eu/service/data/EXR/D.USD+HKD+CNY.EUR.SP00.A'


def _reference_rates(data: bytes, start: date, end: date) -> tuple[date, dict[str, Decimal]]:
    by_date: dict[date, dict[str, Decimal]] = {}
    for row in csv.DictReader(data.decode('utf-8-sig').splitlines()):
        currency = row['CURRENCY']
        if (row['FREQ'], row['CURRENCY_DENOM'], row['EXR_TYPE'], row['EXR_SUFFIX']) != ('D', 'EUR', 'SP00', 'A'):
            raise ValueError('欧洲央行汇率序列口径不一致')
        observed = date.fromisoformat(row['TIME_PERIOD'])
        if currency not in _CURRENCIES or not start <= observed <= end:
            raise ValueError('欧洲央行汇率超出请求范围')
        rates = by_date.setdefault(observed, {})
        rate = Decimal(row['OBS_VALUE'])
        if currency in rates or not rate.is_finite() or rate <= 0:
            raise ValueError('欧洲央行汇率记录无效或重复')
        rates[currency] = rate
    if not by_date or set(by_date[max(by_date)]) != set(_CURRENCIES):
        raise ValueError('欧洲央行最新发布日缺少完整的三币种参考值')
    return max(by_date), by_date[max(by_date)]


def background_ecb_fx_rates(as_of: date) -> dict:
    start = as_of - timedelta(days=FX_MAX_AGE_DAYS)
    data = PublicRead(12).read(_ECB_URL, {
        'startPeriod': start.isoformat(), 'endPeriod': as_of.isoformat(), 'format': 'csvdata',
    })
    try:
        observed, eur_rates = _reference_rates(data, start, as_of)
    except (ValueError, KeyError, InvalidOperation) as error:
        raise ValueError('欧洲央行汇率回包缺少合格的同日参考值') from error
    fetched_at = datetime.now(timezone.utc).isoformat()
    return {
        'version': 1,
        'baseCurrency': 'CNY',
        'asOf': as_of.isoformat(),
        'fetchedAt': fetched_at,
        'maxAgeDays': FX_MAX_AGE_DAYS,
        'sourceEvidence': {
            'provider': 'ecb',
            'method': 'eur-cross',
            'sourceUrl': _ECB_URL,
            'rateDate': observed.isoformat(),
            'eurRates': {currency: str(rate) for currency, rate in eur_rates.items()},
        },
        'rates': [{
            'fromCurrency': currency,
            'toCurrency': 'CNY',
            'rate': float(eur_rates['CNY'] / eur_rates[currency]),
            'rateDate': observed.isoformat(),
            'provider': 'identity' if currency == 'CNY' else 'ecb-eur-cross',
            'fetchedAt': fetched_at,
            'freshness': 'delayed',
            'stale': False,
            'ageDays': (as_of - observed).days,
            'available': True,
        } for currency in _CURRENCIES],
    }
