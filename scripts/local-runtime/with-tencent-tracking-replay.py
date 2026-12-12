"""在隔离 DSA HTTP 与 PostgreSQL 中采集或回放腾讯实源行情，供 Worker/Server 联验。"""

import asyncio
import json
import os
from pathlib import Path
import secrets
import socket
import sys
from datetime import datetime, timezone
from tempfile import TemporaryDirectory
from unittest.mock import patch

import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


async def serve(receipts, work, command):
    from api.data_app import create_app
    from api.thesis_ledger_minute_subscriptions import ScreeningMinuteSubscriptions
    from api.thesis_ledger_tencent_screening import TencentTrackingCollector
    from data_provider.tencent_intraday import collect_five_minute_closes, read_minute
    from src.services.thesis_ledger_minute_contract_v1 import MinuteResult
    from src.services.thesis_ledger_provider_runtime import get_thesis_ledger_runtime

    def tick():
        return json.loads((work / 'tick.json').read_text())

    def collect(query, context, *, labels):
        step = tick()
        source = receipts / (step['frame'] + '-' + query.symbol + '.json')
        capture = {}

        def transport(query, context):
            if os.environ.get('TENCENT_TRACKING_LIVE') == '1':
                assert query.symbol in {'600036.SH', '002371.SZ'}
                started = datetime.now(timezone.utc)
                result = read_minute(query, context)
                capture.update(start=started.isoformat(), finished=datetime.now(timezone.utc).isoformat(),
                               result=result.model_dump(mode='json'))
                with source.open('x') as raw:
                    json.dump(capture, raw, ensure_ascii=False)
            else:
                capture.update(json.loads(source.read_text()))
                result = MinuteResult.model_validate(capture['result'])
            assert (result.symbol, result.source, result.timeframe) == (query.symbol, 'tencent', '5m')
            return result

        def finished_at():
            return datetime.fromisoformat(capture['finished']) if capture else datetime.now(timezone.utc)

        with patch('data_provider.tencent_intraday.read_minute', side_effect=transport) as native:
            inserted = collect_five_minute_closes(query, context, labels=labels, finished_at=finished_at)
            native.assert_called_once()
        with (work / 'acquisition.jsonl').open('a') as log:
            print(json.dumps(dict(frame=step['frame'], symbol=query.symbol, finished=capture['finished'],
                                  inserted=inserted)), file=log)
        return inserted

    runtime = get_thesis_ledger_runtime()
    runtime.store.save_provider_config('tencent', {'requestId':'worker-replay', 'enabled':True})
    def reject(*args, **kwargs):
        raise AssertionError('试筛读取绕过已确认的腾讯行情')
    runtime.execute_market_bars_v3 = reject
    app = create_app()
    service = ScreeningMinuteSubscriptions(tencent=TencentTrackingCollector(
        now=lambda: datetime.fromisoformat(tick()['at']), collect=collect))
    app.state.screening_minute_subscriptions = service
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        listener.listen()
        server = uvicorn.Server(uvicorn.Config(app, lifespan='off', log_level='error', access_log=False))
        running = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(30):
                while not server.started:
                    if running.done():
                        await running
                    await asyncio.sleep(.05)
            env = {k:v for k,v in os.environ.items() if not k.startswith('DSA_POSTGRES_')}
            env.update(DSA_BASE_URL=f'http://127.0.0.1:{listener.getsockname()[1]}', DSA_TIMEOUT_MS='30000',
                       TENCENT_WORKER_RECEIPTS=str(receipts), TENCENT_WORKER_CONTROL=str(work),
                       CREDENTIAL_ENCRYPTION_KEY=secrets.token_hex(32), REDIS_URL='redis://127.0.0.1:1',
                       STRATEGY_IDENTITY_MODE='account')
            child = await asyncio.create_subprocess_exec(*command, env=env)
            if await child.wait():
                raise RuntimeError('Worker/Server 联验命令失败')
        finally:
            await service.stop()
            server.should_exit = True
            await running


if __name__ == '__main__':
    if (os.getenv('DSA_POSTGRES_DB') != 'dsa_fixture' or os.getenv('DSA_POSTGRES_HOST') != '127.0.0.1'
            or len(sys.argv)<5 or sys.argv[2]!='--'):
        raise SystemExit('用法：在隔离专库内运行 <程序> <采样目录> -- <业务验收命令>')
    with TemporaryDirectory(prefix='tencent-worker-') as tmp:
        os.environ.update(DATABASE_PATH=str(Path(tmp)/'control.db'), THESIS_LEDGER_FIXTURE_MODE='false',
                          THESIS_LEDGER_DSA_SECRET_KEY=secrets.token_hex(32), THESIS_LEDGER_DSA_TOKEN=secrets.token_hex(24),
                          THESIS_LEDGER_CONTROL_TOKEN=secrets.token_hex(24))
        asyncio.run(serve(Path(sys.argv[1]).resolve(), Path(tmp), sys.argv[3:]))
