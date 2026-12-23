import json
import sqlite3
from contextlib import contextmanager
from typing import Iterator
from dataclasses import asdict
from src.core.models import AccountState, OrderPlan
from src.core.clock import utc, cutoff, display
from src.config import Settings


@contextmanager
def transaction(db: sqlite3.Connection) -> Iterator[None]:
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        db.commit()
    except BaseException:
        db.rollback()
        raise


def encode(data: object) -> str:
    return json.dumps(data, ensure_ascii=False, allow_nan=False, sort_keys=True)


class Repo:
    def __init__(self, db: sqlite3.Connection, login: str, mode: str):
        self.db, self.login, self.mode = db, login, mode
        self.key = (login, mode)

    def get(self, key: str, default=None):
        row = self.db.execute("SELECT value FROM system_state WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set(self, key: str, value: object) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO system_state VALUES(?,?,?)", (key, encode(value), utc())
        )

    def log(self, event: str, sid: str | None = None) -> None:
        self.db.execute(
            "INSERT INTO audit_log(ts,login,signal_id,event) VALUES(?,?,?,?)",
            (utc(), self.login, sid, event),
        )

    @property
    def kill_key(self) -> str:
        return f"KILL_QUEUE:{self.login}:{self.mode}"

    def request_kill(self, source: str = "Telegram") -> None:
        with transaction(self.db):
            if source != "Telegram" and (
                self.mode != "SIMULATION" or self.get("ACTIVE") != list(self.key)
            ):
                raise ValueError("La simulación activa ha cambiado")
            self.set("KILL_SWITCH", True)
            self.set("PAUSED", True)
            if self.get(self.kill_key) is None:
                self.set(self.kill_key, {"sent": []})
            self.log(f"{source} /kill · cierre de posiciones propias en cola")

    def pause_simulation(self, source: str) -> None:
        with transaction(self.db):
            if self.mode != "SIMULATION" or self.get("ACTIVE") != list(self.key):
                raise ValueError("La simulación activa ha cambiado")
            self.set("PAUSED", True)
            self.log(f"{source} /pause · entradas pausadas")

    def overrides(self) -> dict:
        row = self.db.execute(
            "SELECT overrides FROM accounts WHERE login=?", (self.login,)
        ).fetchone()
        return json.loads(row[0]) if row else {}

    def configure(
        self, c: Settings, details: dict, patch: dict, source: str, expected: int | None = None
    ) -> None:
        now = utc()
        a = c.account
        effective = encode(c.model_dump(mode="json"))
        with transaction(self.db):
            prior = self.db.execute(
                "SELECT effective,updated_at FROM accounts WHERE login=?", (self.login,)
            ).fetchone()
            if expected is not None and (not prior or prior[1] != expected):
                raise ValueError("Versión desactualizada")
            if prior and prior[0] == effective and source == "YAML":
                self.db.execute(
                    "UPDATE accounts SET autodetected_json=? WHERE login=?",
                    (encode(details), self.login),
                )
                return
            self.db.execute(
                """INSERT INTO accounts VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(login) DO UPDATE SET
                broker=excluded.broker,autodetected_json=excluded.autodetected_json,challenge_type=excluded.challenge_type,
                stage=excluded.stage,initial_balance=excluded.initial_balance,split_pct=excluded.split_pct,profile=excluded.profile,
                reset_hour_server=excluded.reset_hour_server,updated_at=excluded.updated_at,overrides=excluded.overrides,effective=excluded.effective""",
                (
                    self.login,
                    c.broker.adapter,
                    encode(details),
                    a.challenge_type,
                    a.stage,
                    a.initial_balance,
                    a.split_pct,
                    a.profile,
                    a.reset_hour_server,
                    max(now, prior[1] + 1) if prior else now,
                    encode(patch),
                    effective,
                ),
            )
            self.db.execute(
                "INSERT INTO account_config_history(login,ts,source,settings) VALUES(?,?,?,?)",
                (self.login, now, source, effective),
            )
            if source == "Dashboard":
                self.set("PAUSED", True)

    def snapshot(self, c: Settings, state: AccountState, now: int, spent: float) -> float:
        start = cutoff(now, c.server_timezone, c.account.reset_hour_server)
        with transaction(self.db):
            present = self.db.execute(
                "SELECT 1 FROM daily_snapshots WHERE login=? AND mode=? AND ts=?",
                (*self.key, start),
            ).fetchone()
            if not present:
                date = display(start, c.server_timezone)[:10]
                manual = c.account.verified_snapshots.get(self.login, {}).get(date)
                before = self.db.execute(
                    "SELECT ts,balance FROM equity_curve WHERE login=? AND mode=? AND ts<? ORDER BY ts DESC LIMIT 1",
                    (*self.key, start),
                ).fetchone()
                if self.mode == "SIMULATION":
                    # Durante una caída el libro paper no recibe ejecuciones.
                    opening = (
                        before[1]
                        if before and now - before[0] <= max(20, c.poll_seconds * 3)
                        else state.balance
                    )
                elif manual:
                    opening = manual
                elif (
                    not c.preset
                    or now == start
                    or (
                        before
                        and now - before[0] <= max(20, c.poll_seconds * 3)
                        and before[1] == state.balance
                    )
                ):
                    opening = state.balance
                else:
                    from src.compliance.eightcap_guard import Blocked

                    raise Blocked("Falta saldo verificado del corte " + date)
                self.db.execute(
                    "INSERT INTO daily_snapshots VALUES(?,?,?,?,0,0,0)", (*self.key, start, opening)
                )
            ref = self.db.execute(
                "SELECT balance FROM daily_snapshots WHERE login=? AND mode=? AND ts=?",
                (*self.key, start),
            ).fetchone()[0]
            day = state.equity - ref
            target = (
                c.account.initial_balance * c.preset.targets[c.account.stage] if c.preset else 0
            )
            self.db.execute(
                "UPDATE daily_snapshots SET pnl=?,consistency=?,ai_spend=? WHERE login=? AND mode=? AND ts=?",
                (day, day / target if target else 0, spent, *self.key, start),
            )
            self.db.execute(
                "INSERT OR REPLACE INTO equity_curve VALUES(?,?,?,?,?,?)",
                (*self.key, now, state.balance, state.equity, state.margin),
            )
        return ref

    def claim(self, sid: str, now: int, symbol: str, payload: dict) -> bool:
        return bool(
            self.db.execute(
                "INSERT OR IGNORE INTO consensus_signals VALUES(?,?,?,?,?,?,?)",
                (sid, now, *self.key, symbol, encode(payload), "En evaluación"),
            ).rowcount
        )

    def reserve(self, plan: OrderPlan, now: int) -> bool:
        return bool(
            self.db.execute(
                "INSERT OR IGNORE INTO orders VALUES(?,?,?,?,?,?,?,NULL)",
                (plan.signal_id, *self.key, now, plan.symbol, encode(asdict(plan)), "PENDING"),
            ).rowcount
        )

    def reconcile(self) -> bool:
        self.db.execute(
            """UPDATE orders SET status='CONFIRMED',position_id=b.position_id FROM bot_positions b
            WHERE orders.login=? AND orders.mode=? AND b.login=orders.login AND b.mode=orders.mode
            AND orders.signal_id=b.signal_id AND status='PENDING' AND orders.mode='SIMULATION'""",
            self.key,
        )
        return not self.db.execute(
            "SELECT 1 FROM orders WHERE login=? AND mode=? AND status='PENDING'", self.key
        ).fetchone()

    def recent(self, symbol: str, since: int) -> bool:
        return bool(
            self.db.execute(
                "SELECT 1 FROM orders WHERE login=? AND mode=? AND symbol=? AND ts>?",
                (*self.key, symbol, since),
            ).fetchone()
        )

    def days(self, c: Settings, now: int) -> int:
        rows = self.db.execute(
            "SELECT opened_at FROM bot_positions WHERE login=? AND mode=? AND coalesce(closed_at,?)-opened_at>=60",
            (*self.key, now),
        )
        return len({cutoff(row[0], c.server_timezone, c.account.reset_hour_server) for row in rows})
