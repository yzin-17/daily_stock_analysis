"""交易所与同花顺的衍生品合约身份。"""

from dataclasses import dataclass, replace
from datetime import date, datetime, timezone
from io import BytesIO
import json
import re
from xml.etree import ElementTree

from openpyxl import load_workbook

from src.services.thesis_ledger_capability_contracts import CapabilityContractError

from .market_reference_projection import day, number, require
from .market_reference_public_common import PublicRead

CZCE_URL = 'https://www.czce.com.cn/cn/DFSStaticFiles/Future/{year}/{day}/FutureDataReferenceData.xml'
CFFEX_URL = 'http://www.cffex.com.cn/sj/jycs/{month}/{day}/index.xml'
GFEX_URL = 'http://www.gfex.com.cn/u/interfacesWebTtQueryContractInfo/loadList'
HITHINK_TICKERS_URL = 'https://fuyao.aicubes.cn/api/meta/tickers/list'
_OPTION_SUFFIXES = {'DCE': 'DCE', 'SHFE': 'SHF', 'CZCE': 'CZC', 'INE': 'INE'}
HITHINK_COMMODITY_OPTION_EXCHANGES = frozenset(_OPTION_SUFFIXES)
SHFE_URL = 'https://www.shfe.com.cn/data/busiparamdata/future/ContractBaseInfo{day}.dat'
INE_URL = 'https://www.ine.cn/data/busiparamdata/future/ContractBaseInfo{day}.dat'
SSE_OPTIONS_URL = 'https://query.sse.com.cn/commonQuery.do'
SZSE_OPTIONS_URL = 'https://www.szse.cn/api/report/ShowReport'

_CFFEX_FUTURES = {
    'IF': '沪深300股指期货', 'IH': '上证50股指期货', 'IC': '中证500股指期货', 'IM': '中证1000股指期货',
    'TS': '2年期国债期货', 'TF': '5年期国债期货', 'T': '10年期国债期货', 'TL': '30年期国债期货',
}
_CFFEX_OPTIONS = {
    'IO': ('沪深300股指期权', '000300.SH'),
    'HO': ('上证50股指期权', '000016.SH'),
    'MO': ('中证1000股指期权', '000852.SH'),
}


@dataclass(frozen=True)
class ContractIdentity:
    exchange: str
    kind: str
    source_code: str
    query_code: str
    name: str
    contract_month: str | None
    first_trade_date: str | None = None
    last_trade_date: str | None = None
    expire_date: str | None = None
    trade_code: str | None = None
    underlying: str | None = None
    option_type: str | None = None
    strike: str | None = None
    contract_unit: str | None = None


@dataclass(frozen=True)
class ContractReference:
    source: str
    source_url: str
    source_day: str | None
    fetched_at: str
    contracts: tuple[ContractIdentity, ...]
    supporting_source_urls: tuple[str, ...] = ()
    source_observed_at: str | None = None
    source_page_observed_at: tuple[str, ...] = ()


def _checked_contracts(rows: list[ContractIdentity]) -> tuple[ContractIdentity, ...]:
    keys = [row.query_code for row in rows]
    require(bool(keys) and len(keys) == len(set(keys)), '合约清单为空或合约编码重复')
    return tuple(sorted(rows, key=lambda row: row.query_code))


def _dce_futures(items: list[dict]) -> tuple[ContractIdentity, ...]:
    rows = []
    for entry in items:
        if entry['exchange'] != 'DCE':
            continue
        raw, ticker = entry['thscode'], entry['ticker']
        first, last, delivery = (day(entry[field]) for field in ('list_date', 'last_trade_date', 'last_delivery_date'))
        if first is None and last is None and delivery is None and ticker.endswith(('7777', '8888', '9999')):
            continue
        name = entry['name'].strip()
        match = re.fullmatch(r'([A-Z]{1,2})([0-9]{4})(F?)', ticker)
        require(bool(name) and entry['asset_type'] == 'futures' and raw == ticker + '.DCE' and match is not None
                and first is not None and last is not None and delivery is not None and first <= last <= delivery,
                '大商所挂牌期货的来源代码或交易日期不符')
        month = date.fromisoformat(delivery).replace(day=1)
        product, month_code, average_suffix = match.groups()
        if average_suffix:
            require(product in {'L', 'PP', 'V'}, '大商所月均价期货的品种代码不符')
            month = date(month.year + (month.month == 12), month.month % 12 + 1, 1)
        require(month_code == month.strftime('%y%m'), '大商所挂牌期货的合约月与来源日期不符')
        rows.append(ContractIdentity('DCE', 'future', raw, ticker, name, month.isoformat()[:7],
                                     first_trade_date=first, last_trade_date=last))
    return _checked_contracts(rows)


_HITHINK_PAGE_SIZE = 10000


def read_hithink_reference_data(read, api_key, url, params):
    payload = read.json(url, params, {'X-api-key': api_key})
    code = payload['code']
    require(type(code) is int, '同花顺代码表业务码无效')
    if code != 0:
        reason = {2001: 'authentication_failed', 2003: 'permission_denied', 4001: 'rate_limited'}.get(
            code, 'upstream_unavailable',
        )
        raise CapabilityContractError(reason, '同花顺代码表暂不可读')
    data = payload['data']
    items, stamp = data['item'], data['timestamp']
    require(isinstance(items, list) and type(stamp) is int and 0 < stamp < 253402300800000,
            '同花顺代码表结构或时间不符')
    return data


def _hithink_ticker_page(read, api_key, asset_type, offset):
    data = read_hithink_reference_data(read, api_key, HITHINK_TICKERS_URL,
                                      {'asset_type': asset_type, 'limit': _HITHINK_PAGE_SIZE, 'offset': offset})
    items, stamp = data['item'], data['timestamp']
    require(len(items) <= _HITHINK_PAGE_SIZE, '同花顺代码表单页数量不符')
    codes = [row['thscode'] for row in items]
    require(all(isinstance(code, str) and code for code in codes) and len(codes) == len(set(codes)),
            '同花顺代码表代码缺失或重复')
    return items, codes, stamp, data.get('total')


def hithink_source_time(stamp):
    return datetime.fromtimestamp(stamp / 1000, timezone.utc).isoformat()


def _read_hithink_futures_items(read: PublicRead, api_key: str):
    items, _, stamp, total = _hithink_ticker_page(read, api_key, 'futures', 0)
    if len(items) >= _HITHINK_PAGE_SIZE or (total is not None and total != len(items)):
        raise CapabilityContractError('insufficient_coverage', '同花顺挂牌期货代码表未在单次回包内读完')
    return items, stamp


def read_hithink_dce_futures_reference(read: PublicRead, api_key: str) -> ContractReference:
    items, stamp = _read_hithink_futures_items(read, api_key)
    return ContractReference(
        'hithink-dce-futures-reference', HITHINK_TICKERS_URL, None, datetime.now(timezone.utc).isoformat(),
        _dce_futures(items), source_observed_at=hithink_source_time(stamp),
    )


def _read_hithink_option_pages(read, api_key, exchange):
    rows, codes, stamps, totals = [], [], [], set()
    for offset in range(0, 4 * _HITHINK_PAGE_SIZE, _HITHINK_PAGE_SIZE):
        items, page_codes, stamp, total = _hithink_ticker_page(read, api_key, 'options', offset)
        codes.extend(page_codes)
        stamps.append(stamp)
        rows.extend(row for row in items if row['exchange'] == exchange)
        if total is not None:
            totals.add(total)
        if len(items) < _HITHINK_PAGE_SIZE:
            require(len(codes) == len(set(codes)), '同花顺期权跨页代码重复')
            if totals and totals != {len(codes)}:
                raise CapabilityContractError('insufficient_coverage', '同花顺期权代码表页数不完整')
            return rows, codes, stamps
    raise CapabilityContractError('insufficient_coverage', '同花顺期权代码表未在读取预算内结束')


def _option_underlyings(exchange, items):
    if exchange == 'DCE':
        return {row.query_code: row for row in _dce_futures(items)}
    month_digits = r'[0-9]{3}' if exchange == 'CZCE' else r'[0-9]{4}'
    suffix = '.' + _OPTION_SUFFIXES[exchange]
    rows = {}
    for entry in items:
        if entry['exchange'] != exchange or entry['asset_type'] != 'futures':
            continue
        ticker = entry['ticker']
        match = re.fullmatch(r'([A-Z]{1,2})(' + month_digits + ')', ticker)
        if match is None:
            continue
        raw = entry['thscode']
        first, last, delivery = (day(entry[field]) for field in ('list_date', 'last_trade_date', 'last_delivery_date'))
        if raw != ticker + suffix or first is None or last is None or delivery is None or not first <= last <= delivery:
            continue
        month = delivery[:7]
        digits = month[2:].replace('-', '')
        if digits.endswith(match[2]):
            rows[ticker] = ContractIdentity(exchange, 'future', raw, match[1] + digits, entry['name'], month,
                                           first_trade_date=first, last_trade_date=last)
    return rows


def _commodity_options(exchange, items, underlyings):
    pattern = r'([A-Z]{1,2}[0-9]{4})-(?:MS-)?([CP])-([0-9]+(?:\.[0-9]+)?)' if exchange == 'DCE' else (
        r'([A-Z]{1,2}[0-9]{3})(?:MS)?([CP])([0-9]+(?:\.[0-9]+)?)' if exchange == 'CZCE'
        else r'([A-Z]{1,2}[0-9]{4})([CP])([0-9]+(?:\.[0-9]+)?)'
    )
    rows = []
    for entry in items:
        raw, ticker = entry['thscode'], entry['ticker']
        name = entry['name'].strip()
        match = re.fullmatch(pattern, ticker)
        require(bool(name) and entry['asset_type'] == 'options'
                and raw == ticker + '.' + _OPTION_SUFFIXES[exchange] and match is not None,
                '商品期权的名称、代码或类型不符')
        underlying, side, strike = match.groups()
        future = underlyings.get(underlying)
        first, last, delivery = (day(entry[field]) for field in ('list_date', 'last_trade_date', 'last_delivery_date'))
        require(future is not None and first is not None and last is not None and first <= last == delivery
                and future.first_trade_date <= first and last <= future.last_trade_date,
                '商品期权的标的或交易日期不符')
        query_code = future.query_code + ticker[len(underlying):]
        rows.append(ContractIdentity(exchange, 'option', raw, query_code, name, future.contract_month,
                                     first_trade_date=first, last_trade_date=last, expire_date=last,
                                     trade_code=ticker, underlying=future.query_code,
                                     option_type='call' if side == 'C' else 'put', strike=strike))
    return _checked_contracts(rows)


def read_hithink_commodity_options_reference(exchange, read: PublicRead, api_key: str) -> ContractReference:
    rows, codes, stamps = _read_hithink_option_pages(read, api_key, exchange)
    if len(set(stamps)) > 1:
        repeated_rows, repeated_codes, repeated_stamps = _read_hithink_option_pages(read, api_key, exchange)
        if rows != repeated_rows or codes != repeated_codes:
            raise CapabilityContractError('snapshot_changed', '同花顺期权两轮回包的代码或目标交易所原始字段不一致')
        stamps.extend(repeated_stamps)
    futures, _ = _read_hithink_futures_items(read, api_key)
    contracts = _commodity_options(exchange, rows, _option_underlyings(exchange, futures))
    observed = tuple(hithink_source_time(stamp) for stamp in sorted(set(stamps)))
    source = 'hithink-dce-options-reference' if exchange == 'DCE' else 'hithink-commodity-options-reference'
    return ContractReference(
        source, HITHINK_TICKERS_URL, None, datetime.now(timezone.utc).isoformat(), contracts,
        source_observed_at=observed[-1], source_page_observed_at=observed,
    )


def parse_czce_contracts(content: bytes) -> tuple[ContractIdentity, ...]:
    require(b'<!DOCTYPE' not in content.upper(), '合约参考文件含有意外的文档类型声明')
    root = ElementTree.fromstring(content)
    require(root.tag == 'Contracts', '郑商所合约参考根节点不符')
    rows = []
    for entry in root.findall('Contract'):
        raw, product, name = (entry.findtext(key, '') for key in ('CtrCd', 'PrdCd', 'Name'))
        year, month, delivery = (entry.findtext(key, '') for key in ('YrCd', 'MnthCd', 'DlvryMnth'))
        require(entry.findtext('ExchCd') == 'XZCE' and entry.findtext('PrdTp') == '期货',
                '郑商所合约参考的交易所或类型不符')
        require(bool(re.fullmatch(r'[A-Z]{1,2}', product)) and bool(name.strip()),
                '郑商所期货缺少有效品种或名称')
        require(bool(re.fullmatch(r'[0-9]{4}', year)) and
                bool(re.fullmatch(r'0[1-9]|1[0-2]', month)) and month == delivery and
                raw == product + year[-1:] + month, '郑商所合约原码与交割年月矛盾')
        first = day(entry.findtext('FrstTrdDt'))
        last = day(entry.findtext('LstTrdDt'))
        require(first is not None and last is not None and first <= last,
                '郑商所合约交易日期缺失或倒序')
        rows.append(ContractIdentity(
            'CZCE', 'future', raw, product + year[-2:] + month, name.strip(),
            year + '-' + month, first_trade_date=first, last_trade_date=last,
        ))
    return _checked_contracts(rows)


def parse_cffex_contracts(content: bytes, trading_day: date) -> tuple[ContractIdentity, ...]:
    require(b'<!DOCTYPE' not in content.upper(), '合约参考文件含有意外的文档类型声明')
    root = ElementTree.fromstring(content)
    require(root.tag == 'tradeproperty', '中金所交易参数根节点不符')
    rows = []
    query_day = trading_day.isoformat()
    for entry in root.findall('INDEX'):
        code, product, month = (entry.findtext(key, '') for key in
                                ('INSTRUMENT_ID', 'PRODUCT_ID', 'INSTRUMENT_MONTH'))
        first = day(entry.findtext('OPEN_DATE'))
        last = day(entry.findtext('END_TRADING_DAY'))
        require(day(entry.findtext('TRADING_DAY')) == query_day, '中金所交易参数的资料日期不符')
        require(first is not None and last is not None and first <= last,
                '中金所合约交易日期缺失或倒序')
        contract_month = last[:7]
        require(contract_month[2:].replace('-', '') == month, '中金所合约月份与最后交易日不符')
        if product in _CFFEX_FUTURES:
            require(code == product + month, '中金所期货交易代码与品种或月份不符')
            rows.append(ContractIdentity(
                'CFFEX', 'future', code, code, _CFFEX_FUTURES[product], contract_month,
                first_trade_date=first, last_trade_date=last,
            ))
        else:
            match = re.fullmatch(re.escape(product + month) + r'-([CP])-([0-9]+)', code)
            require(product in _CFFEX_OPTIONS and match is not None, '中金所期权品种或交易代码不符')
            name, underlying = _CFFEX_OPTIONS[product]
            side, strike = match.groups()
            rows.append(ContractIdentity(
                'CFFEX', 'option', code, code, name, contract_month, first_trade_date=first,
                last_trade_date=last, expire_date=last, trade_code=code, underlying=underlying,
                option_type='call' if side == 'C' else 'put', strike=number(strike),
            ))
    return _checked_contracts(rows)


def parse_shfe_group_contracts(payload: dict, exchange: str, trading_day: date) -> tuple[ContractIdentity, ...]:
    require(isinstance(payload, dict) and isinstance(payload.get('ContractBaseInfo'), list),
            '上期所或上期能源合约参考缺少有效数据')
    rows = []
    for entry in payload['ContractBaseInfo']:
        # 两个发布站点的文件均使用 SHFE 组内标识。
        require(entry['EXCHANGEID'] == 'SHFE' and day(entry['TRADINGDAY']) == trading_day.isoformat(),
                '上期所或上期能源合约参考的来源日期或交易所组不符')
        raw, product, name = (entry[field].strip() for field in ('INSTRUMENTID', 'COMMODITYID', 'COMMODITYNAME'))
        delivery = day(entry['STARTDELIVDATE'])
        first = day(entry['OPENDATE'])
        expiry = day(entry['EXPIREDATE'])
        require(bool(re.fullmatch(r'[A-Z]{1,2}[0-9]{4}', raw.upper())) and bool(name) and
                delivery is not None and raw.upper() == product.upper() + delivery[2:7].replace('-', ''),
                '上期所或上期能源合约原码与交割年月矛盾')
        require(first is not None and expiry is not None and first <= expiry <= delivery,
                '上期所或上期能源合约日期缺失或倒序')
        rows.append(ContractIdentity(
            exchange, 'future', raw, raw.upper(), name, delivery[:7],
            first_trade_date=first, last_trade_date=expiry,
        ))
    return _checked_contracts(rows)


def _gfex_contract_rows(payload: dict, trade_type: str) -> list:
    rows = payload['data']
    require(payload['code'] == '0' and payload['param']['trade_type'] == [trade_type] and
            isinstance(rows, list) and bool(rows), '广期所合约资料类型不符或清单为空')
    return rows


def parse_gfex_contracts(futures: dict, options: dict) -> tuple[ContractIdentity, ...]:
    rows = []
    for entry in _gfex_contract_rows(futures, '0'):
        raw, product, name = (entry[key].strip() for key in ('contractId', 'varietyOrder', 'variety'))
        first, last, delivery = (day(entry[key]) for key in
                                 ('startTradeDate', 'endTradeDate', 'endDeliveryDate0'))
        require(entry['tradeType'].strip() == '0' and bool(name) and
                re.fullmatch(r'[a-z]{1,2}[0-9]{4}', raw) is not None and
                first is not None and last is not None and delivery is not None and
                first <= last <= delivery and raw == product + delivery[2:7].replace('-', ''),
                '广期所期货代码、交割月或交易日期不符')
        rows.append(ContractIdentity(
            'GFEX', 'future', raw, raw.upper(), name, delivery[:7],
            first_trade_date=first, last_trade_date=last,
        ))
    by_code = {row.source_code: row for row in rows}
    for entry in _gfex_contract_rows(options, '1'):
        raw, product = (entry[key].strip() for key in ('contractId', 'varietyOrder'))
        match = re.fullmatch(re.escape(product) + r'([0-9]{4})-([CP])-([0-9]+)', raw)
        require(entry['tradeType'].strip() == '1' and match is not None,
                '广期所期权类型或合约代码不符')
        month, side, strike = match.groups()
        underlying = by_code.get(product + month)
        first, last = (day(entry[key]) for key in ('startTradeDate', 'endTradeDate'))
        require(underlying is not None and entry['variety'].strip() == underlying.name and
                first is not None and last is not None and first <= last <= underlying.last_trade_date,
                '广期所期权标的或交易日期不符')
        rows.append(ContractIdentity(
            'GFEX', 'option', raw, raw.upper(), underlying.name + '期权', underlying.contract_month,
            first_trade_date=first, last_trade_date=last, expire_date=last, trade_code=raw,
            underlying=underlying.query_code, option_type='call' if side == 'C' else 'put',
            strike=number(strike), contract_unit=number(entry['unit'], integer=True),
        ))
    return _checked_contracts(rows)


def _option_identity(exchange, raw, trade_code, name, underlying_name, side, expiry, strike, unit,
                     *, first=None, last=None):
    underlying = re.search(r'\(([0-9]{6})\)$', str(underlying_name))
    expiry = day(expiry)
    first = day(first)
    last = day(last)
    require(underlying is not None and expiry is not None and side in ('认购', '认沽') and
            bool(re.fullmatch(r'[0-9]{8}', str(raw))) and isinstance(name, str) and bool(name.strip()),
            '官方期权清单缺少合约编码、标的、名称、类型或到期日')
    month = expiry[:7]
    month_code = month[2:].replace('-', '')
    option_type = 'call' if side == '认购' else 'put'
    prefix = underlying[1] + ('C' if option_type == 'call' else 'P') + month_code
    require(isinstance(trade_code, str) and trade_code.startswith(prefix),
            '期权交易代码与标的、类型或到期月份不符')
    require((first is None or first <= expiry) and (last is None or last <= expiry) and
            (first is None or last is None or first <= last), '期权交易日期与到期日矛盾')
    return ContractIdentity(
        exchange, 'option', str(raw), str(raw), name.strip(), month, first_trade_date=first,
        last_trade_date=last, expire_date=expiry, trade_code=trade_code,
        underlying=underlying[1] + ('.SH' if exchange == 'SSE' else '.SZ'), option_type=option_type,
        strike=number(strike), contract_unit=number(unit, integer=True),
    )


def parse_sse_option_contracts(payload: dict) -> tuple[ContractIdentity, ...]:
    require(isinstance(payload, dict) and isinstance(payload.get('result'), list)
            and not payload.get('actionErrors'), '上交所当日合约返回缺少有效结果')
    rows = []
    for row in payload['result']:
        rows.append(_option_identity(
            'SSE', row['SECURITY_ID'], row['CONTRACT_ID'], row['CONTRACT_SYMBOL'],
            row['SECURITYNAMEBYID'], row['CALL_OR_PUT'], row['EXPIRE_DATE'],
            row['EXERCISE_PRICE'], row['CONTRACT_UNIT'], first=row.get('START_DATE'),
        ))
    return _checked_contracts(rows)


def parse_szse_option_contracts(content: bytes) -> tuple[str, tuple[ContractIdentity, ...]]:
    fields = ('交易日期', '合约编码', '合约代码', '合约简称', '标的证券简称(代码)', '合约类型',
              '到期日', '行权价', '合约单位', '最后交易日')
    workbook = load_workbook(BytesIO(content), read_only=True, data_only=True)
    try:
        sheet = workbook['当日合约']
        sheet.reset_dimensions()
        records = sheet.values
        header = next(records, ())
        require(all(header.count(field) == 1 for field in fields), '深交所当日合约标题缺失或重复')
        offsets = [header.index(field) for field in fields]
        snapshot_days = set()
        rows = []
        for record in records:
            if not any(value is not None for value in record):
                continue
            snapshot_day, raw, trade_code, name, underlying, side, expiry, strike, unit, last = (
                record[index] for index in offsets
            )
            snapshot_days.add(day(snapshot_day))
            rows.append(_option_identity('SZSE', raw, trade_code, name, underlying, side,
                                         expiry, strike, unit, last=last))
        require(len(snapshot_days) == 1 and None not in snapshot_days,
                '深交所当日合约日期缺失或包含多个交易日')
        return snapshot_days.pop(), _checked_contracts(rows)
    finally:
        workbook.close()


def read_czce_contract_reference(trading_day: date, read: PublicRead) -> ContractReference:
    url = CZCE_URL.format(year=trading_day.year, day=trading_day.strftime('%Y%m%d'))
    contracts = parse_czce_contracts(read.read(url))
    return ContractReference('czce-futures-reference', url, trading_day.isoformat(),
                             datetime.now(timezone.utc).isoformat(), contracts)


def read_cffex_contract_reference(trading_day: date, read: PublicRead) -> ContractReference:
    url = CFFEX_URL.format(month=trading_day.strftime('%Y%m'), day=trading_day.strftime('%d'))
    contracts = parse_cffex_contracts(read.read(url), trading_day)
    return ContractReference('cffex-contract-reference', url, trading_day.isoformat(),
                             datetime.now(timezone.utc).isoformat(), contracts)


def read_gfex_contract_reference(read: PublicRead) -> ContractReference:
    futures, options = (
        json.loads(read.read(GFEX_URL, method='POST', data={'variety': '', 'trade_type': kind},
                             headers={'Referer': 'http://www.gfex.com.cn/gfex/hyxx/ywcs.shtml'}))
        for kind in ('0', '1')
    )
    contracts = parse_gfex_contracts(futures, options)
    return ContractReference('gfex-contract-reference', GFEX_URL, None,
                             datetime.now(timezone.utc).isoformat(), contracts)


def read_shfe_contract_reference(trading_day: date, read: PublicRead) -> ContractReference:
    url = SHFE_URL.format(day=trading_day.strftime('%Y%m%d'))
    group = parse_shfe_group_contracts(read.json(url), 'SHFE', trading_day)
    ine = read_ine_contract_reference(trading_day, read)
    by_code = {row.query_code: row for row in group}
    for row in ine.contracts:
        require(by_code.pop(row.query_code, None) == replace(row, exchange='SHFE'),
                '上期所合并表与上期能源同日合约身份不符')
    contracts = _checked_contracts(list(by_code.values()))
    return ContractReference('shfe-futures-reference', url, trading_day.isoformat(),
                             datetime.now(timezone.utc).isoformat(), contracts, (ine.source_url,))


def read_ine_contract_reference(trading_day: date, read: PublicRead) -> ContractReference:
    url = INE_URL.format(day=trading_day.strftime('%Y%m%d'))
    contracts = parse_shfe_group_contracts(read.json(url), 'INE', trading_day)
    return ContractReference('ine-futures-reference', url, trading_day.isoformat(),
                             datetime.now(timezone.utc).isoformat(), contracts)


def read_sse_option_contract_reference(read: PublicRead) -> ContractReference:
    payload = read.json(SSE_OPTIONS_URL, {
        'isPagination': 'false', 'expireDate': '', 'securityId': '',
        'sqlId': 'SSE_ZQPZ_YSP_GGQQZSXT_XXPL_DRHY_SEARCH_L',
    }, {'Referer': 'https://www.sse.com.cn/'})
    contracts = parse_sse_option_contracts(payload)
    return ContractReference('sse-option-reference', SSE_OPTIONS_URL, day(payload.get('queryDate')),
                             datetime.now(timezone.utc).isoformat(), contracts)


def read_szse_option_contract_reference(read: PublicRead) -> ContractReference:
    snapshot_day, contracts = parse_szse_option_contracts(read.read(SZSE_OPTIONS_URL, {
        'SHOWTYPE': 'xlsx', 'CATALOGID': 'option_drhy', 'TABKEY': 'tab1',
    }))
    return ContractReference('szse-option-reference', SZSE_OPTIONS_URL, snapshot_day,
                             datetime.now(timezone.utc).isoformat(), contracts)
