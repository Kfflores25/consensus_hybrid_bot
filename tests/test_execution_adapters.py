import sqlite3
import json
from dataclasses import asdict
import time
from pathlib import Path
from types import SimpleNamespace as Obj
from unittest.mock import Mock

import httpx
import pytest

from src.core.models import OrderPlan
from src.execution.base import BrokerConfig, BrokerError, record_real, sync_real, tag
from src.execution.mt5_adapter import MT5Adapter
from src.execution.tradelocker_adapter import TradeLockerAdapter


PLAN = OrderPlan("signal-1", "EURUSD", "forex", 1, 0.1, 1.1, 1.098, 1.104, 0.5, 110, 21)


@pytest.fixture
def api(monkeypatch):
    monkeypatch.delenv("ALLOW_LIVE_TRADING", raising=False)
    monkeypatch.delenv("MT5_LOGIN", raising=False)
    m = Mock(
        ACCOUNT_TRADE_MODE_DEMO=0,
        ACCOUNT_TRADE_MODE_REAL=2,
        ORDER_TYPE_BUY=0,
        ORDER_TYPE_SELL=1,
        SYMBOL_TRADE_EXECUTION_MARKET=2,
        TRADE_RETCODE_DONE=10009,
        POSITION_TYPE_BUY=0,
    )
    m.terminal_info.return_value = Obj(connected=True, trade_allowed=True, tradeapi_disabled=False)
    m.account_info.return_value = Obj(
        login=37,
        balance=4900,
        equity=4900,
        margin=0,
        margin_free=4900,
        currency="USD",
        server="mock",
        company="mock",
        trade_mode=0,
        trade_allowed=True,
        trade_expert=True,
        limit_orders=100,
        leverage=100,
    )
    m.symbol_info.return_value = Obj(
        name="EURUSD.a",
        trade_tick_size=0.00001,
        volume_min=0.01,
        volume_max=50,
        volume_step=0.01,
        swap_long=-3,
        swap_short=1,
        swap_mode=1,
        point=0.00001,
        currency_base="EUR",
        currency_margin="EUR",
        trade_stops_level=10,
        filling_mode=1,
        trade_exemode=2,
        digits=5,
        trade_tick_value_loss=1,
        trade_tick_value=1,
    )
    m.symbol_info_tick.return_value = Obj(bid=1.09999, ask=1.1, time=int(time.time()))
    m.positions_get.return_value = ()
    m.order_calc_margin.return_value = 11
    m.order_check.return_value = Obj(retcode=0)
    m.order_send.return_value = Obj(retcode=10009, order=330)
    return m


def test_mt5_mode_and_terminal_restrictions(api):
    with pytest.raises(BrokerError):
        MT5Adapter(BrokerConfig(), "LIVE", api)
    api.account_info.return_value.trade_mode = 2
    with pytest.raises(BrokerError):
        MT5Adapter(BrokerConfig(), "DEMO_MT5", api)
    sim = MT5Adapter(BrokerConfig(), "SIMULATION", api)
    sim.bind({"EURUSD": "EURUSD.a"})
    with pytest.raises(BrokerError):
        sim.place(PLAN)
    api.order_send.assert_not_called()


def test_mt5_entry_protection_reconnect_and_identity(api):
    cfg = BrokerConfig()
    demo = MT5Adapter(cfg, "DEMO_MT5", api)
    demo.bind({"EURUSD": "EURUSD.a"})
    api.account_info.side_effect = [None, api.account_info.return_value]
    assert demo.account().details["suggested_tier"] == 5000
    assert api.initialize.call_count == 2
    api.account_info.side_effect = None
    s = demo.spec("EURUSD", 1)
    assert s.margin_per_lot == 1100 and s.swap_long == -3
    assert demo.place(PLAN) == "330"
    request = api.order_send.call_args.args[0]
    assert request["sl"] == PLAN.sl and request["tp"] == PLAN.tp
    assert request["magic"] == cfg.magic_number and request["comment"] == tag(PLAN.signal_id)
    assert request["symbol"] == "EURUSD.a"
    api.account_info.return_value.login = 45
    with pytest.raises(BrokerError):
        demo.place(PLAN)
    api.order_send.assert_called_once()


def test_mt5_stale_tick_and_uncertain_execution_are_not_retried(api):
    mt = MT5Adapter(BrokerConfig(), "DEMO_MT5", api)
    mt.bind({"EURUSD": "EURUSD.a"})
    api.symbol_info_tick.return_value.time -= 5000
    with pytest.raises(BrokerError):
        mt.place(PLAN)
    api.symbol_info_tick.return_value.time += 5000
    api.order_send.return_value = None
    with pytest.raises(BrokerError):
        mt.place(PLAN)
    api.order_send.assert_called_once()


@pytest.mark.parametrize("interrupted", [True, False])
def test_mt5_merge_real_history_and_net_pnl(api, interrupted):
    cfg = BrokerConfig()
    mt = MT5Adapter(cfg, "DEMO_MT5", api)
    mt.bind({"EURUSD": "EURUSD.a"})
    db = sqlite3.connect(":memory:", isolation_level=None)
    db.row_factory = sqlite3.Row
    db.executescript((Path(__file__).parents[1] / "src/execution/schema.sql").read_text())
    db.executescript((Path(__file__).parents[1] / "src/storage/schema.sql").read_text())
    db.execute(
        "INSERT INTO orders VALUES (?,?,?,?,?,?,?,NULL)",
        (PLAN.signal_id, "37", "DEMO_MT5", 100, PLAN.symbol, json.dumps(asdict(PLAN)), "PENDING"),
    )
    if not interrupted:
        record_real(db, mt, PLAN, "330", 100)
    api.positions_get.return_value = [
        Obj(
            identifier=330,
            ticket=800,
            symbol="EURUSD.a",
            type=0,
            volume=0.1,
            comment=tag(PLAN.signal_id),
            price_open=1.1,
            sl=PLAN.sl,
            tp=PLAN.tp,
            time=100,
            profit=10,
            swap=-1,
            magic=cfg.magic_number,
        )
    ]
    assert not sync_real(db, mt, 150)
    assert db.execute("SELECT signal_id FROM bot_positions").fetchone()[0] == PLAN.signal_id
    mt.close("330")
    assert api.order_send.call_args.args[0]["position"] == 800
    api.positions_get.return_value = []
    api.history_deals_get.return_value = []
    with pytest.raises(BrokerError):
        sync_real(db, mt, 200)
    api.history_deals_get.return_value = [
        Obj(entry=0, reason=0, time=100, time_msc=100000, profit=0, commission=-0.5, swap=0, fee=0),
        Obj(entry=1, reason=5, time=180, time_msc=180000, profit=8, commission=0, swap=-1, fee=0),
    ]
    assert sync_real(db, mt, 200) == ["330"]
    assert not sync_real(db, mt, 205)
    assert tuple(db.execute("SELECT pnl,exit_reason FROM bot_positions").fetchone()) == (6.5, "TP")
    db.close()


@pytest.fixture
def tl(monkeypatch):
    for k, v in dict(
        TL_ACCOUNT_ID="67",
        TL_SERVER="test",
        TL_PASSWORD="example",
        TL_EMAIL="test",
        ALLOW_LIVE_TRADING="I_UNDERSTAND_THE_RISK",
    ).items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr("src.execution.tradelocker_adapter.time.sleep", lambda _: None)
    cfg = BrokerConfig(
        adapter="TRADELOCKER",
        tradelocker_environment="live",
        tradelocker_leverage=100,
        tradelocker_specs={
            "EURUSD": dict(
                volume_min=0.01,
                volume_step=0.01,
                volume_max=30,
                tick_size=0.00001,
                tick_value=1,
                margin_per_lot=1100,
                notional_per_lot=110000,
                swap_long=-3,
                swap_short=1,
                stop_distance=0.0001,
            )
        },
    )
    layout = {
        "accountDetails": "availableFunds openNetPnL balance initialMarginReq",
        "ordersHistory": "id status positionId",
        "orders": "id stopPrice price",
        "positions": "id tradableInstrumentId stopLossId takeProfitId side qty avgPrice openDate unrealizedPl strategyId",
    }
    requests = []

    def response(req):
        requests.append(req)
        path = req.url.path.split("/")[-1]
        n = sum(r.url.path == req.url.path for r in requests)
        if path in ("token", "refresh"):
            return httpx.Response(200, json={"accessToken": path, "refreshToken": "refresh"})
        if path == "all-accounts":
            return httpx.Response(
                200, json={"accounts": [{"id": 67, "currency": "USD", "accNum": 4}]}
            )
        assert req.headers["accNum"] == "4"
        if path == "quotes" and n == 1:
            return httpx.Response(401)
        if path == "quotes":
            assert req.headers["Authorization"] == "Bearer refresh"
        if path == "instruments" and n == 1:
            return httpx.Response(429)
        payloads = {
            "config": {
                k + "Config": {"columns": [{"id": i} for i in v.split()]} for k, v in layout.items()
            },
            "instruments": {
                "instruments": [
                    {
                        "name": "EURUSD",
                        "tradableInstrumentId": 9,
                        "routes": [{"id": 1, "type": "INFO"}, {"id": 2, "type": "TRADE"}],
                    }
                ]
            },
            "positions": {"positions": []},
            "state": {"accountDetailsData": [4000, -100, 5000, 900]},
            "quotes": {"bp": 1.09999, "ap": 1.1},
            "orders": {"orderId": "181"},
            "ordersHistory": {"ordersHistory": [["181", "Filled", "429"]]},
        }
        if path == "orders" and n > 1:
            if req.method == "POST":
                return httpx.Response(503)
        if path == "positions" and getattr(client, "opened", False):
            payloads[path] = {
                "positions": [
                    [
                        "429",
                        "9",
                        "7",
                        "8",
                        "buy",
                        0.1,
                        1.1,
                        1704067200000,
                        -1.5,
                        f"CH{cfg.magic_number}-" + tag(PLAN.signal_id),
                    ]
                ]
            }
        if path == "orders" and req.method == "GET":
            payloads[path] = {"orders": [["7", 1.098, None], ["8", None, 1.104]]}
        if req.method in ("DELETE", "PATCH"):
            return httpx.Response(200, json={"s": "ok"})
        return httpx.Response(200, json={"s": "ok", "d": payloads[path]})

    client = httpx.Client(
        transport=httpx.MockTransport(response), base_url="https://example.invalid"
    )
    yield cfg, client, requests
    client.close()


def test_tl_auth_refresh_429_routing_and_unknown_post(tl):
    cfg, client, requests = tl
    broker = TradeLockerAdapter(cfg, "LIVE", client)
    assert broker.symbols() == ["EURUSD"]
    broker.bind({"EURUSD": "EURUSD"})
    assert broker.account().equity == 4900
    assert broker.place(PLAN) == "429"
    with pytest.raises(BrokerError):
        broker.place(PLAN)
    orders = [r for r in requests if r.url.path.endswith("/orders")]
    assert len(orders) == 2
    assert json.loads(orders[0].content)["routeId"] == 2
    assert json.loads(orders[0].content)["stopLoss"] == 1.098


def test_tl_owned_stop_lookup_trail_partial_exit(tl):
    cfg, client, requests = tl
    broker = TradeLockerAdapter(cfg, "LIVE", client)
    broker.symbols()
    broker.bind({"EURUSD": "EURUSD"})
    client.opened = True
    (p,) = broker.positions()
    assert p.owned and p.sl == PLAN.sl and p.tp == PLAN.tp
    assert p.opened_at == 1704067200
    broker.trail(p.position_id, 1.099)
    assert requests[-1].method == "PATCH"
    assert json.loads(requests[-1].content)["takeProfit"] == PLAN.tp
    broker.close(p.position_id, 0.5)
    assert requests[-1].method == "DELETE"
    assert json.loads(requests[-1].content)["qty"] == "0.05"


def test_tl_simulation_read_only(tl):
    cfg, client, requests = tl
    broker = TradeLockerAdapter(cfg, "SIMULATION", client)
    broker.symbols()
    broker.bind({"EURUSD": "EURUSD"})
    with pytest.raises(BrokerError):
        broker.place(PLAN)
    assert not any(r.url.path.endswith("/orders") for r in requests)
