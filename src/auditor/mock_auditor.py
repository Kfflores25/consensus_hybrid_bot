"""Adaptador local deliberadamente aislado de la caché real."""

from .client import DeepSeekAuditor, Trace
from .validator import AuditVerdict, veto
from .weekly_review import week_id


class MockAuditor(DeepSeekAuditor):
    async def audit(
        self, signal_id: str, payload: dict, headlines: list[str], now: int
    ) -> AuditVerdict:
        verdict = (
            veto("Auditor en pausa")
            if self.paused(now)
            else AuditVerdict(
                decision="APPROVE",
                size_multiplier=1.0,
                risk_score=0,
                needs_web_check=False,
                reason="Prueba offline sin auditoría externa",
            )
        )
        self._record(Trace(signal_id, now, "mock"), verdict)
        return verdict

    async def weekly(self, now: int, stats: dict) -> str | None:
        report = "## Revisión offline\n\nSin consulta a DeepSeek."
        inserted = self.db.execute(
            "INSERT OR IGNORE INTO ai_weekly VALUES(?,?,?)", ("mock-" + week_id(now), now, report)
        ).rowcount
        return report if inserted else None
