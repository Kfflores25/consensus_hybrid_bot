"""Anexo de regresión MT5. Reutiliza el doble de la API, nunca importa MetaTrader5."""

import sqlite3
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace as Obj

import pytest

from src.core.models import Position, Quote, Spec
from src.execution.base import BrokerConfig, BrokerError, sync_real, tag, tightened
from src.execution.mt5_adapter import MT5Adapter
from src.storage.repositories import Repo
from test_execution_adapters import PLAN, api as api


@pytest.fixture(autouse=True)
def stop_support(api):
    api.symbol_info.return_value.order_mode = 1 | 16 | 32
    api.symbol_info.return_value.trade_freeze_level = 0


def broker(api, **settings):
    mt = MT5Adapter(BrokerConfig(**settings), "DEMO_MT5", api)
    mt.bind({"EURUSD": "EURUSD.a", "USDJPY": "USDJPY.a"})
    return mt


def test_eightcap_connected_settings():
    from src.config import load, resolve

    cfg = load()
    assert cfg.broker.mt5_time_mode == "SERVER_WALL"
    assert cfg.broker.server_timezone == "Europe/Athens"
    assert not cfg.broker.allow_sltp_fallback
    assert resolve(cfg.aliases, ["NDX100", "UKOUSD", "USOUSD"]) == {
        "NAS100": "NDX100",
        "BRENT": "UKOUSD",
        "WTI": "USOUSD",
    }


def test_paper_margin_rounded_to_zero(api):
    mt = MT5Adapter(BrokerConfig(), "SIMULATION", api)
    mt.bind({"XRPUSD": "XRPUSD"})
    api.order_calc_margin.side_effect = [0, 0.04]
    spec = mt.spec("XRPUSD", 1)
    assert spec.margin_per_lot == pytest.approx(0.04)
    assert spec.volume_min == 0.01
    assert [call.args[2] for call in api.order_calc_margin.call_args_list] == [0.01, 1]
    api.order_send.assert_not_called()


@pytest.mark.parametrize(
    "mode,values", [("DEMO_MT5", [0]), ("SIMULATION", [None]), ("SIMULATION", [0, 0])]
)
def test_missing_margin_still_blocks(api, mode, values):
    mt = MT5Adapter(BrokerConfig(), mode, api)
    mt.bind({"XRPUSD": "XRPUSD"})
    api.order_calc_margin.side_effect = values
    with pytest.raises(BrokerError, match="Margen"):
        mt.spec("XRPUSD", 1)
    api.order_send.assert_not_called()


def position(**updates):
    values = dict(
        identifier=330,
        ticket=803,
        symbol="EURUSD.a",
        type=0,
        volume=PLAN.qty,
        comment=tag(PLAN.signal_id),
        price_open=PLAN.entry,
        sl=PLAN.sl,
        tp=PLAN.tp,
        time=100,
        profit=0,
        swap=0,
        magic=BrokerConfig().magic_number,
    )
    return Obj(**(values | updates))


@pytest.fixture
def pending():
    db = sqlite3.connect(":memory:", isolation_level=None)
    db.row_factory = sqlite3.Row
    for folder in ("execution", "storage"):
        db.executescript((Path(__file__).parents[1] / "src" / folder / "schema.sql").read_text())
    repo = Repo(db, "37", "DEMO_MT5")
    assert repo.reserve(PLAN, 100)
    yield repo
    db.close()


@pytest.mark.parametrize(
    "mode,month,offset", [("UTC", 7, 0), ("SERVER_WALL", 1, 2), ("SERVER_WALL", 7, 3)]
)
def test_utc_tick_bars_recovery_and_settlement(api, pending, monkeypatch, mode, month, offset):
    mt = broker(api, server_timezone="Europe/Athens", mt5_time_mode=mode)
    now = int(datetime(2025, month, 20, 12, tzinfo=timezone.utc).timestamp())
    wall = now + offset * 3600
    monkeypatch.setattr("src.execution.base.time.time", lambda: now)
    api.symbol_info_tick.return_value.time = wall
    assert mt.quote("EURUSD").ts == now
    api.copy_rates_from_pos.return_value = [
        dict(time=wall, open=1, high=2, low=1, close=2, real_volume=0, tick_volume=250000)
    ]
    bar = mt.bars("EURUSD", "H4", 1)[0]
    assert (bar.ts, bar.volume) == (now, 0)
    assert ("EURUSD", "H4") in mt.missing_real_volume
    api.copy_rates_from_pos.return_value[0]["real_volume"] = 2
    assert mt.bars("EURUSD", "H4", 1)[0].volume == pytest.approx(400000)
    assert not mt.missing_real_volume
    api.positions_get.return_value = [position(time=wall)]
    db = pending.db
    for _ in range(2):
        assert sync_real(db, mt, now + 1) == []
    assert tuple(db.execute("SELECT status,position_id FROM orders").fetchone()) == (
        "FILLED",
        "330",
    )
    assert db.execute("SELECT opened_at FROM bot_positions").fetchone()[0] == now
    assert pending.reconcile()
    api.positions_get.return_value = []
    api.history_deals_get.return_value = [
        Obj(
            entry=1,
            reason=4,
            time=wall + 61,
            time_msc=(wall + 61) * 1000,
            profit=-1,
            commission=0,
            swap=0,
            fee=0,
        )
    ]
    assert sync_real(db, mt, now + 65) == ["330"]
    assert db.execute("SELECT closed_at FROM bot_positions").fetchone()[0] == now + 61


@pytest.mark.parametrize("month,day", [(3, 30), (10, 26)])
def test_server_wall_rejects_dst_gap_and_fold(api, month, day):
    mt = broker(api, server_timezone="Europe/Athens", mt5_time_mode="SERVER_WALL")
    wall = int(datetime(2025, month, day, 3, 30, tzinfo=timezone.utc).timestamp())
    api.positions_get.return_value = [position(time=wall)]
    with pytest.raises(BrokerError, match="cambio horario"):
        mt.positions()


@pytest.mark.parametrize(
    "positions", [[position(sl=0)], [position(volume=0.05)], [position(), position(identifier=331)]]
)
def test_pending_stays_blocked_on_unprotected_partial_or_duplicate(api, pending, positions):
    api.positions_get.return_value = positions
    with pytest.raises(BrokerError):
        sync_real(pending.db, broker(api), 120)
    assert not pending.reconcile()


@pytest.mark.parametrize("direction", [-1, 1])
def test_initial_stop_then_tighten_only(direction):
    p = Position("42", "EURUSD", direction, 1, 100, 0, 0, 1, 0)
    quote = Quote(100, 101, 1)
    spec = Spec(1, 1, 2, 1, 1, 1, 1, stop_distance=2)
    stop = 100 - direction * 5
    assert tightened(p, stop, quote, spec) == stop
    with pytest.raises(BrokerError):
        tightened(p, 100, quote, spec)
    with pytest.raises(BrokerError):
        tightened(replace(p, sl=stop), stop - direction, quote, spec)


@pytest.mark.parametrize(
    "ask,cap,expected", [(1.1, 500, 55), (1.1004, 500, 15), (1.10055, 500, 0), (1.1, 2, 2)]
)
def test_remaining_bps_converted_to_whole_points(api, ask, cap, expected):
    api.symbol_info_tick.return_value.ask = ask
    mt = broker(api, max_move_bps=5, deviation_points=1, max_deviation_points=cap)
    assert mt.place(PLAN) == "330"
    assert api.order_send.call_args.args[0]["deviation"] == expected


def test_bps_reject_before_send(api):
    api.symbol_info_tick.return_value.ask = 1.10056
    with pytest.raises(BrokerError, match="tolerancia"):
        broker(api, deviation_points=500).place(PLAN)
    api.order_send.assert_not_called()


@pytest.mark.parametrize("mode", [2, 3])
def test_swap_uses_signed_bid_ask_and_inverse(api, mode):
    info = api.symbol_info.return_value
    info.swap_mode = mode
    info.currency_margin = "JPY"
    eur = api.symbol_info_tick.return_value
    jpy = Obj(bid=150, ask=151, time=eur.time)
    api.symbol_select.side_effect = lambda name, enabled: name in ("EURUSD.a", "USDJPY.a")
    api.symbol_info_tick.side_effect = {"EURUSD.a": eur, "USDJPY.a": jpy}.get
    mt = broker(api)
    spec = mt.spec("EURUSD", 1)
    assert spec.swap_long == pytest.approx(-3 * eur.ask if mode == 2 else -3 / jpy.bid)
    assert spec.swap_short == pytest.approx(eur.bid if mode == 2 else 1 / jpy.ask)
    info.currency_margin = info.currency_base = "CHF"
    with pytest.raises(BrokerError, match="EURUSD.*CHF"):
        mt.spec("EURUSD", 1)


@pytest.mark.parametrize(
    "execution,flags,filling", [(0, 0, 0), (1, 0, 0), (2, 1, 0), (2, 2, 1), (3, 0, 2), (3, 2, 1)]
)
def test_filling_by_execution_mode(api, execution, flags, filling):
    api.ORDER_FILLING_FOK, api.ORDER_FILLING_IOC, api.ORDER_FILLING_RETURN = 0, 1, 2
    api.symbol_info.return_value.trade_exemode = execution
    api.symbol_info.return_value.filling_mode = flags
    broker(api).place(PLAN)
    assert api.order_send.call_args.args[0]["type_filling"] == filling


def test_market_forbids_return(api):
    api.symbol_info.return_value.filling_mode = 0
    with pytest.raises(BrokerError, match="política"):
        broker(api).place(PLAN)
    api.order_send.assert_not_called()


@pytest.mark.parametrize(
    "rejection,execution,enabled",
    [
        (None, 2, True),
        (Obj(retcode=10016), 2, False),
        (Obj(retcode=10016), 3, True),
        (Obj(retcode=10016, order=19), 2, True),
        (Obj(retcode=10010), 2, True),
    ],
)
def test_no_blind_resubmission(api, rejection, execution, enabled):
    api.order_send.return_value = rejection
    api.symbol_info.return_value.trade_exemode = execution
    with pytest.raises(BrokerError):
        broker(api, allow_sltp_fallback=enabled).place(PLAN)
    api.order_send.assert_called_once()


@pytest.mark.parametrize("field,value", [("order_mode", 1), ("trade_freeze_level", 500)])
def test_no_unprotected_deal_if_stops_cannot_be_applied(api, field, value):
    setattr(api.symbol_info.return_value, field, value)
    api.order_send.return_value = Obj(retcode=10016)
    with pytest.raises(BrokerError):
        broker(api, allow_sltp_fallback=True).place(PLAN)
    api.order_send.assert_called_once()


@pytest.mark.parametrize("check_rejection", [True, False])
def test_market_rejection_then_protect_by_ticket_and_verify(api, check_rejection):
    done = Obj(retcode=10009, order=330)
    invalid = Obj(retcode=10016)
    if check_rejection:
        api.order_check.side_effect = [invalid, Obj(retcode=0), Obj(retcode=0)]
    else:
        api.order_send.side_effect = [invalid, done, done]
    api.positions_get.side_effect = [[], [], [position(sl=0, tp=0)], [position()]]
    assert broker(api, allow_sltp_fallback=True).place(PLAN) == "330"
    sent = [c.args[0] for c in api.order_send.call_args_list]
    assert len(sent) == (2 if check_rejection else 3)
    assert "sl" not in sent[-2] and "tp" not in sent[-2]
    assert sent[-1] == dict(
        action=api.TRADE_ACTION_SLTP,
        symbol="EURUSD.a",
        position=803,
        sl=PLAN.sl,
        tp=PLAN.tp,
        magic=BrokerConfig().magic_number,
    )


def test_uncertain_unprotected_entry_stays_pending_even_on_restart(api, pending):
    api.positions_get.side_effect = [[], [], [position(sl=0, tp=0)]]
    api.order_send.side_effect = [Obj(retcode=10016), None, None]
    with pytest.raises(BrokerError, match="URGENTE"):
        broker(api, allow_sltp_fallback=True).place(PLAN)
    assert api.order_send.call_count == 3
    assert api.order_send.call_args.args[0]["action"] == api.TRADE_ACTION_SLTP
    api.positions_get.side_effect = None
    api.positions_get.return_value = [position(sl=0, tp=0)]
    with pytest.raises(BrokerError, match="URGENTE"):
        sync_real(pending.db, broker(api), 120)
    assert not pending.reconcile()
