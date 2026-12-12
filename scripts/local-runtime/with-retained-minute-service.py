"""用隔离控制库启动正式 DSA HTTP 路由，为主仓分钟行情验收统计价格调用。"""

import argparse
import asyncio
import os
from pathlib import Path
import secrets
import socket
import sys
from tempfile import TemporaryDirectory

import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


async def verify(command):
    from api.data_app import create_app
    from src.services.thesis_ledger_provider_runtime import get_thesis_ledger_runtime

    runtime = get_thesis_ledger_runtime()
    runtime.store.save_provider_config("futu", {"requestId": "m1-config", "enabled": True, "credentials": {
        "method": "opend", "values": {"host": "127.0.0.1", "port": "1"}}})
    key = {"kind": "bar", "market": "HK", "assetType": "STOCK", "capability": "MINUTE_BAR",
           "timeframe": "5m", "adjustment": "none"}
    desired = {"contractVersion": 1, "consumer": "thesis-ledger", "requestId": "m1-policy", "revision": 203,
               "enabled": True, "routes": [{"key": key, "targets": [{"providerId": "futu", "upstreamSource": "futu"}]}]}
    applied = runtime.store.apply_policy_v3(desired)
    assert applied["effective"]["routes"][0]["targets"][0]["eligible"]
    upstream = 0
    reads = 0

    def count_price_call(*args, **kwargs):
        nonlocal upstream
        upstream += 1
        raise AssertionError("隔离样本的新增历史预算为零")

    runtime.execute_market_bars_v3 = count_price_call
    app = create_app()

    @app.middleware("http")
    async def count_requests(request, call_next):
        nonlocal reads
        if request.url.path == "/api/v1/thesis-ledger/market/chart-bars":
            reads += 1
        return await call_next(request)

    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        url = "http://127.0.0.1:" + str(listener.getsockname()[1])
        server = uvicorn.Server(uvicorn.Config(app, lifespan="off", log_level="error", access_log=False))
        service = asyncio.create_task(server.serve(sockets=[listener]))
        client = None
        try:
            async with asyncio.timeout(30):
                while not server.started:
                    if service.done():
                        await service
                        raise RuntimeError("隔离服务提前退出")
                    await asyncio.sleep(0.05)
            client = await asyncio.create_subprocess_exec(*command, env={
                **{k: os.environ[k] for k in ("PATH", "HOME", "TMPDIR", "THESIS_LEDGER_DSA_TOKEN",
                                              "THESIS_LEDGER_CONTROL_TOKEN") if k in os.environ},
                "DSA_BASE_URL": url, "DSA_TIMEOUT_MS": "30000", "DATABASE_URL": "postgresql://unused@127.0.0.1:1/unused",
                "REDIS_URL": "redis://127.0.0.1:1", "CREDENTIAL_ENCRYPTION_KEY": secrets.token_hex(24),
            })
            async with asyncio.timeout(150):
                code = await client.wait()
            if code:
                raise RuntimeError(f"消费侧验收退出码 {code}")
            if not reads or upstream:
                raise AssertionError(f"DSA 图表请求 {reads}，上游价格请求 {upstream}")
            print(f"DSA 进程 {os.getpid()}，图表 HTTP 请求 {reads}，上游价格请求 {upstream}。", flush=True)
        finally:
            if client and client.returncode is None:
                client.kill()
                await client.wait()
            server.should_exit = True
            await service


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args().command
    if (not __debug__ or args[:1] != ["--"] or len(args) < 2
            or os.getenv("DSA_ISOLATED_MAIN_DB") != "ledger_fixture" or os.getenv("DSA_POSTGRES_DB") != "dsa_fixture"
            or os.getenv("DSA_POSTGRES_HOST") != "127.0.0.1"):
        parser.error("请在 P1 的隔离专库入口内传入 -- <消费侧验证命令>")
    with TemporaryDirectory(prefix="dsa-m1-control-") as directory:
        os.environ.update(DATABASE_PATH=str(Path(directory) / "control.db"), THESIS_LEDGER_FIXTURE_MODE="false",
                          THESIS_LEDGER_DSA_SECRET_KEY=secrets.token_hex(32),
                          THESIS_LEDGER_DSA_TOKEN=secrets.token_hex(24), THESIS_LEDGER_CONTROL_TOKEN=secrets.token_hex(24))
        asyncio.run(verify(args[1:]))


if __name__ == "__main__":
    main()
