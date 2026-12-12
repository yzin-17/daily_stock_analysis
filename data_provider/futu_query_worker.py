"""只读行情子进程入口，固定查询分支并收敛 SDK 异常。"""

import json
from contextlib import redirect_stdout
from datetime import date, datetime
import sys
from .futu_lot_size import validate_opend_endpoint
from .security_lot_size import LotSizeError
from .futu_market import RESULT_PREFIX, FutuMarketError, read_futu_quote
from .futu_quote_rights import inspect_quote_rights
from .futu_daily import read_futu_daily
from .futu_minute import read_futu_minute
from .futu_static_info import read_futu_static_info, find_futu_instrument
from .futu_trading_state import read_futu_trading_state
from .exact_daily_contract import ExactDailyError


def _read(request):
    host, port = validate_opend_endpoint(request.get("host"), request.get("port"))
    import futu
    if request.get("operation") == "quote":
        result = read_futu_quote(futu, host, port, request.get("symbol"), request.get("instrumentType"),
                                 require_live=request.get("requireLive") is True)
    elif request.get("operation") == "quote-rights":
        result = inspect_quote_rights(futu, host, port)
    elif request.get("operation") == "instrument-search":
        result = {"items": find_futu_instrument(futu, host, port, request.get("symbol"))}
    elif request.get("operation") == "static-info":
        result = read_futu_static_info(futu, host, port, request.get("symbol"), request.get("instrumentType"))
    elif request.get("operation") == "trading-state":
        result = read_futu_trading_state(futu, host, port, request.get("symbol"))
    elif request.get("operation") == "hk-close-snapshot":
        from .futu_hk_close_snapshot import read_futu_hk_close_snapshot
        result = read_futu_hk_close_snapshot(futu, host, port, request["symbols"],
                                             date.fromisoformat(request["tradeDate"]), request["instrumentType"])
    elif request.get("operation") == "us-close-snapshot":
        from .futu_us_close_snapshot import read_futu_us_close_snapshot
        from .nasdaq_close_reference import US_ZONE
        market_open = datetime.fromisoformat(request["marketOpen"]).astimezone(US_ZONE)
        market_close = datetime.fromisoformat(request["marketClose"]).astimezone(US_ZONE)
        result = read_futu_us_close_snapshot(futu, host, port, request["references"], request["instrumentType"],
                                             market_open, market_close)
    elif request.get("operation") == "us-intraday-snapshot":
        from .futu_us_intraday_snapshot import read_futu_us_intraday_snapshot
        from .nasdaq_close_reference import US_ZONE
        market_open = datetime.fromisoformat(request["marketOpen"]).astimezone(US_ZONE)
        market_close = datetime.fromisoformat(request["marketClose"]).astimezone(US_ZONE)
        result = read_futu_us_intraday_snapshot(futu, host, port, request["references"], market_open, market_close)
    elif request.get("operation") == "hk-intraday-snapshot":
        from .futu_hk_close_snapshot import read_futu_hk_intraday_snapshot
        result = read_futu_hk_intraday_snapshot(futu, host, port, request["symbols"],
                                                date.fromisoformat(request["tradeDate"]))
    elif request.get("operation") == "cn-stock-turnover":
        from .futu_cn_turnover import read_futu_cn_turnover
        result = read_futu_cn_turnover(futu, host, port, date.fromisoformat(request["tradeDate"]))
    elif request.get("operation") == "offshore-financials":
        from .futu_offshore_financials import read_futu_offshore_financials
        result = read_futu_offshore_financials(futu, host, port, request["symbol"],
                                               request["fiscalYear"], request["fiscalQuarter"])
    elif request.get("operation") == "daily":
        frame = read_futu_daily(futu, host, port, request)
        attrs = {**frame.attrs, "fieldAvailability": {k: bool(v) for k, v in frame.attrs["fieldAvailability"].items()}}
        result = {"rows": frame[["date", "open", "high", "low", "close", "volume", "amount"]].to_dict(orient="records"),
                  "attrs": attrs}
    elif request.get("operation") == "minute":
        frame = read_futu_minute(futu, host, port, request)
        result = {"rows": frame.to_dict(orient="records"), "attrs": frame.attrs}
    else:
        raise FutuMarketError("invalid_request", "富途查询未匹配已接入的行情操作")
    return result


def main():
    try:
        # SDK 日志进入 stderr，stdout 仅承载唯一 JSON 响应。
        with redirect_stdout(sys.stderr):
            result = _read(json.load(sys.stdin))
    except ImportError:
        result = {"error": "dependency_missing", "message": "DSA 未安装富途 OpenAPI SDK"}
    except (FutuMarketError, ExactDailyError, LotSizeError) as error:
        result = {"error": error.code, "message": str(error)}
    except Exception:
        result = {"error": "upstream_failure", "message": "OpenD 未就绪或行情读取失败"}
    print(RESULT_PREFIX + json.dumps(result, ensure_ascii=False, allow_nan=False), flush=True)


if __name__ == "__main__":
    main()
