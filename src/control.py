"""Controles locales del libro de simulación. No crea proveedores ni llama a MT5."""

import argparse
from contextlib import closing
from src.config import load
from src.core.clock import utc
from src.news_macro.calendar_feed import fresh, energy_block
from src.storage.db import connect
from src.storage.repositories import Repo, transaction


def control(action: str) -> str:
    cfg = load()
    if cfg.execution_mode != "SIMULATION" or cfg.offline_dev_mode or not cfg.path.is_file():
        raise ValueError("No se encuentra una base de simulación conectada")
    with closing(connect(cfg.path, readonly=action == "status")) as db:
        key = Repo(db, "", "").get("ACTIVE")
        if not key or key[1] != "SIMULATION":
            raise ValueError("La cuenta activa no está en simulación")
        repo = Repo(db, *key)
        if action == "pause":
            repo.pause_simulation("CLI")
        elif action == "resume":
            with transaction(db):
                if (
                    repo.get("ACTIVE") != list(repo.key)
                    or repo.get("KILL_SWITCH")
                    or repo.get(repo.kill_key) is not None
                ):
                    raise ValueError("Verifica la emergencia en el panel con PIN")
                revision = db.execute(
                    "SELECT updated_at FROM accounts WHERE login=?", (repo.login,)
                ).fetchone()
                if (
                    not revision
                    or revision[0] != repo.get("LOADED_REVISION")
                    or not 0 <= utc() - repo.get("LAST_TICK", 0) <= 60
                ):
                    raise ValueError("Proceso desactualizado o ajustes pendientes de reinicio")
                if not fresh(db, utc()):
                    raise ValueError("Calendario global caducado")
                repo.set("PAUSED", False)
                repo.log("CLI /resume · pausa ordinaria retirada")
        elif action == "kill":
            repo.request_kill("CLI")
        elif action != "status":
            raise ValueError("Control desconocido")
        positions = db.execute(
            "SELECT count(*) FROM bot_positions WHERE login=? AND mode=? AND closed_at IS NULL",
            repo.key,
        ).fetchone()[0]
        reason = energy_block(db, utc(), "WTI", cfg.markets_config)
        return (
            f"SIMULATION · login {repo.login} · último ciclo UTC {repo.get('LAST_TICK', 0)} "
            f"· calendario {fresh(db, utc())} · pausa {bool(repo.get('PAUSED'))} "
            f"· WTI/OPEP {reason or 'sin bloqueo regional'} "
            f"· emergencia {bool(repo.get('KILL_SWITCH'))} · posiciones {positions} "
            f"· cierres en cola {repo.get(repo.kill_key) is not None}"
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["status", "pause", "resume", "kill"])
    try:
        print(control(parser.parse_args().action))
    except ValueError as exc:
        parser.exit(1, str(exc) + "\n")
