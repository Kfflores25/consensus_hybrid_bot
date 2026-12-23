"""Arranque local. Ejecutar desde la raíz con python -m src.main."""

import argparse
import asyncio
import hashlib
import logging
import os
import signal
import sys
from contextlib import contextmanager
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

if __package__ in ("", None):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.auditor.client import DeepSeekAuditor
from src.auditor.mock_auditor import MockAuditor
from src.compliance.eightcap_guard import Blocked, ComplianceEngine, news_lock
from src.config import HOME, Settings, load, resolve
from src.core.clock import utc
from src.core.logging_setup import setup
from src.execution.emergency import EmergencyExit
from src.execution.base import BrokerError, build_provider, record_real, sync_real, ExecutionAdapter
from src.execution.dry_run import RealisticPaperBroker
from src.execution.offline import OfflineProvider
from src.markets.base import SignalCandidate
from src.markets.engine import Engine
from src.news_macro.calendar_feed import energy_block, fresh
from src.news_macro.headlines_rss import relevant
from src.notifications.telegram_bot import Telegram
from src.risk.guardrails import guard
from src.risk import shadow
from src.storage.db import connect, backup
from src.storage.repositories import Repo, encode, transaction

log = logging.getLogger("bot")


@contextmanager
def singleton(path: Path) -> Iterator[None]:
    with path.with_suffix(".lock").open("a+b") as lock:
        lock.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


class Bot:
    def __init__(self, c: Settings, repo: Repo, broker: ExecutionAdapter, mapping: dict[str, str]):
        self.c, self.r, self.b, self.mapping = c, repo, broker, mapping
        self.db = repo.db
        self.tg = Telegram(repo, c.display_timezone, self.command, c.offline_dev_mode)
        self.ai = (MockAuditor if c.offline_dev_mode else DeepSeekAuditor)(
            self.db, c.ai, self.notify
        )
        self.engine = Engine(
            self.db,
            broker,
            c.markets_config,
            c.markets,
            c.account.profile,
            c.account.alpha,
            c.offline_dev_mode,
        )
        self.healthy = False
        self.alerts: dict[str, int] = {}
        self.emergency = EmergencyExit(repo, broker, ComplianceEngine(c))
        self.next_projection = 0

    def notify(self, msg: str, sid: str | None = None, interval: int = 0) -> None:
        now = utc()
        if interval:
            if now - self.alerts.get(msg, 0) < interval:
                return
            self.alerts[msg] = now
        log.info(msg, extra={"login": self.r.login, "signal_id": sid})
        self.r.log(msg, sid)
        self.tg.notify(msg)

    def budget(self, now: int) -> float:
        spent = self.ai.spent(now)
        self.r.set("AI_BUDGET_PAUSED", self.ai.paused(now))
        self.r.set("AI_SPENT", spent)
        return spent

    def locked(self, now: int, symbol: str = "") -> bool:
        minutes = self.c.risk.news_minutes
        return (
            not fresh(self.db, now)
            or news_lock(self.db, now, minutes)
            or (
                not self.c.offline_dev_mode
                and bool(energy_block(self.db, now, symbol, self.c.markets_config, minutes))
            )
        )

    def command(self, text: str) -> str:
        now = utc()
        r = self.r
        parts = text.split()
        op = parts[0]
        if op == "/close" and len(parts) > 2:
            if len(parts) != 5 or parts[2:4] != ["--force-close", "CONFIRMAR"]:
                return "Confirmación no válida"
            try:
                return self.emergency.force(parts[1], parts[4])
            except Blocked as exc:
                return str(exc)
        if op == "/status":
            return f"{r.mode} · pausa {bool(r.get('PAUSED'))} · emergencia {bool(r.get('KILL_SWITCH'))} · conexión {self.healthy}"
        if op == "/news_lock":
            return "Bloqueo activo" if self.locked(now) else "Sin bloqueo"
        if op == "/reset_ai_budget":
            self.ai.reset(now)
            self.budget(now)
            return "Contador reiniciado. Se conserva el historial."
        if op == "/ai_cost":
            return f"Consumo UTC {self.ai.spent(now):.5f} USD"
        if op == "/ab_report":
            return encode(shadow.report(r))
        if op == "/signals":
            return encode(
                [
                    dict(row)
                    for row in self.db.execute(
                        "SELECT symbol,reason FROM consensus_signals WHERE login=? AND mode=? ORDER BY ts DESC LIMIT 8",
                        r.key,
                    )
                ]
            )
        if op == "/account":
            a = self.b.account()
            return f"{r.login} · {self.c.account.stage} · balance {a.balance:.2f} · equidad {a.equity:.2f} USD"
        if op == "/positions":
            return encode(
                [
                    dict(id=p.position_id, symbol=p.symbol, pnl=p.pnl, qty=p.qty)
                    for p in self.b.positions()
                    if p.owned
                ]
            )
        if op == "/close":
            p = next((p for p in self.b.positions() if p.position_id == text.split()[1]), None)
            if p and self.healthy and not r.get("KILL_SWITCH"):
                try:
                    ComplianceEngine(self.c).close(p, now, self.locked(now, p.symbol))
                    self.b.close(p.position_id)
                    return "Cierre enviado " + p.position_id
                except Blocked as exc:
                    return str(exc)
            return "Posición desconocida o cierre bloqueado"
        return "Comando desconocido"

    def review_tp(self, now: int, equity: float, ref: float) -> None:
        if now < self.next_projection:
            return
        self.next_projection = now + 60
        gains = {}
        for position in self.b.positions():
            if not position.tp:
                continue
            if isinstance(self.b, RealisticPaperBroker) and position.position_id in self.b.frozen:
                continue
            try:
                spec = self.b.spec(position.symbol, position.direction)
                mark = self.b.quote(position.symbol).price(-position.direction)
                gains[position.symbol + " " + position.position_id] = (
                    (position.tp - mark)
                    * position.direction
                    * position.qty
                    * spec.tick_value
                    / spec.tick_size
                )
            except Exception:
                self.notify(
                    "Revisar manualmente TP de " + position.symbol + " · sin proyección",
                    interval=1800,
                )
        warning = ComplianceEngine(self.c).tp_warning(equity, ref, gains)
        if warning:
            self.notify(warning, interval=900)

    def drain_closes(self, now: int) -> None:
        for message in self.emergency.drain(now, self.locked):
            self.notify(message, interval=600)

    def protect(self) -> None:
        now = utc()
        self.healthy = False
        # La emergencia no depende del snapshot diario ni de reservas pendientes.
        if not isinstance(self.b, RealisticPaperBroker):
            self.drain_closes(now)
            closed = sync_real(self.db, self.b, now)
        else:
            closed = self.b.mark(now)
            self.drain_closes(now)
        for pid in closed:
            row = self.db.execute(
                "SELECT closed_at,exit_reason,pnl FROM bot_positions WHERE login=? AND mode=? AND position_id=?",
                (*self.r.key, pid),
            ).fetchone()
            warning = (
                " · Atención, ventana de noticias"
                if news_lock(self.db, row[0], self.c.risk.news_minutes)
                else ""
            )
            self.notify(f"Cierre {pid} · {row[1]} · {row[2]:.2f} USD" + warning)
        if isinstance(self.b, RealisticPaperBroker) and self.b.frozen:
            self.notify(
                "Descanso semanal · último precio y riesgo reservado para "
                + ", ".join(self.b.frozen),
                interval=3600,
            )
        state = self.b.account()
        if state.login != self.r.login:
            raise Blocked("Cambio de login")
        try:
            ref = self.r.snapshot(self.c, state, now, self.budget(now))
        except Blocked:
            self.db.execute(
                "INSERT OR REPLACE INTO equity_curve VALUES(?,?,?,?,?,?)",
                (*self.r.key, now, state.balance, state.equity, state.margin),
            )
            raise
        self.r.set("LAST_TICK", now)
        if not isinstance(self.b, RealisticPaperBroker):
            if any(p.owned and (p.sl <= 0 or p.tp <= 0) for p in self.b.positions()):
                raise Blocked("URGENTE · Verifica SL y TP en el servidor")
        if not self.r.reconcile():
            raise Blocked("Orden sin conciliar, verificar en broker")
        try:
            ComplianceEngine(self.c).budget(state, ref)
        except Blocked as exc:
            self.notify(str(exc), interval=1800)
        p = self.c.preset
        if p:
            init = self.c.account.initial_balance
            stage = self.c.account.stage
            if stage in p.consistency:
                self.review_tp(now, state.equity, ref)
            if state.equity <= max(
                ref * (1 - 0.85 * p.daily_buffer), init * (1 - 0.85 * p.total_buffer)
            ):
                self.notify("Pérdida cerca del límite interno", interval=3600)
            if (
                stage in p.consistency
                and state.equity - ref >= init * p.targets[stage] * p.soft * 0.85
            ):
                self.notify("Cerca del límite de consistencia", interval=3600)
            last = self.db.execute(
                "SELECT max(opened_at) FROM bot_positions WHERE login=? AND mode=?", self.r.key
            ).fetchone()[0]
            start = self.db.execute(
                "SELECT min(ts) FROM account_config_history WHERE login=?", (self.r.login,)
            ).fetchone()[0]
            if now - (last or start) >= 20 * 86400:
                self.notify(
                    "Inactividad de 20 días o más. Revisar plazo de 30 días.", interval=86400
                )
        self.db.execute(
            "UPDATE accounts SET autodetected_json=? WHERE login=?",
            (encode(state.details), self.r.login),
        )
        self.healthy = True

    async def consider(self, s: SignalCandidate) -> None:
        now = utc()
        r = self.r
        if not self.tg.available():
            self.notify("Telegram sin conexión. Entradas bloqueadas", interval=300)
            return
        sid = hashlib.sha256(encode([*r.key, s.signal_id]).encode()).hexdigest()
        s = replace(s, signal_id=sid)
        payload = asdict(s)
        payload.pop("signal_id")
        with transaction(self.db):
            if not r.claim(sid, now, s.symbol, payload):
                return
            self.db.executemany(
                """INSERT INTO ab_shadow_trades(signal_id,track,login,mode,symbol,opened_at,closed_at,pnl,reason)
                VALUES(?,?,?,?,?,?,?,0,'Interrumpida')""",
                [(sid, t, *r.key, s.symbol, now, now) for t in (shadow.BASE, shadow.AI)],
            )
        scores = f"{s.symbol} {'COMPRA' if s.direction == 1 else 'VENTA'} · C {s.consensus_score:.0f} E {s.specialist_score:.0f} F {s.score_final:.0f}"
        self.notify("Candidata " + scores, sid)
        base = final = spec = None
        reason = "Interrumpida"
        try:
            if not self.healthy:
                raise Blocked("Estado sin actualizar")
            base, spec, info = guard(self.c, r, self.b, s, now, self.budget(now))
            payload.update(info)
            v = await self.ai.audit(sid, payload, relevant(self.db, s.symbol, now), now)
            label = {"APPROVE": "Aprobada", "REDUCE": "Reducida", "VETO": "Vetada"}[v.decision]
            self.notify(f"{label} {scores} ×{v.size_multiplier:.2f} · {v.reason}", sid)
            self.protect()
            now = utc()
            if v.decision == "VETO" or v.size_multiplier <= 0 or v.needs_web_check:
                raise Blocked("Veto de auditoría")
            final, _, _ = guard(
                self.c, r, self.b, s, now, self.budget(now), v.size_multiplier, base
            )
            end = utc()
            if (
                not self.tg.available()
                or end - now > 30
                or self.locked(end, s.symbol)
                or r.get("PAUSED")
                or r.get("KILL_SWITCH")
            ):
                final = None
                raise Blocked("Control de última hora")
            if not r.reserve(final, utc()):
                raise Blocked("Orden duplicada")
            pid = self.b.place(final)
            if not isinstance(self.b, RealisticPaperBroker):
                record_real(self.db, self.b, final, pid, utc())
            self.db.execute(
                "UPDATE orders SET status=?,position_id=? WHERE signal_id=?",
                ("CONFIRMED" if isinstance(self.b, RealisticPaperBroker) else "FILLED", pid, sid),
            )
            reason = (
                f"Apertura {s.symbol} {pid} · {final.qty:g} lotes · SL {final.sl:g} TP {final.tp:g}"
            )
            self.notify(reason, sid)
        except Blocked as exc:
            reason = str(exc)
            self.notify(s.symbol + " · " + reason, sid, 900)
        except Exception as exc:
            self.healthy = False
            reason = "Fallo de ejecución o datos " + type(exc).__name__
            if isinstance(exc, BrokerError) and str(exc).startswith("URGENTE"):
                reason = (
                    "URGENTE · ejecución sin confirmar. Verifica posición, SL y TP en el broker."
                )
            self.notify(reason, sid, 60)
            raise
        finally:
            self.db.execute(
                "UPDATE consensus_signals SET reason=? WHERE signal_id=?", (reason, sid)
            )
            shadow.pair(r, s, now, base, final, spec, reason, self.c)

    def manage(self) -> None:
        now = utc()
        for p in self.b.positions():
            if not p.owned or not self.engine.decay(p.symbol, p.direction):
                continue
            self.notify("Decae consenso " + p.symbol, interval=3600)
            if now - p.opened_at < self.c.risk.min_hold_seconds:
                continue
            if (
                self.c.account.gradual_exit
                and self.healthy
                and not self.r.get("PAUSED")
                and not self.r.get("KILL_SWITCH")
                and not self.locked(now, p.symbol)
            ):
                key = "DECAY:" + p.position_id
                if now - self.r.get(key, 0) >= 3600:
                    ComplianceEngine(self.c).close(p, now, False)
                    self.r.set(key, now)
                    self.b.close(p.position_id, 0.5)

    async def scan(self) -> None:
        now = utc()
        backup(self.db, self.c.path.parent / "backups" / self.c.path.stem, now)
        if self.r.get("KILL_SWITCH"):
            await self.engine.refresh_calendar(now)
            return
        await self.engine.refresh(now)
        if not fresh(self.db, utc()):
            raise Blocked("Calendario caducado")
        if self.locked(utc()):
            self.notify("Bloqueo de calendario o noticia", interval=900)
        if not self.c.offline_dev_mode:
            reason = energy_block(self.db, utc(), "WTI", self.c.markets_config)
            if reason:
                self.notify(f"Energía bloqueada · {reason}", interval=3600)
        for market, m in self.c.markets.items():
            for symbol in m.symbols:
                if self.r.get("KILL_SWITCH"):
                    return
                if symbol not in self.mapping:
                    continue
                try:
                    s = await self.engine.evaluate(market, symbol, utc())
                except Exception as exc:
                    self.notify(
                        symbol + " sin datos válidos · " + type(exc).__name__, interval=1800
                    )
                    continue
                if s:
                    await self.consider(s)
                await asyncio.sleep(0)
        self.manage()
        if self.c.weekly_enabled and datetime.fromtimestamp(now, timezone.utc).weekday() == 6:
            stats = dict(
                self.db.execute(
                    """SELECT count(*) operaciones,coalesce(sum(pnl),0) neto,
                avg(pnl>0) acierto FROM bot_positions WHERE login=? AND mode=? AND closed_at>?""",
                    (*self.r.key, now - 604800),
                ).fetchone()
            )
            stats["traders"] = dict(
                self.db.execute(
                    "SELECT count(*) activos,avg(quality) calidad FROM traders WHERE active=1"
                ).fetchone()
            )
            stats["ab"] = shadow.report(self.r)
            report = await self.ai.weekly(now, stats)
            if report:
                (HOME / "logs" / f"revision-{now}.md").write_text(report, encoding="utf8")
                self.tg.notify(report)

    async def run(self, stop: asyncio.Event, once: bool) -> None:
        if once and not self.c.offline_dev_mode and not self.r.get("KILL_SWITCH"):
            self.engine.one_shot = True
        tg = asyncio.create_task(self.tg.run())
        scan = None
        next_scan = next_recheck = 0
        try:
            while not stop.is_set():
                try:
                    if scan and scan.done():
                        finished, scan = scan, None
                        finished.result()
                    if (
                        scan is None
                        and self.r.get(self.r.kill_key)
                        and not fresh(self.db, utc())
                        and utc() >= next_recheck
                    ):
                        next_recheck = utc() + 30
                        scan = asyncio.create_task(self.engine.refresh_calendar(utc()))
                    self.protect()
                    if scan is None and utc() >= next_scan:
                        next_scan = utc() + self.c.scan_seconds
                        scan = asyncio.create_task(self.scan())
                    if once:
                        await scan
                        self.protect()
                    shadow.mark(self.r, self.b, self.c, utc())
                except Exception as exc:
                    self.notify(
                        str(exc)
                        if isinstance(exc, Blocked)
                        or (isinstance(exc, BrokerError) and str(exc).startswith("URGENTE"))
                        else "Fallo de ciclo · " + type(exc).__name__,
                        interval=120,
                    )
                    if once:
                        raise
                if once:
                    return
                try:
                    await asyncio.wait_for(stop.wait(), self.c.poll_seconds)
                except asyncio.TimeoutError:
                    continue
        finally:
            tasks = [t for t in (tg, scan) if t]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await self.engine.shutdown()


async def start(
    offline: bool, once: bool, force_close: str | None = None, confirm_close: str | None = None
) -> None:
    if bool(force_close) != bool(confirm_close):
        raise Blocked("Se requieren ID y confirmación de cierre")
    c = load(offline)
    c.path.parent.mkdir(parents=True, exist_ok=True)
    setup(HOME / "logs")
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    with singleton(c.path):
        db = connect(c.path)
        provider = None
        try:
            while not stop.is_set():
                try:
                    provider = (
                        OfflineProvider(c)
                        if c.offline_dev_mode
                        else build_provider(c.broker, "SIMULATION")
                    )
                    state = provider.account()
                    r = Repo(db, state.login, c.execution_mode)
                    patch = r.overrides()
                    c = load(offline, patch)
                    if c.execution_mode != "SIMULATION":
                        provider.shutdown()
                        provider = build_provider(c.broker, c.execution_mode)
                        if provider.account().login != state.login:
                            raise Blocked("Login cambió al conectar")
                    mapping = resolve(c.aliases, provider.symbols())
                    provider.bind(mapping)
                    if not mapping:
                        raise Blocked("Sin símbolos disponibles")
                    break
                except Exception as exc:
                    if provider:
                        provider.shutdown()
                        provider = None
                    log.error("Inicio bloqueado · %s", type(exc).__name__)
                    if once or force_close or isinstance(exc, ValueError):
                        raise
                    try:
                        await asyncio.wait_for(stop.wait(), 30)
                    except asyncio.TimeoutError:
                        continue
            if stop.is_set():
                return
            r = Repo(db, state.login, c.execution_mode)
            r.configure(c, state.details, patch, "YAML")
            r.set("ACTIVE", list(r.key))
            r.set(
                "LOADED_REVISION",
                db.execute("SELECT updated_at FROM accounts WHERE login=?", (r.login,)).fetchone()[
                    0
                ],
            )
            for flag in ("KILL_SWITCH", "PAUSED", "AI_BUDGET_PAUSED"):
                if r.get(flag) is None:
                    r.set(flag, False)
            broker = (
                RealisticPaperBroker(
                    db,
                    provider,
                    c.account.initial_balance,
                    c.risk.slippage_bps,
                    c.account.reset_hour_server,
                    c.server_timezone,
                    max_trades=c.risk.max_trades,
                    triple_swap=c.risk.paper_triple_swap,
                )
                if r.mode == "SIMULATION"
                else provider
            )
            bot = Bot(c, r, broker, mapping)
            if force_close and confirm_close:
                message = bot.emergency.force(force_close, confirm_close)
                log.warning(message, extra={"login": r.login})
                if not message.startswith("Cierre forzado enviado"):
                    raise Blocked("Cierre no confirmado")
                return
            log.info("Inicio %s · %s símbolos", r.mode, len(mapping), extra={"login": r.login})
            await bot.run(stop, once)
        finally:
            if provider:
                provider.shutdown()
            db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--offline", action="store_true", help="Datos sintéticos solo en SIMULATION"
    )
    parser.add_argument("--once", action="store_true", help="Un ciclo y salir")
    parser.add_argument(
        "--force-close",
        metavar="ID",
        help="Solo cierre manual extraordinario tras /kill. Puede incumplir reglas.",
    )
    parser.add_argument(
        "--confirm-close",
        metavar="LOGIN:MODO:ID",
        help="Confirma el riesgo de omitir noticias y duración",
    )
    args = parser.parse_args()
    try:
        asyncio.run(start(args.offline, args.once, args.force_close, args.confirm_close))
    except Exception as exc:
        print(
            "Arranque o ciclo bloqueado · "
            + (
                str(exc)
                if isinstance(exc, Blocked) or str(exc).startswith("--offline")
                else type(exc).__name__
            ),
            file=sys.stderr,
        )
        sys.exit(1)
