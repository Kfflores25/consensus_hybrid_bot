"""Adaptador DeepSeek. Ninguna salida de este módulo ejecuta una orden."""

import asyncio
import os
import re
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Protocol

import httpx
import openai

from .budget import AIConfig, Blocked, Budget
from .prompts import VERSION, check_public, digest, encode, estimate, make_prompt, signature
from .validator import AuditVerdict, parse_verdict, veto
from .weekly_review import week_id, weekly_prompt


class AuditorClient(Protocol):
    async def audit(
        self, signal_id: str, payload: dict, headlines: list[str], now: int
    ) -> AuditVerdict: ...
    async def weekly(self, now: int, stats: dict) -> str | None: ...
    def reset(self, now: int) -> None: ...
    def spent(self, now: int) -> float: ...
    def paused(self, now: int) -> bool: ...


@dataclass
class Trace:
    signal: str
    now: int
    model: str
    symbol: str = ""
    kind: str = "audit"
    started: float = field(default_factory=time.monotonic)
    tokens_in: int = 0
    tokens_out: int = 0
    hits: int = 0
    nano: int = 0
    searched: bool = False
    cached: bool = False
    raw: list[str] = field(default_factory=list)

    @property
    def ts(self) -> int:
        return self.now + int(time.monotonic() - self.started)


def transient(exc: Exception) -> bool:
    return (
        isinstance(exc, (openai.APIConnectionError, httpx.TransportError, asyncio.TimeoutError))
        or isinstance(exc, openai.APIStatusError)
        and 500 <= exc.status_code < 600
        or isinstance(exc, httpx.HTTPStatusError)
        and 500 <= exc.response.status_code < 600
    )


def combine(first: AuditVerdict, second: AuditVerdict) -> AuditVerdict:
    if second.needs_web_check:
        return veto("Comprobación web no concluyente")
    decisions = {first.decision, second.decision}
    decision = "VETO" if "VETO" in decisions else "REDUCE" if "REDUCE" in decisions else "APPROVE"
    return AuditVerdict(
        decision=decision,
        size_multiplier=min(first.size_multiplier, second.size_multiplier),
        risk_score=max(first.risk_score, second.risk_score),
        needs_web_check=False,
        reason=second.reason if second.decision == decision else first.reason,
    )


class DeepSeekAuditor(Budget):
    def __init__(
        self,
        db: sqlite3.Connection,
        config: AIConfig,
        notify: Callable[[str], None],
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        super().__init__(db, config, notify)
        self.transport = transport
        self.lock = asyncio.Lock()

    def _http(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=self.transport,
            timeout=self.config.timeout_seconds,
            trust_env=False,
            follow_redirects=False,
        )

    @staticmethod
    def _key() -> str:
        key = os.getenv("DEEPSEEK_API_KEY", "").strip()
        if not key:
            raise Blocked("Falta la clave de DeepSeek")
        return key

    async def _post(
        self, model: str, messages: list[dict], limit: int, weekly: bool
    ) -> openai.types.chat.ChatCompletion:
        options: dict[str, Any] = {}
        if not weekly:
            options["response_format"] = {"type": "json_object"}
        thinking = "disabled" if weekly else self.config.thinking
        if thinking == "enabled":
            options["reasoning_effort"] = "low"
        async with openai.AsyncOpenAI(
            api_key=self._key(),
            base_url=self.config.base_url,
            max_retries=0,
            timeout=self.config.timeout_seconds,
            http_client=self._http(),
        ) as sdk:
            # El constructor hereda OPENAI_ORG_ID y OPENAI_PROJECT_ID incluso con None.
            # En la instancia, None omite ambas cabeceras en el SDK 2.30.
            sdk.organization = sdk.project = None
            return await sdk.chat.completions.create(
                model=model,
                messages=messages,
                max_tokens=limit,
                extra_body={"thinking": {"type": thinking}},
                **options,
            )

    async def _chat(
        self, trace: Trace, messages: list[dict], first: bool = False
    ) -> AuditVerdict | str:
        if estimate(messages) > self.config.prompt_tokens:
            raise Blocked("Prompt demasiado grande")
        self._key()
        weekly = trace.kind == "weekly"
        limit = (
            self.config.weekly_max_tokens
            if weekly
            else (1500 if self.config.thinking == "enabled" else 400)
        )
        tariff = self.config.pro if weekly else self.config.flash
        for retry in range(self.config.retries + 1):
            now = trace.ts
            price = tariff.peak if self.config.peak(now) else tariff.off_peak
            cost = price.nano(estimate(messages), limit)
            request = self.reserve(
                now, trace.signal, trace.symbol, trace.kind, cost, first and retry == 0
            )
            success = network_error = False
            try:
                result = await asyncio.wait_for(
                    self._post(trace.model, messages, limit, weekly), self.config.timeout_seconds
                )
                usage = result.usage
                inputs, outputs = usage.prompt_tokens, usage.completion_tokens
                hits = getattr(usage, "prompt_cache_hit_tokens", None)
                if hits is None:
                    hits = (
                        getattr(getattr(usage, "prompt_tokens_details", None), "cached_tokens", 0)
                        or 0
                    )
                if (
                    any(type(x) is not int or x < 0 for x in (inputs, outputs, hits))
                    or hits > inputs
                ):
                    raise ValueError("Contabilidad de tokens inválida")
                cost = price.nano(inputs, outputs, hits)
                trace.tokens_in += inputs
                trace.tokens_out += outputs
                trace.hits += hits
                (choice,) = result.choices
                raw = choice.message.content
                if not isinstance(raw, str) or not raw.strip() or choice.finish_reason != "stop":
                    raise ValueError("Respuesta incompleta")
                check_public(raw)
                trace.raw.append(raw)
                parsed = raw.strip() if weekly else parse_verdict(raw, choice.finish_reason)
                success = True
                return parsed
            except Exception as exc:
                network_error = transient(exc)
                if retry >= self.config.retries or not network_error:
                    raise Blocked("Error de red, API o respuesta IA inválida") from None
            finally:
                trace.nano += cost
                self.settle(trace.ts, request, cost, success, transient=network_error)
            await asyncio.sleep(0.5 * 2**retry)
        raise Blocked("Reintentos agotados")

    async def _search(self, trace: Trace) -> list[dict]:
        """Un solo POST directo. Solo se liquida un resultado válido y no vacío."""
        key = self._key()
        cost = round(self.config.search_usd * 1e9)
        request = self.reserve(trace.ts, trace.signal, trace.symbol, "search", cost, False)
        trace.searched = True
        success = network_error = False
        charge = 0
        try:
            day = datetime.fromtimestamp(trace.ts, timezone.utc).date()
            query = {
                "query": f"{trace.symbol} breaking market news economic risks {day}",
                "count": 3,
            }
            async with self._http() as client:
                response = await asyncio.wait_for(
                    client.post(
                        "https://api.deepseek.com/v1/tools/search",
                        json=query,
                        headers={"Authorization": f"Bearer {key}"},
                    ),
                    self.config.timeout_seconds,
                )
            response.raise_for_status()
            rows = response.json()["results"]
            if response.status_code != 200 or not isinstance(rows, list) or len(rows) > 3:
                raise ValueError("Resultados incompatibles")
            context = []
            for row in rows:
                title = row["title"]
                summary = row.get("summary") or row.get("snippet")
                date, authority = row.get("date"), row.get("authority")
                if not all(isinstance(x, str) and x.strip() for x in (title, summary)):
                    raise ValueError("Formato web desconocido")
                if date is not None and not isinstance(date, str):
                    raise ValueError("Fecha web inválida")
                if authority is not None and (
                    type(authority) is not int or not -1 <= authority <= 4
                ):
                    raise ValueError("Autoridad web inválida")
                context.append(
                    {
                        "title": title[:160],
                        "summary": summary[:320],
                        "date": date[:40] if date else None,
                        "authority": authority,
                    }
                )
            if context:
                charge = cost
            success = True
            return context
        except Exception as exc:
            network_error = transient(exc)
            raise Blocked("Búsqueda web fallida o incompatible") from None
        finally:
            trace.nano += charge
            self.settle(trace.ts, request, charge, success, transient=network_error)

    def _record(self, t: Trace, v: AuditVerdict) -> None:
        self.db.execute(
            """INSERT INTO ai_audits(ts,signal_id,model,prompt_version,decision,size_multiplier,
               risk_score,needs_web_check,reason,tokens_in,tokens_out,cached_tokens,web_search_used,
               estimated_cost_usd,latency_ms,raw_json,cache_hit,peak,kind)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                t.now,
                t.signal,
                t.model,
                VERSION,
                v.decision if t.kind == "audit" else "REVIEW",
                v.size_multiplier,
                v.risk_score,
                v.needs_web_check,
                v.reason,
                t.tokens_in,
                t.tokens_out,
                t.hits,
                t.searched,
                t.nano / 1e9,
                round(1000 * (time.monotonic() - t.started)),
                encode(t.raw),
                t.cached,
                self.config.peak(t.now),
                t.kind,
            ),
        )

    async def audit(
        self, signal_id: str, payload: dict, headlines: list[str], now: int
    ) -> AuditVerdict:
        trace = Trace(signal_id, now, self.config.model)
        async with self.lock:
            try:
                result = await self._evaluate(trace, payload, headlines)
            except Blocked as error:
                result = veto(str(error))
            except (ValueError, TypeError, KeyError, RecursionError, OverflowError):
                result = veto("Contexto de auditoría inválido")
            self._record(trace, result)
            return result

    async def _evaluate(self, t: Trace, payload: dict, headlines: list[str]) -> AuditVerdict:
        if self.paused(t.ts):
            raise Blocked("Auditor en pausa")
        t.symbol = payload["symbol"]
        if (
            not re.fullmatch(r"[A-Z0-9._-]{2,24}", t.symbol)
            or type(payload["upcoming_event"]) is not bool
            or type(payload["direction"]) is not int
            or payload["direction"] not in (-1, 1)
            or type(payload["volatility_ratio"]) not in (int, float)
            or payload["volatility_ratio"] < 0
            or not 0 <= payload["consensus_score"] <= 100
        ):
            raise Blocked("Parámetros de señal inválidos")
        messages = make_prompt(payload, headlines)
        if estimate(messages) > self.config.prompt_tokens:
            raise Blocked("Prompt demasiado grande")
        sig = signature(payload)
        context = digest(
            [
                VERSION,
                self.config.model,
                self.config.thinking,
                headlines,
                {k: v for k, v in payload.items() if k not in {"consensus_score", "score_final"}},
            ]
        )
        row = self.db.execute(
            "SELECT verdict FROM ai_cache WHERE signature=? AND context_hash=? AND expires_at>?",
            (sig, context, t.ts),
        ).fetchone()
        if row:
            t.cached = True
            return parse_verdict(row[0], "stop")
        decision = await self._chat(t, messages, first=True)
        assert isinstance(decision, AuditVerdict)
        if decision.decision != "VETO" and (
            payload["volatility_ratio"] > 2.0
            or payload["upcoming_event"]
            or decision.needs_web_check
        ):
            news = await self._search(t)
            second = await self._chat(t, make_prompt(payload, headlines, news))
            assert isinstance(second, AuditVerdict)
            decision = combine(decision, second)
        if self.paused(t.ts):
            raise Blocked("Auditor en pausa")
        self.db.execute(
            "INSERT OR REPLACE INTO ai_cache VALUES(?,?,?,?)",
            (sig, context, decision.model_dump_json(), t.ts + self.config.ttl_hours * 3600),
        )
        return decision

    async def weekly(self, now: int, stats: dict) -> str | None:
        async with self.lock:
            week = week_id(now)
            if self.db.execute("SELECT 1 FROM ai_weekly WHERE week=?", (week,)).fetchone():
                return None
            t = Trace(week, now, self.config.weekly_model, kind="weekly")
            try:
                report = await self._chat(t, weekly_prompt(stats), first=True)
                assert isinstance(report, str)
            except (Blocked, ValueError, TypeError, RecursionError, OverflowError):
                if not t.nano:
                    return None
                report = None
            with self._transaction():
                if report is None:
                    self._enqueue("Falló la revisión semanal IA")
                self.db.execute("UPDATE ai_weekly SET report=? WHERE week=?", (report, week))
                self._record(t, veto("Revisión semanal" if report else "Revisión fallida"))
            return report
