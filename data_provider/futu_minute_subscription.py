"""一条 OpenD 连接上的港股五分钟订阅和显式未复权读取。"""

from threading import Lock

from data_provider.futu_market import FutuMarketError, futu_security
from data_provider.futu_quote_rights import quote_right_state, read_quote_rights


class FutuFiveMinuteConnection:
    def __init__(self, host, port, counts, sdk=None):
        if sdk is None:
            import futu as sdk
        self.sdk = sdk
        self.counts = counts
        self.ctx = sdk.OpenQuoteContext(host=host, port=port, is_async_connect=True)
        self.ctx.set_sync_query_connect_timeout(4)
        self.identity = None
        self.active = set()
        self.release_pending = False
        self._notices = {}
        self._lock = Lock()
        receive = self._remember

        class KlineNotice(sdk.CurKlineHandlerBase):
            def on_recv_rsp(self, packet):
                ret, rows = super().on_recv_rsp(packet)
                if ret == sdk.RET_OK:
                    receive(rows)
                return ret, rows

        self.ctx.set_handler(KlineNotice())

    def _remember(self, rows):
        # 回调只标记哪些标签发生了变化。SDK 线程不读取或写入专库。
        with self._lock:
            for row in rows.itertuples(index=False):
                if row.k_type != self.sdk.KLType.K_5M:
                    continue
                by_time = self._notices.setdefault(row.code, {})
                by_time[row.time_key] = tuple(str(getattr(row, key)) for key in
                                              ("open", "high", "low", "close", "volume", "turnover"))
                if len(by_time) > 4:
                    del by_time[min(by_time)]

    def notice(self, symbol, labels):
        # 形成中的柱不改变已收线标签的版本。较晚的更正会重新触发显式未复权读取。
        with self._lock:
            markers = self._notices.get(futu_security(symbol)[0], {})
            return tuple(markers.get(label) for label in labels)

    def session(self):
        return self.ctx.get_login_user_id(), self.ctx.get_sync_conn_id()

    def reconcile(self, symbols):
        sdk, ctx = self.sdk, self.ctx
        # 独占本连接，仅使用它自己的订阅明细；remain 是该账户当前剩余额度。
        ret, state = ctx.query_subscription(is_all_conn=False)
        if ret != sdk.RET_OK:
            raise FutuMarketError("subscription_unavailable", "无法核对本连接的订阅")
        identity = self.session()
        if not all(identity):
            raise FutuMarketError("subscription_unavailable", "OpenD 当前登录或连接不可用")
        current = set(state["sub_list"].get(sdk.SubType.K_5M, []))
        wanted = {futu_security(symbol)[0]: symbol for symbol in symbols}
        if wanted and quote_right_state(read_quote_rights(ctx, sdk), "HK") != "allowed":
            raise FutuMarketError("permission_denied", "港股实时行情权限不可用")
        release = sorted(current - wanted.keys())
        if release:
            self.counts["unsubscribeCalls"] += 1
            ret, _ = ctx.unsubscribe(release, [sdk.SubType.K_5M])
            if ret == sdk.RET_OK:
                current.difference_update(release)
        remaining = state["remain"]
        if type(remaining) is not int or remaining < 0:
            raise FutuMarketError("subscription_unavailable", "订阅额度无效")
        acquire = sorted(wanted.keys() - current)[:remaining]
        if acquire:
            self.counts["subscribeCalls"] += 1
            ret, _ = ctx.subscribe(acquire, [sdk.SubType.K_5M], subscribe_push=True)
            if ret != sdk.RET_OK:
                raise FutuMarketError("subscription_unavailable", "富途未接受五分钟订阅")
            current.update(acquire)
        if self.session() != identity:
            raise FutuMarketError("subscription_unavailable", "读取期间 OpenD 已换连接")
        self.identity = identity
        self.active = {symbol for code, symbol in wanted.items() if code in current}
        self.release_pending = bool(current - wanted.keys())
        with self._lock:
            self._notices = {code: notices for code, notices in self._notices.items() if code in current}
        return current

    def read(self, symbol):
        code = futu_security(symbol)[0]
        self.counts["readCalls"] += 1
        # 最近窗口还可能包含一根形成中的柱，给相邻两根收线留出空间。
        ret, rows = self.ctx.get_cur_kline(code, 3, ktype=self.sdk.KLType.K_5M, autype=self.sdk.AuType.NONE)
        if ret != self.sdk.RET_OK:
            raise FutuMarketError("upstream_failure", "实时五分钟行情未就绪")
        if not rows.empty and ("code" not in rows or not rows["code"].eq(code).all()):
            raise FutuMarketError("invalid_response", "实时分钟响应包含其他证券")
        return rows

    def close(self):
        self.ctx.close()
