"""BaoStock独立状态/日期查询的有界SDK进程；复用原查询与标准化。"""
from contextlib import redirect_stdout
from datetime import date
import json
import subprocess
import sys

from src.services.thesis_ledger_capability_contracts import CapabilityContractError

SDK_TIMEOUT_SECONDS = 45


def _read(payload, timeout=SDK_TIMEOUT_SECONDS):
    try:
        completed = subprocess.run(
            [sys.executable, '-m', 'data_provider.baostock_query_process'],
            input=json.dumps(payload), text=True, capture_output=True,
            timeout=timeout, check=True,
        )
    except subprocess.TimeoutExpired:
        # subprocess.run会终止并wait子进程，不留下后台SDK连接。
        raise CapabilityContractError('timeout', 'BaoStock独立查询超时') from None
    except (subprocess.CalledProcessError, OSError):
        raise CapabilityContractError('upstream_unavailable', 'BaoStock独立查询暂不可用') from None
    try:
        wire = json.loads(completed.stdout)
    except (ValueError, TypeError):
        raise CapabilityContractError('invalid_response', 'BaoStock查询进程响应无效') from None
    if isinstance(wire, dict) and set(wire) == {'result'} and isinstance(wire['result'], dict):
        return wire['result']
    if isinstance(wire, dict) and set(wire) == {'error'}:
        if wire['error'] == 'invalid_response':
            raise CapabilityContractError('invalid_response', 'BaoStock查询响应身份或字段无效')
        if wire['error'] == 'upstream_unavailable':
            raise CapabilityContractError('upstream_unavailable', 'BaoStock独立查询暂不可用')
    raise CapabilityContractError('invalid_response', 'BaoStock查询进程响应无效')


def read_daily_status(adapter, *, symbol: str, start: date, end: date):
    adapter._convert_stock_code(symbol)
    return _read({'mode': 'daily-status', 'symbol': symbol,
                  'start': start.isoformat(), 'end': end.isoformat()})


def read_basic_dates(adapter, symbol: str):
    adapter._convert_stock_code(symbol)
    return _read({'mode': 'basic-dates', 'symbol': symbol})


def read_catalog(day: str):
    date.fromisoformat(day)
    return _read({'mode': 'history-catalog', 'day': day})


def read_research_window(symbol, start, end):
    return _read({'mode': 'research-prices', 'symbol': symbol,
                  'start': start.isoformat(), 'end': end.isoformat()}, timeout=18)


def read_market_close_snapshot(trade_date: date, asset_type: str):
    return _read({'mode': 'market-close-snapshot', 'day': trade_date.isoformat(),
                  'asset_type': asset_type})


def read_cn_industry_snapshot():
    return _read({'mode': 'cn-industry-snapshot'})


def read_factor_series(symbols, start, end):
    return _read({'mode': 'factor-series', 'symbols': symbols, 'start': start.isoformat(), 'end': end.isoformat()})


def main():
    from data_provider.base import DataFetchError
    from data_provider.baostock_fetcher import BaostockFetcher
    from src.services.thesis_ledger_baostock_daily_status import read_baostock_daily_status
    from src.services.thesis_ledger_baostock_lifecycle import read_baostock_lifecycle

    payload = json.load(sys.stdin)
    # SDK原控制台消息留在捕获stderr，stdout只承载本能力原标准化响应。
    with redirect_stdout(sys.stderr):
        adapter = BaostockFetcher()
        try:
            if payload['mode'] == 'daily-status':
                value = read_baostock_daily_status(adapter, symbol=payload['symbol'],
                    start=date.fromisoformat(payload['start']), end=date.fromisoformat(payload['end']))
            elif payload['mode'] == 'basic-dates':
                value = read_baostock_lifecycle(adapter, payload['symbol'])
            elif payload['mode'] == 'history-catalog':
                from data_provider.baostock_history_catalog import read_history_catalog
                value = read_history_catalog(adapter, payload['day'])
            elif payload['mode'] == 'research-prices':
                from data_provider.baostock_research_prices import read_research_prices
                value = read_research_prices(adapter, payload['symbol'], payload['start'], payload['end'])
            elif payload['mode'] == 'market-close-snapshot':
                from data_provider.baostock_close_snapshot import read_close_snapshot
                value = read_close_snapshot(adapter, payload['day'], payload['asset_type'])
            elif payload['mode'] == 'cn-industry-snapshot':
                from data_provider.baostock_industry_snapshot import read_industry_snapshot
                value = read_industry_snapshot(adapter)
            elif payload['mode'] == 'factor-series':
                from data_provider.baostock_factor_series import read_factor_series
                value = read_factor_series(adapter, payload['symbols'], payload['start'], payload['end'])
            else:
                raise ValueError('不支持的BaoStock独立查询')
            wire = {'result': value}
        except (DataFetchError, RuntimeError, OSError):
            wire = {'error': 'upstream_unavailable'}
        except (ValueError, TypeError, KeyError):
            wire = {'error': 'invalid_response'}
    print(json.dumps(wire, separators=(',', ':')))


if __name__ == '__main__':
    main()
