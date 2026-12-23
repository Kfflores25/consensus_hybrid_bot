"""Verifica el flujo PIN, confirmación, revisión y desbloqueo con SQLite temporal."""

import sys
from contextlib import closing

from streamlit.testing.v1 import AppTest

from src import config
from src.core.clock import utc
from src.storage.db import connect
from src.storage.repositories import Repo


def test_pin_and_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HOME", tmp_path)
    monkeypatch.setenv("DASHBOARD_PIN", "solo-prueba-temporal")
    monkeypatch.setattr(sys, "argv", ["app.py", "--offline"])
    cfg = config.load(True)
    cfg.path.parent.mkdir()
    with closing(connect(cfg.path)) as db:
        repo = Repo(db, "OFFLINE", "SIMULATION")
        repo.configure(cfg, {}, {}, "YAML")
        repo.set("ACTIVE", list(repo.key))
        repo.set("LAST_TICK", utc())
        repo.set("LOADED_REVISION", db.execute("SELECT updated_at FROM accounts").fetchone()[0])
        app = AppTest.from_file(str(config.ROOT / "src/dashboard/app.py"), default_timeout=30)
        app.run()
        assert not app.exception and len(app.tabs) == 8
        app.text_input[0].input("incorrecto").run()
        assert not app.number_input
        app.text_input[0].input("solo-prueba-temporal").run()
        next(n for n in app.number_input if n.label.startswith("Riesgo")).set_value(0.35)
        next(b for b in app.button if b.label.startswith("Guardar")).click().run()
        assert not repo.get("PAUSED")
        app.checkbox[1].check()
        next(b for b in app.button if b.label.startswith("Guardar")).click().run()
        assert not app.exception and repo.get("PAUSED")
        assert repo.overrides()["risk"]["risk_per_trade_pct"] == 0.35
        assert db.execute("SELECT count(*) FROM account_config_history").fetchone()[0] == 2
        app.checkbox[-1].check().run()
        next(b for b in app.button if b.label.startswith("Liberar")).click().run()
        assert repo.get("PAUSED")
        repo.set("LOADED_REVISION", db.execute("SELECT updated_at FROM accounts").fetchone()[0])
        next(b for b in app.button if b.label.startswith("Liberar")).click().run()
        assert not app.exception and not repo.get("PAUSED")
        next(b for b in app.button if "/pause" in b.label).click().run()
        assert not app.exception and repo.get("PAUSED")
        next(b for b in app.button if "/kill" in b.label).click().run()
        assert not app.exception and repo.get("KILL_SWITCH") and repo.get(repo.kill_key)
