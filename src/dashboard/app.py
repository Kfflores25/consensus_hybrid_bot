"""Consola de operador. La conexión habitual nunca abre SQLite en escritura."""

import hmac
import json
import os
import sys
from pathlib import Path
from contextlib import closing
import pandas as pd
import streamlit as st
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from src.config import load
from src.core.clock import display, utc
from src.risk.shadow import report
from src.storage.db import connect
from src.storage.repositories import Repo, transaction
from src.news_macro.calendar_feed import energy_block, fresh

st.set_page_config(page_title="Consenso híbrido", layout="wide")
st.title("Consenso híbrido")
offline = "--offline" in sys.argv
base = load(offline)
if not base.path.exists():
    st.info(
        "Inicia el bot para crear la base de datos. Usa el mismo modo de datos en ambos procesos."
    )
    st.stop()


def select(label: str, options: list, current):
    return st.selectbox(label, options, index=options.index(current))


def panel() -> None:
    with closing(connect(base.path, readonly=True)) as db:
        active = Repo(db, "", "").get("ACTIVE")
        if not active:
            st.warning("Aún no hay una cuenta conectada.")
            return
        login, mode = active
        r = Repo(db, login, mode)
        account = db.execute("SELECT * FROM accounts WHERE login=?", (login,)).fetchone()
        c = load(offline, r.overrides())
        a = c.account
        now = utc()

        def table(sql: str, params: tuple = ()) -> pd.DataFrame:
            frame = pd.read_sql_query(sql, db, params=params)
            for k in ("ts", "opened_at", "closed_at"):
                if k in frame:
                    frame[k] = pd.to_datetime(frame[k], unit="s", utc=True).dt.tz_convert(
                        c.display_timezone
                    )
            return frame

        last = r.get("LAST_TICK", 0)
        st.caption(
            f"{login}  /  {mode}  /  {a.challenge_type}  /  {a.stage}  ·  {display(last, c.display_timezone)}"
        )
        if c.offline_dev_mode:
            st.info("Entorno sintético · sin conexión al mercado ni gasto de API")
        if now - last > max(30, 3 * c.poll_seconds):
            st.warning("Sin actualización reciente del proceso de ejecución")
        if c.execution_mode != mode:
            st.warning("Modo pendiente de reinicio")
        if not fresh(db, now):
            st.warning("Calendario sin vigencia")
        elif not offline and (reason := energy_block(db, now, "WTI", c.markets_config)):
            st.warning("Energía bloqueada · " + reason)
        if os.getenv("TELEGRAM_NOTIFY_ONLY_TOKEN"):
            st.caption("Telegram solo envía avisos. Pausa y emergencia en Configuración o CLI.")
        flags = [name for name in ("KILL_SWITCH", "PAUSED", "AI_BUDGET_PAUSED") if r.get(name)]
        if flags:
            st.error("Entradas detenidas · " + ", ".join(flags))
        if st.button("Actualizar"):
            st.rerun()
        summary, markets, auditor, controls = st.tabs(
            [
                "Resumen global",
                "Especialistas por mercado",
                "Auditor DeepSeek y A/B",
                "Configuración",
            ]
        )
        with summary:
            curve = table(
                "SELECT ts,balance,equity,margin FROM equity_curve WHERE login=? AND mode=? ORDER BY ts DESC LIMIT 10000",
                r.key,
            )
            positions = table(
                "SELECT position_id,symbol,direction,qty,entry,sl,tp,pnl,opened_at FROM bot_positions WHERE login=? AND mode=? AND closed_at IS NULL",
                r.key,
            )
            if not curve.empty:
                state = curve.iloc[0]
                snapshot = db.execute(
                    "SELECT * FROM daily_snapshots WHERE login=? AND mode=? ORDER BY ts DESC LIMIT 1",
                    r.key,
                ).fetchone()
                spend = r.get("AI_SPENT", 0.0)
                for col, (label, value) in zip(
                    st.columns(4),
                    [
                        ("Equidad", f"${state.equity:,.2f}"),
                        ("Balance", f"${state.balance:,.2f}"),
                        ("Posiciones", len(positions)),
                        ("DeepSeek · UTC", f"${spend:.5f}"),
                    ],
                ):
                    col.metric(label, value)
                st.progress(
                    min(1.0, spend / c.ai.ceiling_usd),
                    text=f"IA · aviso ${c.ai.alert_usd:.2f} / corte ${c.ai.ceiling_usd:.2f}",
                )
                p = c.preset
                if p and not snapshot:
                    st.warning(
                        "Falta la referencia del corte de servidor. Verifica el saldo y revisa el registro."
                    )
                if p and snapshot:
                    initial = a.initial_balance
                    for label, start, cap, buffer in [
                        ("Diaria", snapshot["balance"], p.daily, p.daily_buffer),
                        ("Total", initial, p.total, p.total_buffer),
                    ]:
                        loss = max(0.0, 1 - state.equity / start)
                        st.progress(
                            min(1.0, loss / cap),
                            text=f"{label} · pérdida {loss:.2%} · pausa {buffer:.1%} · límite {cap:.1%}",
                        )
                    st.write(
                        f"Objetivo o tope ${initial * p.targets[a.stage]:,.2f} · Días {r.days(c, now)}/{p.minimum_days[a.stage]} · Tarifa de referencia ${p.fees[int(initial)]:g}"
                    )
                    if a.stage in p.consistency:
                        st.write(
                            f"Consistencia {snapshot['consistency']:.1%} · pausa {p.soft:.0%} · referencia {p.consistency[a.stage]:.0%}"
                        )
                st.line_chart(curve.sort_values("ts"), x="ts", y=["balance", "equity"])
            st.subheader("Posiciones abiertas")
            st.dataframe(positions, hide_index=True)
            st.dataframe(
                table(
                    "SELECT ts,event FROM audit_log WHERE login=? ORDER BY id DESC LIMIT 30",
                    (login,),
                ),
                hide_index=True,
            )
        with markets:
            for tab, (name, m) in zip(
                st.tabs(["Crypto", "Forex", "Índices", "Commodities"]), c.markets.items()
            ):
                with tab:
                    st.write(f"Universo {m.universe_mode} · " + ", ".join(m.symbols))
                    st.dataframe(
                        table(
                            "SELECT * FROM market_signals WHERE market=? ORDER BY rowid DESC LIMIT 80",
                            (name,),
                        ),
                        hide_index=True,
                    )
                    st.dataframe(
                        table(
                            "SELECT wallet,cluster_id,quality,capital FROM traders WHERE active=1 AND source LIKE ? ORDER BY quality DESC LIMIT 50",
                            (name + "%",),
                        ),
                        hide_index=True,
                    )
            st.caption("Próximas publicaciones")
            st.dataframe(
                table(
                    "SELECT ts,title,country FROM news_events WHERE ts>=? ORDER BY ts LIMIT 25",
                    (now,),
                ),
                hide_index=True,
            )
        with auditor:
            st.subheader("Resultados por señal en USD")
            st.dataframe(pd.DataFrame(report(r)).T)
            curves = table(
                "SELECT ts,track,pnl FROM shadow_curve WHERE login=? AND mode=? ORDER BY ts DESC LIMIT 10000",
                r.key,
            )
            if not curves.empty:
                st.line_chart(
                    curves.pivot(index="ts", columns="track", values="pnl") + a.initial_balance
                )
            st.caption("Costes y decisiones de esta base de datos")
            st.dataframe(
                table("""SELECT peak pico,sum(tokens_in) entrada,sum(tokens_out) salida,sum(cached_tokens) cache,
                    sum(web_search_used) busquedas,sum(estimated_cost_usd) USD,round(100*avg(decision='VETO'),2) veto_pct,
                    round(100*avg(decision='REDUCE'),2) reduce_pct FROM ai_audits WHERE kind='audit' GROUP BY peak""")
            )
            st.dataframe(
                table(
                    "SELECT ts,model,decision,size_multiplier,risk_score,reason,latency_ms FROM ai_audits ORDER BY id DESC LIMIT 40"
                ),
                hide_index=True,
            )
            for row in db.execute(
                "SELECT * FROM ai_weekly WHERE report IS NOT NULL ORDER BY ts DESC LIMIT 8"
            ):
                with st.expander("Revisión " + row["week"]):
                    st.code(row["report"], language="markdown")
        with controls:
            pin = st.text_input("PIN local", type="password")
            secret = os.getenv("DASHBOARD_PIN", "")
            if not secret or not hmac.compare_digest(secret.encode(), pin.encode()):
                st.info("Se requiere el PIN de configuración.")
                return
            details = json.loads(account["autodetected_json"])
            st.json(details)
            if mode == "SIMULATION":
                st.subheader("Control de la simulación")
                st.caption(
                    "La emergencia pausa y encola cierres propios hasta que sean admisibles."
                )
                pause = st.button("Pausar entradas (/pause)")
                kill = st.button("Emergencia y cierre en cola (/kill)")
                if pause or kill:
                    with closing(connect(base.path)) as writable:
                        rr = Repo(writable, login, mode)
                        if kill:
                            rr.request_kill("Dashboard")
                        else:
                            rr.pause_simulation("Dashboard")
                    st.rerun()
            st.caption("Los ajustes se aplican al reiniciar el bot y dejan las entradas en pausa.")
            profile = select("Perfil", ["EIGHTCAP_HYBRID", "PERSONAL_PURE_CONSENSUS"], a.profile)
            target = select("Ejecución", ["SIMULATION", "DEMO_MT5", "LIVE"], c.execution_mode)
            if target == "LIVE":
                st.error(
                    "LIVE puede enviar órdenes con dinero real. Comprueba login, límites y permisos."
                )
            with st.form("settings"):
                values = dict(
                    challenge_type=select("Tipo de cuenta", list(c.presets), a.challenge_type),
                    stage=select("Etapa", ["ASSESSMENT", "QUALIFICATION", "PAYOUT"], a.stage),
                    initial_balance=st.number_input("Balance inicial USD", value=a.initial_balance),
                    split_pct=select("Split (%)", [80, 90], a.split_pct),
                    profile=profile,
                    reset_hour_server=st.number_input(
                        "Corte del servidor", 0, 23, a.reset_hour_server
                    ),
                    gradual_exit=st.checkbox("Salida gradual personal", value=a.gradual_exit),
                    alpha={},
                )
                patch = dict(account=values, execution_mode=target, markets={})
                for name, m in c.markets.items():
                    left, right = st.columns(2)
                    default = c.markets_config.profiles[profile].alpha
                    weight = a.alpha.get(name, default) if profile == a.profile else default
                    values["alpha"][name] = left.number_input(
                        "α · " + name, value=weight, step=0.01, key=profile + name
                    )
                    patch["markets"][name] = dict(
                        universe_mode=right.selectbox(
                            "Universo · " + name, ["A", "B"], index=int(m.universe_mode == "B")
                        )
                    )
                patch["risk"] = dict(
                    risk_per_trade_pct=st.number_input(
                        "Riesgo por operación (%)", 0.25, 1.0, c.risk.risk_per_trade_pct, step=0.05
                    )
                )
                patch["ai"] = dict(
                    alert_usd=st.number_input("Aviso diario USD", value=c.ai.alert_usd),
                    ceiling_usd=st.number_input("Techo diario USD", value=c.ai.ceiling_usd),
                )
                aliases = st.text_area(
                    "symbols_map.yaml · prioridad local por login",
                    yaml.safe_dump(c.aliases),
                    height=180,
                )
                confirmation = st.text_input("Escribe LIVE si eliges ejecución real")
                confirm = st.checkbox("Confirmo los cambios de esta cuenta")
                save = st.form_submit_button("Guardar y pausar")
            st.download_button("Descargar mapeo YAML", aliases, file_name="symbols_map.yaml")
            if save:
                try:
                    if (
                        not confirm
                        or (target == "LIVE" and confirmation != "LIVE")
                        or (c.offline_dev_mode and target != "SIMULATION")
                    ):
                        raise ValueError("Confirmación inválida")
                    patch["aliases"] = yaml.safe_load(aliases)
                    if set(patch["aliases"]) != set(c.aliases):
                        raise ValueError("Símbolos incompletos")
                    updated = load(offline, patch)
                    with closing(connect(base.path)) as writable:
                        Repo(writable, login, mode).configure(
                            updated, details, patch, "Dashboard", account["updated_at"]
                        )
                    st.success("Guardado. Reinicia el bot antes de reanudar.")
                except Exception:
                    st.error(
                        "No se guardó. Revisa confirmación, límites del perfil, etapa, mapeo y permiso LIVE."
                    )
            if st.checkbox("He verificado las posiciones y el proceso activo") and st.button(
                "Liberar emergencia y reanudar"
            ):
                with closing(connect(base.path)) as writable, transaction(writable):
                    rr = Repo(writable, login, mode)
                    if rr.get(rr.kill_key) is not None:
                        st.error(
                            "Quedan cierres en cola. Revisa posiciones y confirmaciones del broker."
                        )
                    elif rr.get("LOADED_REVISION") != account["updated_at"] or now - last > 60:
                        st.error("Reinicia primero el proceso de ejecución")
                    else:
                        rr.set("KILL_SWITCH", False)
                        rr.set("PAUSED", False)
                        rr.log("Reanudación local con PIN")
                        st.success("Pausa retirada")


panel()
