import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest

from src.core.models import AccountState, OrderPlan, Quote, Spec
from src.execution.base import BrokerError
from src.execution.dry_run import RealisticPaperBroker


class Feed:
    now = 1704067200
    bid = 100.0
    spec_data = Spec(0.1, 0.1, 10, 0.01, 1, 100, 10000, -2, 1)

    def account(self):
        return AccountState("123", 99999, 99999, 0, 99999, 100, {})

    def quote(self, symbol):
        return Quote(self.bid, self.bid + 0.1, self.now)

    def spec(self, symbol, direction):
        return self.spec_data


def order(direction=1, crypto=False):
    return OrderPlan(
        "abc",
        "BTCUSD" if crypto else "EURUSD",
        "crypto" if crypto else "forex",
        direction,
        1,
        100.1 if direction == 1 else 100,
        100 - direction * 2,
        100 + direction * 3,
        0 if crypto else 5,
        100,
        205,
    )


@pytest.fixture()
def paper():
    db = sqlite3.connect(":memory:", isolation_level=None)
    db.row_factory = sqlite3.Row
    db.executescript((Path(__file__).parents[1] / "src/execution/schema.sql").read_text())
    broker = RealisticPaperBroker(db, Feed(), 5000, 0, 1, "UTC")
    yield broker
    db.close()


@pytest.mark.parametrize("side,entry,fee", [(1, 100.1, 5), (-1, 100, 0)])
def test_market_sides_and_fees(paper, side, entry, fee):
    pid = paper.place(order(side, not fee))
    (p,) = paper.positions()
    assert p.entry == entry and p.pnl == pytest.approx(-10 - fee)
    assert paper.account().margin == 100
    assert paper.account().balance == 5000 - fee
    paper.close(pid)
    assert paper.account().equity == pytest.approx(4990 - fee)
    assert paper.account().free_margin == paper.account().balance


def test_sl_with_market_gap_and_slippage(paper):
    paper.slippage_bps = 10
    pid = paper.place(order())
    assert paper.positions()[0].entry == pytest.approx(100.1 * 1.001)
    paper.provider.bid = 96
    assert paper.mark(paper.provider.now) == [pid]
    assert paper.account().balance == pytest.approx(4995 + (96 * 0.999 - 100.1 * 1.001) * 100)
    assert paper.mark(paper.provider.now) == []


def test_short_tp_on_ask_and_no_positive_gap_bonus(paper):
    pid = paper.place(order(-1, True))
    paper.provider.bid = 96.95
    assert not paper.mark(paper.provider.now)
    paper.provider.bid = 95
    assert paper.mark(paper.provider.now) == [pid]
    assert paper.account().balance == pytest.approx(5300)


def test_rollover_partial_close_restart_and_idempotency(paper):
    pid = paper.place(order())
    paper.provider.now += 3599
    paper.mark(paper.provider.now)
    assert paper.account().balance == 4995
    paper.provider.now += 1
    paper.mark(paper.provider.now)
    paper = RealisticPaperBroker(paper.db, paper.provider, 5000, 0, 1, "UTC")
    paper.mark(paper.provider.now)
    assert paper.account().balance == 4993
    with pytest.raises(sqlite3.IntegrityError):
        paper.place(order())
    paper.close(pid, 0.5)
    assert paper.account().margin == 50
    assert paper.account().balance == pytest.approx(4988)
    assert paper.account().equity == pytest.approx(4983)
    paper.provider.now += 86400 * 2
    paper.close(pid)
    assert paper.account().balance == pytest.approx(4981)


@pytest.mark.parametrize("qty", [0, 0.05, 0.11, 10.1, float("nan")])
def test_volume_rejected(paper, qty):
    with pytest.raises(BrokerError):
        paper.place(replace(order(), qty=qty))
    assert paper.account().balance == 5000


@pytest.mark.parametrize("field", ["margin_per_lot", "notional_per_lot"])
def test_margin_and_leverage(paper, field):
    paper.provider.spec_data = replace(Feed.spec_data, **{field: 500000})
    with pytest.raises(BrokerError, match="Margen"):
        paper.place(order())


def test_position_limit_and_trail(paper):
    for i in range(10):
        pid = paper.place(replace(order(), signal_id=str(i), symbol=f"T{i}"))
    with pytest.raises(BrokerError, match="diez"):
        paper.place(order())
    with pytest.raises(BrokerError):
        paper.trail(pid, 97)
    paper.trail(pid, 99)
    paper.provider.bid = 99
    assert paper.mark(paper.provider.now) == [pid]
