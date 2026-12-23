"""Cierre solicitado por el operador. Nunca se retransmite un envío de resultado incierto."""

from collections.abc import Callable
from src.compliance.eightcap_guard import Blocked, ComplianceEngine
from src.core.models import Position
from src.core.clock import utc
from src.execution.base import ExecutionAdapter
from src.storage.repositories import Repo


class EmergencyExit:
    def __init__(self, repo: Repo, broker: ExecutionAdapter, engine: ComplianceEngine):
        self.repo = repo
        self.broker = broker
        self.engine = engine

    def _owned(self) -> dict[str, Position]:
        if self.broker.account().login != self.repo.login:
            raise Blocked("Cambio de cuenta durante la emergencia")
        return {p.position_id: p for p in self.broker.positions() if p.owned}

    def _submit(self, pid: str, queue: dict, forced: bool) -> str:
        # Reserva antes de cruzar la frontera de red. Después de un corte solo conciliar.
        if pid in queue["sent"]:
            return "Cierre ya enviado. Verifica el broker antes de cualquier otra acción."
        queue["sent"].append(pid)
        self.repo.set(self.repo.kill_key, queue)
        label = "Cierre forzado" if forced else "Cierre de emergencia"
        self.repo.log(f"{label} solicitado · {pid}")
        try:
            self.broker.close(pid)
        except Exception as exc:
            message = f"URGENTE · Cierre {pid} sin confirmar ({type(exc).__name__}). Revisa el broker. Sin reenvío automático."
            self.repo.log(message)
            return message
        return f"{label} enviado · {pid}"

    def drain(
        self,
        now: int,
        locked: Callable[[int, str], bool],
    ) -> list[str]:
        queue = self.repo.get(self.repo.kill_key)
        if queue is None or not self.repo.get("KILL_SWITCH"):
            return []
        positions = self._owned()
        if not positions:
            self.repo.set(self.repo.kill_key, None)
            return ["Cierres de emergencia conciliados. Continúa la pausa."]
        messages = []
        for pid, p in positions.items():
            if pid in queue["sent"]:
                continue
            try:
                self.broker.quote(p.symbol)
            except Exception:
                messages.append(f"Cierre {pid} en cola · sin cotización válida.")
                continue
            try:
                check = max(now, utc())
                self.engine.close(p, check, locked(check, p.symbol))
            except Blocked:
                messages.append(
                    f"Cierre {pid} en cola · verificar calendario, noticia o duración mínima."
                )
                continue
            messages.append(self._submit(pid, queue, False))
        return messages

    def force(self, pid: str, confirmation: str) -> str:
        expected = f"{self.repo.login}:{self.repo.mode}:{pid}"
        if not self.repo.get("KILL_SWITCH") or confirmation != expected:
            raise Blocked("Requiere /kill y confirmación exacta LOGIN:MODO:ID")
        queue = self.repo.get(self.repo.kill_key)
        if queue is None or pid not in self._owned():
            raise Blocked("Sin cierre propio pendiente para ese identificador")
        return self._submit(pid, queue, True)
