from contextlib import closing

import pytest

from src import config
from src.control import control
from src.storage.db import connect
from src.storage.repositories import Repo


def test_local_controls_stay_in_active_simulation(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "HOME", tmp_path)
    path = config.load().path
    path.parent.mkdir()
    with closing(connect(path)) as db:
        repo = Repo(db, "test", "SIMULATION")
        repo.set("ACTIVE", list(repo.key))
        assert "SIMULATION" in control("status")
        control("pause")
        assert repo.get("PAUSED") and not repo.get("KILL_SWITCH")
        with pytest.raises(ValueError):
            control("resume")
        from src.core.clock import utc

        repo.configure(config.load(), {}, {}, "YAML")
        repo.set("LOADED_REVISION", db.execute("SELECT updated_at FROM accounts").fetchone()[0])
        repo.set("LAST_TICK", utc())
        db.execute("INSERT INTO feed_cache VALUES('calendar',?,'test')", (utc(),))
        control("resume")
        assert not repo.get("PAUSED")
        control("kill")
        with pytest.raises(ValueError):
            control("resume")
        assert repo.get("KILL_SWITCH") and repo.get(repo.kill_key) == {"sent": []}
        repo.set("ACTIVE", ["other", "DEMO_MT5"])
        with pytest.raises(ValueError):
            control("pause")
        with pytest.raises(ValueError):
            repo.request_kill("Dashboard")
