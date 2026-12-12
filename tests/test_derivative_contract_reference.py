"""合约身份、来源日期和远月选择的回归样本。"""

from datetime import date, datetime
from io import BytesIO
import json
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import Workbook
import pytest

from api.thesis_ledger import router_v3
from data_provider import derivative_contract_reference, market_reference_public_common
from data_provider.derivative_continuous_reference import read_hithink_continuous_reference
from data_provider.derivative_contract_reference import (
    read_cffex_contract_reference,
    read_czce_contract_reference,
    read_gfex_contract_reference,
    read_hithink_dce_futures_reference,
    read_hithink_commodity_options_reference,
    read_shfe_contract_reference,
    read_sse_option_contract_reference,
    read_szse_option_contract_reference,
)
from src.services import thesis_ledger_provider_runtime
from src.services.thesis_ledger_capability_contracts import CapabilityContractError


def test_dce_reference_preserves_average_month_and_provider_clock(monkeypatch):
    monkeypatch.setenv('THESIS_LEDGER_DSA_TOKEN', 'controlled-data-token')
    store = Mock()
    store.provider_registry.return_value = [{'providerId': 'hithink', 'configVersion': 1, 'enabled': True}]
    store.provider_credential_snapshot.return_value = SimpleNamespace(values={'apiKey': 'controlled-source-key'})
    monkeypatch.setattr(thesis_ledger_provider_runtime, 'get_thesis_ledger_runtime', lambda: SimpleNamespace(store=store))
    row = {'exchange': 'DCE', 'ticker': 'L2701F', 'thscode': 'L2701F.DCE', 'asset_type': 'futures',
           'name': '聚乙烯月均价2701', 'list_date': '2026-07-01', 'last_trade_date': '2026-12-31',
           'last_delivery_date': '2026-12-31'}
    alias = {**row, 'ticker': 'L9999', 'thscode': 'LZL.DCE', 'list_date': None,
             'last_trade_date': None, 'last_delivery_date': None}
    payload = {'code': 0, 'data': {'timestamp': 1796976002090, 'item': [row, alias]}}
    transport = Mock(return_value=json.dumps(payload).encode())
    monkeypatch.setattr(market_reference_public_common, 'http_bytes', transport)
    app = FastAPI()
    app.include_router(router_v3, prefix='/api/v1')
    client = TestClient(app)
    url = '/api/v1/thesis-ledger/market/derivative-contract-reference?exchange=DCE'
    auth = {'Authorization': 'Bearer controlled-data-token'}

    assert client.get(url + '&tradingDay=2026-12-11', headers=auth).status_code == 422
    transport.assert_not_called()
    response = client.get(url, headers=auth)
    assert response.status_code == 200
    body = response.json()
    assert body['source'] == 'hithink-dce-futures-reference'
    assert body['sourceDay'] is None and body['sourceObservedAt'] == '2026-12-11T08:00:02.090000+00:00'
    contract, = body['contracts']
    assert (contract['queryCode'], contract['sourceCode'], contract['contractMonth']) == ('L2701F', 'L2701F.DCE', '2027-01')
    assert contract['lastTradeDate'] == '2026-12-31'
    assert transport.call_args.args[1] == {'asset_type': 'futures', 'limit': 10000, 'offset': 0}
    assert transport.call_args.args[2]['X-api-key'] == 'controlled-source-key'

    store.provider_registry.return_value[0]['enabled'] = False
    transport.reset_mock()
    assert client.get(url, headers=auth).status_code == 503
    transport.assert_not_called()


def test_dce_reference_rejects_an_incomplete_catalog_without_fetching_more_pages():
    read = Mock()
    read.json.return_value = {'code': 0, 'data': {'timestamp': 1796976002090, 'item': [], 'total': 1}}
    with pytest.raises(CapabilityContractError) as error:
        read_hithink_dce_futures_reference(read, 'controlled-source-key')
    assert error.value.code == 'insufficient_coverage'
    read.json.assert_called_once()


def test_dce_option_reference_rechecks_mixed_source_times_and_keeps_series_identity(monkeypatch):
    monkeypatch.setattr(derivative_contract_reference, '_HITHINK_PAGE_SIZE', 2)
    option = {'exchange': 'DCE', 'asset_type': 'options', 'ticker': 'A2703-MS-C-4650',
              'thscode': 'A2703-MS-C-4650.DCE', 'name': '豆一2703系列购4650',
              'list_date': '2026-10-08', 'last_trade_date': '2027-01-19', 'last_delivery_date': '2027-01-19'}
    future = {**option, 'asset_type': 'futures', 'ticker': 'A2703', 'thscode': 'A2703.DCE', 'name': '豆一2703',
              'list_date': '2026-03-16', 'last_trade_date': '2027-03-12', 'last_delivery_date': '2027-03-31'}
    others = [{'exchange': 'CZCE', 'thscode': 'AP.CZC'}, {'exchange': 'SSE', 'thscode': '10000000.SH'}]

    def envelope(items, millis):
        return {'code': 0, 'data': {'item': items, 'timestamp': 1796976002000 + millis}}

    read = Mock()
    read.json.side_effect = [envelope(others, 2), envelope([option], 1),
                             envelope(others, 3), envelope([option], 1), envelope([future], 4)]
    snapshot = read_hithink_commodity_options_reference('DCE', read, 'controlled-source-key')
    row, = snapshot.contracts
    assert (row.query_code, row.underlying, row.option_type, row.strike) == ('A2703-MS-C-4650', 'A2703', 'call', '4650')
    assert (row.contract_month, row.expire_date) == ('2027-03', '2027-01-19')
    assert snapshot.source_page_observed_at[-1] == snapshot.source_observed_at
    assert len(snapshot.source_page_observed_at) == 3
    assert [call.args[1]['offset'] for call in read.json.call_args_list] == [0, 2, 0, 2, 0]

    read.json.side_effect = [envelope(others, 2), envelope([option], 1), envelope(others, 2),
                             envelope([{**option, 'name': '上游内容变更'}], 1)]
    with pytest.raises(CapabilityContractError) as error:
        read_hithink_commodity_options_reference('DCE', read, 'controlled-source-key')
    assert error.value.code == 'snapshot_changed'


def test_czce_series_option_uses_the_underlying_delivery_year_for_the_query_code():
    row = {'exchange': 'CZCE', 'asset_type': 'options', 'ticker': 'RM703MSP2550', 'thscode': 'RM703MSP2550.CZC',
           'name': '菜粕2703系列沽2550', 'list_date': '2026-10-08', 'last_trade_date': '2027-01-13',
           'last_delivery_date': '2027-01-13'}
    future = {**row, 'asset_type': 'futures', 'ticker': 'RM703', 'thscode': 'RM703.CZC', 'name': '菜粕2703',
              'list_date': '2026-03-16', 'last_trade_date': '2027-03-12', 'last_delivery_date': '2027-03-17'}
    read = Mock()
    read.json.side_effect = [{'code': 0, 'data': {'timestamp': 1796976022000, 'item': [item]}}
                             for item in (row, future)]
    snapshot = read_hithink_commodity_options_reference('CZCE', read, 'controlled-source-key')
    contract, = snapshot.contracts
    assert snapshot.source == 'hithink-commodity-options-reference'
    assert snapshot.source_day is None
    assert (contract.source_code, contract.trade_code, contract.query_code) == (
        'RM703MSP2550.CZC', 'RM703MSP2550', 'RM2703MSP2550',
    )
    assert (contract.underlying, contract.contract_month, contract.option_type, contract.expire_date) == (
        'RM2703', '2027-03', 'put', '2027-01-13',
    )


def test_continuous_reference_matches_exact_provider_contract_then_resolves_product():
    ap = {'exchange_code': 'CZCE', 'thscode': 'APZL.CZC', 'ticker': 'AP9999', 'variety_code': None, 'name': '苹果主连'}
    lr = {**ap, 'thscode': 'LRZL.CZC', 'ticker': 'LR9999', 'name': '粳稻主连'}
    main = {'exchange_code': 'CZCE', 'thscode': 'AP705.CZC', 'ticker': 'AP705', 'variety_code': 'AP',
            'list_date': '2026-05-19', 'last_trade_date': '2027-05-17', 'last_delivery_date': '2027-05-20'}
    base = [{**ap, 'variety_code': 'AP'}, {**lr, 'variety_code': 'LR'}, main]

    def response(rows, ms):
        return {'code': 0, 'data': {'item': rows, 'timestamp': 1796976002000 + ms}}

    read = Mock()
    read.json.side_effect = [response([ap, lr], 2), response([main], 3), response(base, 1)]
    result = read_hithink_continuous_reference('CZCE', read, 'controlled-source-key')
    apple, rice = result.contracts
    assert (apple.source_code, apple.product_code, apple.main_contract_source_code, apple.underlying) == (
        'APZL.CZC', 'AP', 'AP705.CZC', 'AP2705',
    )
    assert (rice.source_code, rice.main_contract_source_code, rice.underlying) == ('LRZL.CZC', None, None)
    assert apple.contract_month is None and result.source_day is None
    assert result.source_observed_at == result.source_page_observed_at[-1]

    changed = {**main, 'last_trade_date': '2027-05-19'}
    read.json.side_effect = [response([ap, lr], 2), response([main], 3), response([*base[:2], changed], 1)]
    with pytest.raises(ValueError, match='主力合约与合约基础资料不一致'):
        read_hithink_continuous_reference('CZCE', read, 'controlled-source-key')


CZCE_SAMPLE = b"""<Contracts><Contract>
    <Name>Apple</Name><CtrCd>AP701</CtrCd><PrdCd>AP</PrdCd>
    <PrdTp>&#26399;&#36135;</PrdTp><ExchCd>XZCE</ExchCd>
    <YrCd>2027</YrCd><MnthCd>01</MnthCd><DlvryMnth>01</DlvryMnth>
    <FrstTrdDt>2026-01-19</FrstTrdDt><LstTrdDt>2027-01-14</LstTrdDt>
</Contract></Contracts>"""

CFFEX_SAMPLE = b"""<tradeproperty>
<INDEX><TRADING_DAY>20261211</TRADING_DAY><PRODUCT_ID>IF</PRODUCT_ID>
<INSTRUMENT_ID>IF2612</INSTRUMENT_ID><INSTRUMENT_MONTH>2612</INSTRUMENT_MONTH>
<OPEN_DATE>20260420</OPEN_DATE><END_TRADING_DAY>20261218</END_TRADING_DAY></INDEX>
<INDEX><TRADING_DAY>20261211</TRADING_DAY><PRODUCT_ID>MO</PRODUCT_ID>
<INSTRUMENT_ID>MO2703-P-10000</INSTRUMENT_ID><INSTRUMENT_MONTH>2703</INSTRUMENT_MONTH>
<OPEN_DATE>20260619</OPEN_DATE><END_TRADING_DAY>20270319</END_TRADING_DAY></INDEX>
</tradeproperty>"""


def test_gfex_joins_option_to_deliverable_future_without_imputing_source_day():
    futures = {'code': '0', 'param': {'trade_type': ['0']}, 'data': [{
        'tradeType': '0', 'variety': '碳酸锂', 'varietyOrder': 'lc', 'contractId': 'lc2702',
        'startTradeDate': '20260216', 'endTradeDate': '20270219', 'endDeliveryDate0': '20270224',
    }]}
    options = {'code': '0', 'param': {'trade_type': ['1']}, 'data': [{
        'tradeType': '1 ', 'variety': '碳酸锂', 'varietyOrder': 'lc', 'contractId': 'lc2702-C-100000',
        'startTradeDate': '20260917', 'endTradeDate': '20270108', 'unit': 1,
    }]}
    read = Mock()
    read.read.side_effect = [json.dumps(table).encode() for table in (futures, options)]
    result = read_gfex_contract_reference(read)
    assert result.source_day is None
    future, option = result.contracts
    assert (future.source_code, future.query_code, future.contract_month) == ('lc2702', 'LC2702', '2027-02')
    assert (option.underlying, option.trade_code, option.contract_month) == ('LC2702', 'lc2702-C-100000', '2027-02')
    assert (option.expire_date, option.strike, option.option_type) == ('2027-01-08', '100000', 'call')
    assert [call.kwargs['data']['trade_type'] for call in read.read.call_args_list] == ['0', '1']
    options['data'][0]['contractId'] = 'lc2703-C-100000'
    read.read.side_effect = [json.dumps(table).encode() for table in (futures, options)]
    with pytest.raises(ValueError, match='标的'):
        read_gfex_contract_reference(read)


def test_cffex_reference_separates_futures_and_index_options_across_years():
    read = Mock()
    read.read.return_value = CFFEX_SAMPLE
    result = read_cffex_contract_reference(date(2026, 12, 11), read)
    future, option = result.contracts
    assert result.source_day == '2026-12-11'
    assert (future.query_code, future.kind, future.first_trade_date) == ('IF2612', 'future', '2026-04-20')
    assert (option.query_code, option.kind, option.contract_month, option.underlying, option.option_type) == (
        'MO2703-P-10000', 'option', '2027-03', '000852.SH', 'put',
    )
    assert (option.expire_date, option.last_trade_date, option.strike) == ('2027-03-19', '2027-03-19', '10000')
    read.read.assert_called_once_with('http://www.cffex.com.cn/sj/jycs/202612/11/index.xml')
    read.read.return_value = CFFEX_SAMPLE.replace(b'20270319', b'20270419')
    with pytest.raises(ValueError, match='月份'):
        read_cffex_contract_reference(date(2026, 12, 11), read)


def test_czce_uses_exchange_published_year_instead_of_inference():
    read = Mock()
    read.read.return_value = CZCE_SAMPLE
    result = read_czce_contract_reference(date(2026, 12, 11), read)
    row, = result.contracts
    assert (row.source_code, row.query_code, row.contract_month) == ('AP701', 'AP2701', '2027-01')
    assert row.last_trade_date == '2027-01-14'
    assert result.source_day == '2026-12-11'
    assert datetime.fromisoformat(result.fetched_at).utcoffset().total_seconds() == 0
    read.read.assert_called_once_with(
        'https://www.czce.com.cn/cn/DFSStaticFiles/Future/2026/20261211/FutureDataReferenceData.xml'
    )
    read.read.return_value = CZCE_SAMPLE.replace(b'<YrCd>2027', b'<YrCd>2028')
    with pytest.raises(ValueError, match='交割年月'):
        read_czce_contract_reference(date(2026, 12, 11), read)


def test_sse_reads_far_month_and_preserves_unknown_source_date():
    read = Mock()
    row = {
        'SECURITY_ID': '10012845', 'CONTRACT_ID': '510300C2706M03600',
        'CONTRACT_SYMBOL': '300ETF购6月3600', 'SECURITYNAMEBYID': '300ETF(510300)',
        'CALL_OR_PUT': '认购', 'EXPIRE_DATE': '20270623', 'START_DATE': '20261118',
        'EXERCISE_PRICE': '3.6000', 'CONTRACT_UNIT': '10000',
    }
    read.json.return_value = {'queryDate': '', 'result': [row]}
    result = read_sse_option_contract_reference(read)
    contract, = result.contracts
    assert result.source_day is None
    assert (contract.query_code, contract.underlying, contract.contract_month, contract.option_type) == (
        '10012845', '510300.SH', '2027-06', 'call',
    )
    assert contract.last_trade_date is None
    assert read.json.call_args.args[1]['securityId'] == ''
    read.json.return_value['result'].append(row)
    with pytest.raises(ValueError, match='编码重复'):
        read_sse_option_contract_reference(read)


def test_shfe_group_snapshot_uses_same_day_ine_membership_to_distinguish_exchanges():
    cu = {
        'INSTRUMENTID': 'cu2612', 'COMMODITYID': 'cu', 'COMMODITYNAME': '铜', 'EXCHANGEID': 'SHFE',
        'TRADINGDAY': '20261211', 'STARTDELIVDATE': '20261216', 'OPENDATE': '20251216',
        'EXPIREDATE': '20261215',
    }
    sc = {
        **cu, 'INSTRUMENTID': 'sc2701', 'COMMODITYID': 'sc', 'COMMODITYNAME': '原油',
        'STARTDELIVDATE': '20270104', 'OPENDATE': '20260105', 'EXPIREDATE': '20261231',
    }
    read = Mock()
    read.json.side_effect = [
        {'ContractBaseInfo': [cu, sc]},
        {'ContractBaseInfo': [sc]},
        {'ContractBaseInfo': [cu, sc]},
        {'ContractBaseInfo': [{**sc, 'EXPIREDATE': '20261230'}]},
    ]
    result = read_shfe_contract_reference(date(2026, 12, 11), read)
    row, = result.contracts
    assert (row.exchange, row.source_code, row.query_code) == ('SHFE', 'cu2612', 'CU2612')
    assert result.supporting_source_urls == (
        'https://www.ine.cn/data/busiparamdata/future/ContractBaseInfo20261211.dat',
    )
    with pytest.raises(ValueError, match='同日合约身份不符'):
        read_shfe_contract_reference(date(2026, 12, 11), read)


def test_szse_uses_document_day_and_rejects_conflicting_trade_code():
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = '当日合约'
    sheet.append(['交易日期', '合约编码', '合约代码', '合约简称', '标的证券简称(代码)', '合约类型',
                  '到期日', '行权价', '合约单位', '最后交易日'])
    sheet.append(['2026-12-11', '90008359', '159901C2706M002750', '深证100ETF购6月2750', '深证100ETF(159901)',
                  '认购', '2027-06-23', '2.7500', '10000', '2027-06-23'])
    read = Mock()

    def save():
        stream = BytesIO()
        workbook.save(stream)
        return stream.getvalue()

    read.read.return_value = save()
    result = read_szse_option_contract_reference(read)
    row, = result.contracts
    assert (row.underlying, row.trade_code, row.contract_month, result.source_day) == (
        '159901.SZ', '159901C2706M002750', '2027-06', '2026-12-11',
    )
    sheet['C2'] = '159901P2706M002750'
    read.read.return_value = save()
    with pytest.raises(ValueError, match='交易代码'):
        read_szse_option_contract_reference(read)


def test_mounted_contract_reference_validates_token_and_date_before_one_source_read(monkeypatch):
    monkeypatch.setenv('THESIS_LEDGER_DSA_TOKEN', 'controlled-data-token')
    transport = Mock(return_value=CZCE_SAMPLE)
    monkeypatch.setattr(market_reference_public_common, 'http_bytes', transport)
    app = FastAPI()
    app.include_router(router_v3, prefix='/api/v1')
    client = TestClient(app)
    url = '/api/v1/thesis-ledger/market/derivative-contract-reference'
    headers = {'Authorization': 'Bearer controlled-data-token'}

    assert client.get(url, params={'exchange': 'CZCE', 'tradingDay': '2026-12-11'}).status_code == 401
    assert client.get(url, headers=headers, params={'exchange': 'CZCE'}).status_code == 422
    assert client.get(url, headers=headers, params={'exchange': 'SSE', 'tradingDay': '2026-12-11'}).status_code == 422
    transport.assert_not_called()

    response = client.get(url, headers=headers, params={'exchange': 'CZCE', 'tradingDay': '2026-12-11'})
    assert response.status_code == 200
    value = response.json()
    assert value['source'] == 'czce-futures-reference'
    assert value['sourceDay'] == '2026-12-11'
    assert value['contracts'][0]['sourceCode'] == 'AP701'
    assert value['contracts'][0]['queryCode'] == 'AP2701'
    assert response.headers['Cache-Control'] == 'no-store'
    transport.assert_called_once()
