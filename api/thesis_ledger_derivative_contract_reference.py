"""衍生品合约目录的单来源读取入口。"""

from dataclasses import asdict
from datetime import date, datetime
from threading import Lock
from typing import Annotated, Literal
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query, Response
from openpyxl.utils.exceptions import InvalidFileException
from pydantic.alias_generators import to_camel

from api.thesis_ledger_auth import CONTRACT_VERSION, _error, require_contract_token
from data_provider.derivative_continuous_reference import CONTINUOUS_EXCHANGES, read_hithink_continuous_reference
from data_provider.derivative_contract_reference import (
    HITHINK_COMMODITY_OPTION_EXCHANGES,
    read_cffex_contract_reference,
    read_czce_contract_reference,
    read_gfex_contract_reference,
    read_hithink_dce_futures_reference,
    read_hithink_commodity_options_reference,
    read_ine_contract_reference,
    read_shfe_contract_reference,
    read_sse_option_contract_reference,
    read_szse_option_contract_reference,
)
from data_provider.market_reference_public_common import PublicRead
from src.services.thesis_ledger_capability_contracts import CapabilityContractError
from src.services.thesis_ledger_current_data_route import CurrentDataRouteError
from src.services.thesis_ledger_feature_policy import feature_provider_epoch

router = APIRouter(dependencies=[Depends(require_contract_token)])
_dated_readers = {
    'CFFEX': read_cffex_contract_reference,
    'CZCE': read_czce_contract_reference,
    'SHFE': read_shfe_contract_reference,
    'INE': read_ine_contract_reference,
}
_current_readers = {
    'GFEX': read_gfex_contract_reference,
    'SSE': read_sse_option_contract_reference,
    'SZSE': read_szse_option_contract_reference,
}
_source_locks = {source: Lock() for source in (*_dated_readers, *_current_readers, 'DCE', 'continuous')}
_china_clock = ZoneInfo('Asia/Shanghai')


def _read_hithink_reference(read, exchange, kind):
    from src.services.thesis_ledger_provider_runtime import get_thesis_ledger_runtime

    store = get_thesis_ledger_runtime().store
    epoch = feature_provider_epoch(store, ['hithink'])
    if not epoch['hithink'][1]:
        raise CapabilityContractError('disabled', '同花顺来源未启用')
    credential = store.provider_credential_snapshot('hithink')
    api_key = credential.values.get('apiKey')
    if not api_key:
        raise CapabilityContractError('credential_missing', '同花顺凭据未配置')
    if kind == 'continuous':
        snapshot = read_hithink_continuous_reference(exchange, read, api_key)
    elif kind == 'option':
        snapshot = read_hithink_commodity_options_reference(exchange, read, api_key)
    else:
        snapshot = read_hithink_dce_futures_reference(read, api_key)
    if feature_provider_epoch(store, ['hithink']) != epoch or store.provider_credential_snapshot('hithink') != credential:
        raise CapabilityContractError('configuration_changed', '读取期间同花顺配置发生变化')
    return snapshot


@router.get('/market/derivative-contract-reference')
def derivative_contract_reference(
    response: Response,
    exchange: Annotated[Literal['CZCE', 'SHFE', 'INE', 'CFFEX', 'GFEX', 'DCE', 'SSE', 'SZSE'], Query()],
    trading_day: Annotated[date | None, Query(alias='tradingDay')] = None,
    kind: Annotated[Literal['future', 'option', 'continuous'] | None, Query()] = None,
):
    continuous = kind == 'continuous'
    commodity_option = kind == 'option' and exchange in HITHINK_COMMODITY_OPTION_EXCHANGES
    if continuous and exchange not in CONTINUOUS_EXCHANGES:
        _error('invalid_request', '该交易所没有主连合约目录', 422)
    if not continuous and not commodity_option and kind is not None and exchange != 'DCE':
        _error('invalid_request', '该交易所的目录没有独立合约类型采集入口', 422)
    dated_reader = None if continuous or commodity_option else _dated_readers.get(exchange)
    if dated_reader is not None:
        if trading_day is None or trading_day > datetime.now(_china_clock).date():
            _error('invalid_request', '期货合约参考需要明确且已经到达的交易日期', 422)
    elif trading_day is not None:
        _error('invalid_request', '该合约目录只支持来源当前版本', 422)

    lock = _source_locks['continuous' if continuous else exchange]
    if not lock.acquire(blocking=False):
        _error('upstream_unavailable', '同一交易所合约参考正在读取', 503)
    try:
        read = PublicRead(15)
        if exchange == 'DCE' or continuous or commodity_option:
            snapshot = _read_hithink_reference(read, exchange, kind)
        else:
            snapshot = (dated_reader(trading_day, read) if dated_reader is not None
                        else _current_readers[exchange](read))
    except (CapabilityContractError, CurrentDataRouteError) as error:
        _error(error.code, '合约参考暂不可读', 503)
    except (ValueError, KeyError, TypeError, AttributeError, IndexError, ParseError, BadZipFile,
            InvalidFileException):
        _error('invalid_response', '合约参考的字段或身份不符', 503)
    finally:
        lock.release()

    response.headers['Cache-Control'] = 'no-store'
    return {
        'contractVersion': CONTRACT_VERSION,
        'source': snapshot.source,
        'sourceUrl': snapshot.source_url,
        'supportingSourceUrls': snapshot.supporting_source_urls,
        'sourceDay': snapshot.source_day,
        'fetchedAt': snapshot.fetched_at,
        **({'sourceObservedAt': snapshot.source_observed_at} if snapshot.source_observed_at else {}),
        **({'sourcePageObservedAt': snapshot.source_page_observed_at} if snapshot.source_page_observed_at else {}),
        'contracts': [
            {to_camel(field): value for field, value in asdict(row).items()}
            for row in snapshot.contracts
        ],
    }
