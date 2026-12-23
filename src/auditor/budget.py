"""Libro persistente de intentos, incluido cada reintento y cada consulta web."""

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Callable, Literal

from pydantic import BaseModel, ConfigDict, Field, PositiveFloat, model_validator


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False, frozen=True)


class Price(Strict):
    miss: PositiveFloat
    hit: PositiveFloat
    output: PositiveFloat

    def nano(self, inputs: int, outputs: int, hits: int = 0) -> int:
        return round(1000 * ((inputs - hits) * self.miss + hits * self.hit + outputs * self.output))


class Tariff(Strict):
    peak: Price
    off_peak: Price


class AIConfig(Strict):
    base_url: Literal["https://api.deepseek.com", "https://api.deepseek.com/v1"] = (
        "https://api.deepseek.com"
    )
    model: str = Field(default="deepseek-flash", pattern=r"^deepseek-[a-z0-9.-]+$")
    weekly_model: str = Field(default="deepseek-v4-pro", pattern=r"^deepseek-[a-z0-9.-]+$")
    thinking: Literal["disabled", "enabled"] = "disabled"
    timeout_seconds: float = Field(default=12.0, gt=0, le=60)
    alert_usd: PositiveFloat = 0.50
    ceiling_usd: PositiveFloat = 1.00
    ttl_hours: int = Field(default=2, ge=1, le=4)
    per_minute: int = Field(default=3, ge=1)
    per_hour: int = Field(default=20, ge=1)
    http_per_minute: int = Field(default=12, ge=1)
    http_per_hour: int = Field(default=80, ge=1)
    cooldown_minutes: int = Field(default=45, ge=1)
    prompt_tokens: int = Field(default=5000, ge=1, le=5000)
    weekly_max_tokens: int = Field(default=3000, ge=1, le=384000)
    retries: int = Field(default=2, ge=0, le=2)
    web_per_day: int = Field(default=8, ge=0)
    search_usd: PositiveFloat = 0.00075
    peak_utc: list[list[int]] = [[1, 4], [6, 10]]
    peak_weekdays: list[int] = [0, 1, 2, 3, 4]
    holidays_utc: list[str] = []
    flash: Tariff = Tariff(
        peak=Price(miss=0.3, hit=0.006, output=1.2),
        off_peak=Price(miss=0.15, hit=0.003, output=0.6),
    )
    pro: Tariff = Tariff(
        peak=Price(miss=1.32, hit=0.044, output=3.96),
        off_peak=Price(miss=0.66, hit=0.022, output=1.98),
    )

    @model_validator(mode="after")
    def valid(self) -> "AIConfig":
        if self.alert_usd > self.ceiling_usd:
            raise ValueError("El aviso supera el límite")
        if any(
            m in ("deepseek-chat", "deepseek-reasoner") for m in (self.model, self.weekly_model)
        ):
            raise ValueError("Modelo retirado")
        if any(not 0 <= x < 7 for x in self.peak_weekdays):
            raise ValueError("Día de semana inválido")
        if any(len(p) != 2 or not 0 <= p[0] < p[1] <= 24 for p in self.peak_utc):
            raise ValueError("Horario pico inválido")
        for day in self.holidays_utc:
            datetime.strptime(day, "%Y-%m-%d")
        return self

    def peak(self, ts: int) -> bool:
        dt = datetime.fromtimestamp(ts, timezone.utc)
        return (
            dt.weekday() in self.peak_weekdays
            and dt.date().isoformat() not in self.holidays_utc
            and any(start <= dt.hour < end for start, end in self.peak_utc)
        )


class Blocked(Exception):
    """Motivo de rechazo local apto para usuario."""


class Budget:
    def __init__(self, db: sqlite3.Connection, config: AIConfig, notify: Callable[[str], None]):
        self.db, self.config, self.notify = db, config, notify

    def spent(self, now: int) -> float:
        day = now // 86400
        row = self.db.execute(
            """SELECT COALESCE(SUM(cost_nano),0) FROM ai_requests WHERE ts>=? AND ts<?
               AND id>COALESCE((SELECT reset_id FROM ai_budget WHERE day=?),0)""",
            (day * 86400, (day + 1) * 86400, day),
        ).fetchone()
        return row[0] / 1e9

    def reset(self, now: int) -> None:
        self.db.execute(
            """INSERT OR REPLACE INTO ai_budget(day,reset_id)
                           VALUES(?,(SELECT COALESCE(MAX(id),0) FROM ai_requests))""",
            (now // 86400,),
        )

    def _enqueue(self, message: str) -> None:
        self.db.execute("INSERT INTO ai_notices(message) VALUES(?)", (message,))

    @contextmanager
    def _transaction(self) -> Iterator[None]:
        # Una transacción ajena conserva el control de su commit y de sus avisos.
        nested = self.db.in_transaction
        self.db.execute("SAVEPOINT ai_operation" if nested else "BEGIN IMMEDIATE")
        denied = None
        try:
            try:
                yield
            except Blocked as exc:
                denied = exc  # conservar las pausas incluso si se deniega la reserva
            notices = []
            if not nested:
                notices = self.db.execute(
                    "SELECT message FROM ai_notices ORDER BY rowid"
                ).fetchall()
                if notices:
                    self.db.execute("DELETE FROM ai_notices")
            self.db.execute("RELEASE ai_operation" if nested else "COMMIT")
        except BaseException:
            if nested:
                self.db.execute("ROLLBACK TO ai_operation")
                self.db.execute("RELEASE ai_operation")
            else:
                self.db.rollback()
            raise
        for (message,) in notices:
            self.notify(message)
        if denied is not None:
            raise denied

    def _alarm(self, now: int, *, stop: bool = False) -> bool:
        day, usd = now // 86400, self.spent(now)
        self.db.execute("INSERT OR IGNORE INTO ai_budget(day) VALUES(?)", (day,))
        if usd >= self.config.alert_usd:
            if self.db.execute(
                "UPDATE ai_budget SET alerted=1 WHERE day=? AND alerted=0", (day,)
            ).rowcount:
                self._enqueue(f"Aviso de gasto IA UTC, USD {usd:.6f}")
        if stop or usd >= self.config.ceiling_usd:
            if self.db.execute(
                "UPDATE ai_budget SET paused=1 WHERE day=? AND paused=0", (day,)
            ).rowcount:
                self._enqueue(
                    f"URGENTE. Techo IA UTC alcanzado o saldo insuficiente. Pausa. USD {usd:.6f}"
                )
        return bool(
            self.db.execute("SELECT paused FROM ai_budget WHERE day=?", (day,)).fetchone()[0]
        )

    def paused(self, now: int) -> bool:
        with self._transaction():
            return self._paused(now)

    def _paused(self, now: int) -> bool:
        return (
            self._alarm(now)
            or self.db.execute("SELECT until_ts FROM ai_circuit").fetchone()[0] > now
        )

    def _trip(self, now: int) -> None:
        self.db.execute("UPDATE ai_circuit SET until_ts=?,errors=0", (now + 300,))
        self._enqueue("Auditor IA suspendido cinco minutos por ráfaga o errores seguidos")

    def reserve(
        self, now: int, signal: str, symbol: str, service: str, nano: int, first: bool
    ) -> int:
        # La reserva sobrevive incluso a una caída entre POST y lectura de usage.
        with self._transaction():
            self._check(now, signal, symbol, service, nano, first)
            if service == "weekly" and first:
                if not self.db.execute(
                    "INSERT OR IGNORE INTO ai_weekly(week,ts) VALUES(?,?)", (signal, now)
                ).rowcount:
                    raise Blocked("Revisión semanal ya reservada")
            cursor = self.db.execute(
                "INSERT INTO ai_requests(ts,signal_id,symbol,service,cost_nano) VALUES(?,?,?,?,?)",
                (now, signal, symbol, service, nano),
            )
            return int(cursor.lastrowid)

    def _check(
        self, now: int, signal: str, symbol: str, service: str, nano: int, first: bool
    ) -> None:
        if self._paused(now):
            raise Blocked("Auditor en pausa")
        if first and service == "audit":
            last = self.db.execute(
                """SELECT status FROM ai_requests WHERE symbol=? AND ts>?
                   ORDER BY ts DESC,id DESC LIMIT 1""",
                (symbol, now - self.config.cooldown_minutes * 60),
            ).fetchone()
            if last and last[0] != "transient":
                raise Blocked("Espera por activo")
            # Anclar las ventanas al primer envío evita que una segunda lectura
            # prolongue la ventana, incluso con filas de versiones anteriores.
            minute, burst, hour = self.db.execute(
                """SELECT COUNT(DISTINCT signal_id) FILTER(WHERE ts>?),
                          COUNT(DISTINCT signal_id) FILTER(WHERE ts>?),
                          COUNT(DISTINCT signal_id)
                   FROM ai_requests AS r
                   WHERE ts>? AND service='audit' AND signal_id<>?
                     AND id=(SELECT MIN(id) FROM ai_requests
                             WHERE service='audit' AND signal_id=r.signal_id)""",
                (now - 60, now - 300, now - 3600, signal),
            ).fetchone()
            if burst >= 8:
                self._trip(now)
                raise Blocked("Circuito por ráfaga")
            if minute >= self.config.per_minute or hour >= self.config.per_hour:
                raise Blocked("Límite de frecuencia")
        http_minute, http_hour = self.db.execute(
            "SELECT COUNT(*) FILTER(WHERE ts>?), COUNT(*) FROM ai_requests WHERE ts>?",
            (now - 60, now - 3600),
        ).fetchone()
        if http_minute >= self.config.http_per_minute or http_hour >= self.config.http_per_hour:
            raise Blocked("Límite de solicitudes HTTP")
        if service == "search":
            total = self.db.execute(
                "SELECT COUNT(*) FROM ai_requests WHERE service='search' AND ts>=?",
                (now // 86400 * 86400,),
            ).fetchone()[0]
            if (
                total >= self.config.web_per_day
                or self.db.execute(
                    "SELECT 1 FROM ai_requests WHERE service='search' AND signal_id=?", (signal,)
                ).fetchone()
            ):
                raise Blocked("Límite de búsqueda web")
        if round(self.spent(now) * 1e9) + nano > round(self.config.ceiling_usd * 1e9):
            self._alarm(now, stop=True)
            raise Blocked("Presupuesto insuficiente para reservar el coste")

    def settle(
        self, now: int, attempt: int, nano: int, ok: bool, *, transient: bool = False
    ) -> None:
        status = "ok" if ok else "transient" if transient else "error"
        with self._transaction():
            self.db.execute(
                "UPDATE ai_requests SET cost_nano=?,status=? WHERE id=?",
                (nano, status, attempt),
            )
            self.db.execute(
                "UPDATE ai_circuit SET errors=CASE WHEN ? THEN 0 ELSE errors+1 END", (ok,)
            )
            if self.db.execute("SELECT errors FROM ai_circuit").fetchone()[0] >= 4:
                self._trip(now)
            self._alarm(now)
