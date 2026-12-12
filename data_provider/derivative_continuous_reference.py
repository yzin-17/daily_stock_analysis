"""同花顺主连目录及同源品种到当前主力的关联。"""

from dataclasses import dataclass
from datetime import datetime, timezone
import re

from src.services.thesis_ledger_capability_contracts import CapabilityContractError

from .derivative_contract_reference import (
    ContractIdentity,
    ContractReference,
    hithink_source_time,
    read_hithink_reference_data,
)
from .market_reference_projection import day, require


_BASE = 'https://fuyao.aicubes.cn/api/futures/contracts/'
_CONTINUOUS_URL = _BASE + 'main-continuous-list'
_MAIN_URL = _BASE + 'main-list'
_LIST_URL = _BASE + 'list'
_SUFFIXES = {'CFFEX': 'CFE', 'CZCE': 'CZC', 'DCE': 'DCE', 'GFEX': 'GFE', 'INE': 'INE', 'SHFE': 'SHF'}
CONTINUOUS_EXCHANGES = frozenset(_SUFFIXES)
_MAIN_FIELDS = ('ticker', 'variety_code', 'list_date', 'last_trade_date', 'last_delivery_date')


@dataclass(frozen=True)
class ContinuousContractIdentity(ContractIdentity):
    product_code: str = ''
    provider_ticker: str = ''
    main_contract_source_code: str | None = None


def _unique(rows, *keys):
    lookup = {}
    for row in rows:
        key = tuple(row[field] for field in keys)
        require(all(isinstance(part, str) and bool(part) for part in key) and key not in lookup,
                '同花顺主连目录的来源身份缺失或重复')
        lookup[key] = row
    return lookup


def _contract_pages(read, api_key):
    rows, stamps, totals = [], [], set()
    for offset in (0, 1000, 2000):
        snapshot = read_hithink_reference_data(read, api_key, _LIST_URL, {'limit': 1000, 'offset': offset})
        items = snapshot['item']
        require(len(items) <= 1000, '同花顺期货基础资料单页数量不符')
        rows.extend(items)
        stamps.append(snapshot['timestamp'])
        if snapshot.get('total') is not None:
            totals.add(snapshot['total'])
        if len(items) < 1000:
            if totals and totals != {len(rows)}:
                raise CapabilityContractError('insufficient_coverage', '同花顺期货基础资料分页未取尽')
            return _unique(rows, 'exchange_code', 'thscode'), stamps
    raise CapabilityContractError('insufficient_coverage', '同花顺期货基础资料分页未取尽')


def _main_query_code(product, exchange, row):
    if row is None:
        return None
    ticker = row['ticker'].upper()
    dates = day(row['last_delivery_date']) or day(row['last_trade_date'])
    require(dates is not None and bool(re.fullmatch(re.escape(product) + r'[0-9]{3,4}', ticker)),
            '同花顺主力合约的代码或交易日期不符')
    month = dates[2:7].replace('-', '')
    if exchange == 'CZCE' and ticker == product + month[1:]:
        return product + month
    require(ticker == product + month, '同花顺主力合约的代码与合约月不符')
    return ticker


def _contracts(exchange, continuous, main, base):
    results = []
    for (row_exchange, source_code), row in continuous.items():
        if row_exchange != exchange:
            continue
        pattern = r'[A-Z0-9_]+\.' + _SUFFIXES[exchange]
        entry = base.get((exchange, source_code))
        require(entry is not None and re.fullmatch(pattern, source_code) is not None,
                '同花顺主连完整代码在合约基础资料中缺失')
        product = entry['variety_code']
        require(re.fullmatch(r'[A-Z]{1,2}', product) is not None and row['variety_code'] in (None, product)
                and row['ticker'].upper() == entry['ticker'].upper() and bool(row['name'].strip()),
                '同花顺主连代码与品种身份不一致')
        target = main.get((exchange, product))
        if target is not None:
            listed = base.get((exchange, target['thscode']))
            require(listed is not None and re.fullmatch(pattern, target['thscode']) is not None
                    and all(target[field] == listed[field] for field in _MAIN_FIELDS),
                    '同花顺主力合约与合约基础资料不一致')
        results.append(ContinuousContractIdentity(
            exchange, 'continuous', source_code, source_code, row['name'].strip(), None,
            underlying=_main_query_code(product, exchange, target), product_code=product,
            provider_ticker=row['ticker'], main_contract_source_code=target['thscode'] if target else None,
        ))
    return tuple(sorted(results, key=lambda row: row.source_code))


def read_hithink_continuous_reference(exchange, read, api_key):
    series = read_hithink_reference_data(read, api_key, _CONTINUOUS_URL, {})
    current = read_hithink_reference_data(read, api_key, _MAIN_URL, {})
    base, stamps = _contract_pages(read, api_key)
    if len(set(stamps)) > 1:
        second, second_stamps = _contract_pages(read, api_key)
        if base != second:
            raise CapabilityContractError('snapshot_changed', '同花顺期货基础资料两轮回包内容不同')
        stamps.extend(second_stamps)
    rows = _contracts(exchange, _unique(series['item'], 'exchange_code', 'thscode'),
                      _unique(current['item'], 'exchange_code', 'variety_code'), base)
    require(bool(rows), '同花顺没有该交易所的主连合约')
    observed = tuple(hithink_source_time(stamp) for stamp in sorted({*stamps, series['timestamp'], current['timestamp']}))
    return ContractReference(
        'hithink-main-continuous-reference', _CONTINUOUS_URL, None, datetime.now(timezone.utc).isoformat(), rows,
        supporting_source_urls=(_MAIN_URL, _LIST_URL), source_observed_at=hithink_source_time(current['timestamp']),
        source_page_observed_at=observed,
    )
