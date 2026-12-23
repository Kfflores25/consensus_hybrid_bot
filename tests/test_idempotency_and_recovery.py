import asyncio
import pytest
from src.config import resolve, Settings
from src.core.models import OrderPlan
from src.main import Bot
from src.storage.db import connect, backup
from src.storage.repositories import Repo
from src.execution.dry_run import RealisticPaperBroker
from src.execution.offline import OfflineProvider
from src.risk.shadow import report, mark
from src.auditor.validator import veto
from src.core.clock import utc


def test_persistence(tmp_path):
    path = tmp_path / "db.sqlite"
    db = connect(path)
    assert db.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert db.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert db.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
    r = Repo(db, "a", "SIMULATION")
    for flag in ("PAUSED", "KILL_SWITCH", "AI_BUDGET_PAUSED"):
        r.set(flag, True)
    db.execute("INSERT INTO traders VALUES('w','t','1',1,1000,1,1000,1)")
    sql = "INSERT OR IGNORE INTO observed_fills VALUES('1','w','BTCUSD',1,1,1,1)"
    db.execute(sql)
    assert r.claim("sig", 1, "BTCUSD", {})
    p = OrderPlan("sig", "BTCUSD", "crypto", 1, 0.1, 1, 0.9, 1.1, 0, 5, 1)
    assert r.reserve(p, 1)
    db.close()
    db = connect(path)
    r = Repo(db, "a", "SIMULATION")
    assert all(r.get(f) for f in ("PAUSED", "KILL_SWITCH", "AI_BUDGET_PAUSED"))
    assert db.execute(sql).rowcount == 0
    assert not r.claim("sig", 2, "BTCUSD", {})
    assert not r.reserve(p, 2)
    assert not r.reconcile()
    copy = backup(db, tmp_path / "backups", utc())
    db.close()
    ro = connect(copy, True)
    assert ro.execute("SELECT count(*) FROM orders").fetchone()[0] == 1
    ro.close()


@pytest.mark.parametrize("denied", [True, False])
def test_pipeline_and_restart(repo, cfg, denied, monkeypatch):
    async def run():
        now = utc()
        provider = OfflineProvider(cfg)
        b = RealisticPaperBroker(repo.db, provider, 5000, 0.5, 1, "UTC")
        repo.configure(cfg, provider.account().details, {}, "YAML")
        repo.set(
            "LOADED_REVISION", repo.db.execute("SELECT updated_at FROM accounts").fetchone()[0]
        )
        bot = Bot(cfg, repo, b, resolve(cfg.aliases, b.symbols()))
        bot.protect()
        await bot.engine.refresh(now)
        s = await bot.engine.evaluate("crypto", "BTCUSD", now)
        assert s and s.clusters >= 3
        if denied:

            async def reject(*args):
                return veto("Prueba")

            monkeypatch.setattr(bot.ai, "audit", reject)
        await bot.consider(s)
        await bot.consider(s)
        mark(repo, b, cfg, utc())
        assert len(b.positions()) == int(not denied)
        assert repo.db.execute("SELECT count(*) FROM ab_shadow_trades").fetchone()[0] == 2
        assert report(repo)["WITH_DEEPSEEK_AI"]["n"] == 0
        repo.db.execute("UPDATE ab_shadow_trades SET closed_at=? WHERE closed_at IS NULL", (utc(),))
        assert report(repo)["WITH_DEEPSEEK_AI"]["n"] == 1
        await bot.engine.shutdown()

    asyncio.run(run())


def test_config_guards_and_aliases(cfg, monkeypatch):
    assert resolve(cfg.aliases, ["US500.a", "XTIUSD"]) == {"SPX500": "US500.a", "WTI": "XTIUSD"}
    monkeypatch.delenv("ALLOW_LIVE_TRADING", raising=False)
    with pytest.raises(RuntimeError):
        Settings.model_validate(
            dict(cfg.model_dump(), execution_mode="LIVE", offline_dev_mode=False)
        )
    with pytest.raises(ValueError):
        Settings.model_validate(dict(cfg.model_dump(), unexpected=True))
