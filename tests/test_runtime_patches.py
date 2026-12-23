"""Pruebas de regresión sin terminal, API ni estado del usuario."""

import asyncio
import os
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pytest
from src import config
from src.compliance.eightcap_guard import Blocked, ComplianceEngine, legs
from src.core.models import OrderPlan, Quote, Spec, Position
from src.execution.base import BrokerError
from src.execution.dry_run import RealisticPaperBroker
from src.execution.offline import OfflineProvider
from src.main import Bot
from src.notifications.telegram_bot import Telegram
from src.risk.guardrails import guard
from src.storage.db import connect, backup


def stamp(day, hour=12):
    return int(datetime(2024, 1, day, hour, tzinfo=timezone.utc).timestamp())


class Feed(OfflineProvider):
    def __init__(self, c):
        super().__init__(c)
        self.now = stamp(5, 20)
        self.missing = set()

    def quote(self, symbol):
        if symbol in self.missing:
            raise BrokerError("Sin tick")
        return Quote(100.0, 100.01, self.now)

    def spec(self, symbol, direction):
        return Spec(0.01, 0.01, 100.0, 0.01, 1.0, 100.0, 10000.0, -2.0, 1.0)


def plan(symbol="EURUSD", market="forex"):
    return OrderPlan("test" + symbol, symbol, market, 1, 0.1, 100.01, 99.0, 102.0, 0.0, 10.0, 10.1)


@pytest.fixture
def book(cfg, repo):
    return RealisticPaperBroker(
        repo.db, Feed(cfg), 5000, 0, 0, "UTC", max_trades=cfg.risk.max_trades, triple_swap=True
    )


def test_legacy_open_position_recovers_market_before_swap(book, repo):
    book.provider.now = stamp(3)
    old = plan("BTCUSD", "crypto")
    assert repo.claim(old.signal_id, book.provider.now, old.symbol, {})
    assert repo.reserve(old, book.provider.now)
    book.place(old)
    repo.db.execute("DELETE FROM paper_marks")
    book.provider.now = stamp(4)
    book.mark(book.provider.now)
    assert book.account().balance == pytest.approx(4999.8)
    assert repo.db.execute("SELECT market FROM paper_marks").fetchone()[0] == "crypto"


def test_paper_configured_capacity(cfg, repo):
    cfg.risk.max_trades = 1
    b = RealisticPaperBroker(repo.db, Feed(cfg), 5000, 0, 0, "UTC", max_trades=cfg.risk.max_trades)
    b.place(plan())
    with pytest.raises(BrokerError, match="Máximo"):
        b.place(plan("BTCUSD", "crypto"))


def test_weekend_fx_misses_retain_risk_and_allow_crypto(book, repo, cfg, candidate):
    pid = book.place(plan())
    f = book.provider
    f.missing.add("EURUSD")
    f.now = stamp(6)
    assert not book.mark(f.now)
    assert book.frozen[pid] == pytest.approx(10)
    assert book.account().margin > 0
    repo.db.execute("INSERT INTO feed_cache VALUES('calendar',?,'test')", (f.now,))
    s = replace(candidate, symbol="BTCUSD", market="crypto", atr=0.2, leader_price=100.0)
    order, *_ = guard(cfg, repo, book, s, f.now, 0)
    book.place(order)
    assert len(book.positions()) == 2
    f.now = stamp(8)
    with pytest.raises(BrokerError):
        book.mark(f.now)
    f.missing.clear()
    book.mark(f.now)
    assert book.frozen == {}


def test_missing_crypto_stays_fail_closed(book):
    book.place(plan("BTCUSD", "crypto"))
    book.provider.missing.add("BTCUSD")
    with pytest.raises(BrokerError):
        book.mark(stamp(6))


@pytest.mark.parametrize(
    "symbol,market,expected",
    [("EURUSD", "forex", 3), ("WTI", "commodities", 3), ("BTCUSD", "crypto", 1)],
)
def test_wednesday_rollover(book, symbol, market, expected):
    book.provider.now = stamp(3)
    book.place(plan(symbol, market))
    book.provider.now = stamp(4)
    book.mark(book.provider.now)
    book.mark(book.provider.now)
    assert book.account().balance == pytest.approx(5000 - 0.2 * expected)


@pytest.mark.parametrize(
    "symbol,market,expected", [("GER40", "indices", 0), ("BTCUSD", "crypto", 2)]
)
def test_no_weekend_swap_except_crypto(book, symbol, market, expected):
    book.provider.now = stamp(6)
    book.place(plan(symbol, market))
    book.provider.now = stamp(8)
    book.mark(book.provider.now)
    assert book.account().balance == pytest.approx(5000 - 0.2 * expected)


def test_legs_and_cross_market(cfg, candidate):
    assert legs("WTI", 1) == {"commodities:WTI": 1, "commodities:USD": -1}
    assert legs("BTCUSD", 1).keys().isdisjoint(legs("XAUUSD", 1))
    assert legs("EURUSD", 1) == {"EUR": 1, "USD": -1}
    held = Position("1", "XAUUSD", -1, 0.1, 100.0, 101.0, 98.0, stamp(1), 0.0)
    g = ComplianceEngine(cfg)
    g.opening(replace(candidate, symbol="BTCUSD", market="crypto"), [held], stamp(2), False)
    with pytest.raises(Blocked, match="Cobertura"):
        g.opening(
            replace(candidate, symbol="XAGUSD", market="commodities"), [held], stamp(2), False
        )


@pytest.mark.parametrize(
    "kind,stage,equity,limit",
    [("TWO_PHASE", "ASSESSMENT", 5179, "50%"), ("ONE_PHASE", "PAYOUT", 5058, "30%")],
)
def test_projected_tp_alert_includes_actual_threshold(cfg, repo, book, kind, stage, equity, limit):
    cfg.account.challenge_type = kind
    cfg.account.stage = stage
    book.place(replace(plan(), tp=106.0))
    bot = Bot(cfg, repo, book, {})
    bot.review_tp(stamp(5), equity, 5000)
    warning = repo.db.execute("SELECT event FROM audit_log").fetchone()[0]
    assert "límite contractual" in warning and limit in warning and "EURUSD" in warning
    assert book.positions()[0].tp == 106.0


@pytest.mark.parametrize("mode", ["LIVE", "DEMO_MT5"])
def test_offline_refuses_transmitting_mode(mode, monkeypatch):
    monkeypatch.setenv("ALLOW_LIVE_TRADING", "I_UNDERSTAND_THE_RISK")
    with pytest.raises(ValueError, match="--offline"):
        config.load(True, {"execution_mode": mode})


def test_connected_stale_calendar_blocks_before_ai(cfg, repo, book, candidate, monkeypatch):
    cfg.offline_dev_mode = False
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    bot = Bot(cfg, repo, book, {})
    bot.healthy = True
    now = stamp(5)
    repo.db.execute("INSERT INTO feed_cache VALUES('calendar',?,'test')", (now - 900,))
    assert bot.locked(now)
    monkeypatch.setattr("src.main.utc", lambda: now)
    asyncio.run(bot.consider(candidate))
    assert repo.db.execute("SELECT count(*) FROM ai_requests").fetchone()[0] == 0
    assert "Calendario" in repo.db.execute("SELECT reason FROM consensus_signals").fetchone()[0]
    assert not book.positions()


def test_settings_and_mt5_wiring():
    c = config.load(True, {"server_timezone": "Asia/Tokyo", "risk": {"max_move_bps": 8.5}})
    assert c.broker.server_timezone == "Asia/Tokyo"
    assert c.broker.max_move_bps == 8.5
    assert c.display_timezone == "America/Tegucigalpa"


def test_storage_default_outside_project(tmp_path, monkeypatch):
    monkeypatch.delenv("BOT_HOME", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    root = config.state_home()
    assert root == tmp_path / "consensus_hybrid_bot"
    monkeypatch.setattr(config, "HOME", root)
    cfg = config.load(True)
    cfg.path.parent.mkdir(parents=True)
    db = connect(cfg.path)
    try:
        assert db.isolation_level is None
        assert db.execute("pragma journal_mode").fetchone()[0] == "wal"
        assert backup(db, cfg.path.parent / "backups", stamp(1)).is_relative_to(root)
        from src.core.logging_setup import setup
        from src import main

        monkeypatch.setattr(main, "HOME", root)
        logger = setup(main.HOME / "logs")
        try:
            logger.info("Prueba de ruta")
            assert "Prueba de ruta" in (root / "logs" / "bot.jsonl").read_text(encoding="utf8")
        finally:
            for handler in logger.handlers[-2:]:
                logger.removeHandler(handler)
                handler.close()
    finally:
        db.close()


@pytest.mark.skipif(os.name != "nt", reason="Extensión nativa Windows")
def test_mt5_native_import():
    import MetaTrader5

    assert Path(MetaTrader5.__file__).is_file()
    assert callable(MetaTrader5.symbol_info_tick)


def attach(cfg, repo, book, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "dummy")
    monkeypatch.setenv("TELEGRAM_ALLOWED_CHAT_IDS", "7")
    bot = Bot(cfg, repo, book, {})
    bot.tg = Telegram(repo, "UTC", bot.command)
    monkeypatch.setattr("src.execution.emergency.utc", lambda: book.provider.now)
    monkeypatch.setattr("src.main.utc", lambda: book.provider.now)
    return bot


@pytest.mark.parametrize("block", ["duration", "news", "stale"])
def test_kill_defers_then_closes_after_restart(cfg, repo, book, monkeypatch, block):
    book.place(plan())
    bot = attach(cfg, repo, book, monkeypatch)
    assert "cola" in bot.tg.handle(7, "/kill")
    if block != "duration":
        book.provider.now += 65
    now = book.provider.now
    if block == "news":
        repo.db.execute("INSERT INTO news_events(ts,title) VALUES(?,?)", (now, "CPI"))
    if block != "stale":
        repo.db.execute("INSERT INTO feed_cache VALUES('calendar',?,'test')", (now,))
    bot.protect()
    assert book.positions() and repo.get(repo.kill_key)
    book.provider.now += 901 if block == "news" else 65
    repo.db.execute(
        "INSERT OR REPLACE INTO feed_cache VALUES('calendar',?,'test')", (book.provider.now,)
    )
    restarted = attach(cfg, repo, book, monkeypatch)
    restarted.protect()
    restarted.protect()
    assert not book.positions() and repo.get(repo.kill_key) is None
    assert repo.get("KILL_SWITCH") and repo.get("PAUSED")


def test_override_requires_exact_identity_and_confirmation(cfg, repo, book, monkeypatch):
    bot = attach(cfg, repo, book, monkeypatch)
    pid = book.place(plan())
    cmd = f"/close {pid} --force-close CONFIRMAR OFFLINE:SIMULATION:{pid}"
    assert "Requiere" in bot.tg.handle(7, cmd)
    bot.tg.handle(7, "/kill")
    assert bot.tg.handle(9, cmd) is None
    assert "Requiere" in bot.tg.handle(7, cmd.replace("SIMULATION", "LIVE"))
    assert "desconocido" in bot.tg.handle(7, cmd.replace("CONFIRMAR", "acepto"))
    assert book.positions()
    assert "forzado enviado" in bot.tg.handle(7, cmd)
    assert not book.positions()


def test_ambiguous_kill_is_not_retried(cfg, repo, book, monkeypatch):
    bot = attach(cfg, repo, book, monkeypatch)
    book.place(plan())
    repo.request_kill()
    calls = []

    def fail(pid):
        calls.append(pid)
        raise TimeoutError()

    monkeypatch.setattr(book, "close", fail)
    book.provider.now += 65
    for _ in range(2):
        bot.emergency.drain(book.provider.now, lambda now, symbol: False)
    assert len(calls) == 1
    assert (
        "URGENTE" in repo.db.execute("SELECT event FROM audit_log ORDER BY id DESC").fetchone()[0]
    )


def test_cli_force_close_only_named_position(tmp_path, monkeypatch):
    """La orden manual no puede iniciar un barrido ni transmitir a otra cuenta."""
    from src import main
    import signal

    monkeypatch.setattr(config, "HOME", tmp_path)
    monkeypatch.setattr(main, "HOME", tmp_path)
    monkeypatch.setattr(main, "setup", lambda directory: None)
    monkeypatch.setattr(signal, "signal", lambda *args: None)
    cfg = config.load(True)
    cfg.path.parent.mkdir()
    db = connect(cfg.path)
    from src.storage.repositories import Repo

    r = Repo(db, "OFFLINE", "SIMULATION")
    r.request_kill()
    b = RealisticPaperBroker(db, OfflineProvider(cfg), 5000, 0.5, 1, cfg.server_timezone)
    pid = b.place(replace(plan(), entry=1.10011, sl=1.09, tp=1.12, qty=0.01))
    db.close()
    with pytest.raises(Blocked):
        asyncio.run(main.start(True, False, pid, None))
    with pytest.raises(Blocked):
        asyncio.run(main.start(True, False, pid, "OTRA:SIMULATION:" + pid))
    asyncio.run(main.start(True, False, pid, "OFFLINE:SIMULATION:" + pid))
    db = connect(cfg.path, readonly=True)
    try:
        assert (
            db.execute(
                "SELECT exit_reason FROM bot_positions WHERE position_id=?", (pid,)
            ).fetchone()[0]
            == "MARKET"
        )
        assert db.execute("SELECT count(*) FROM market_signals").fetchone()[0] == 0
    finally:
        db.close()


def test_kill_refreshes_calendar_without_scanning(cfg, repo, book, monkeypatch):
    bot = attach(cfg, repo, book, monkeypatch)
    book.place(plan())
    repo.request_kill()
    book.provider.now += 90
    asyncio.run(bot.run(asyncio.Event(), True))
    assert not book.positions()
    assert not repo.db.execute("SELECT 1 FROM market_signals").fetchone()
