from collections.abc import Callable
import asyncio
import os
import httpx
from src.storage.repositories import Repo
from src.core.clock import display, utc


class Telegram:
    def __init__(self, repo: Repo, zone: str, query: Callable[[str], str], offline: bool = False):
        self.repo, self.zone, self.query = repo, zone, query
        self.token = "" if offline else os.getenv("TELEGRAM_BOT_TOKEN", "")
        outbound = "" if offline else os.getenv("TELEGRAM_NOTIFY_ONLY_TOKEN", "")
        if self.token and outbound:
            raise ValueError("Elige un único modo de Telegram")
        self.notify_only = bool(outbound)
        self.token = outbound or self.token
        self.ids = (
            {
                int(i.strip())
                for i in os.getenv("TELEGRAM_ALLOWED_CHAT_IDS", "").split(",")
                if i.strip()
            }
            if self.token
            else set()
        )
        if self.token and not self.ids:
            raise ValueError("Lista de Telegram obligatoria")
        self.last_success = 0
        self.queue: asyncio.Queue = asyncio.Queue(500)

    def available(self) -> bool:
        return not self.ids or 0 <= utc() - self.last_success <= 60

    def notify(self, msg: str) -> None:
        if self.ids:
            for i in range(0, len(msg), 3700):
                if self.queue.full():
                    self.repo.log("Cola Telegram llena")
                    return
                self.queue.put_nowait((self.ids, msg[i : i + 3700]))

    def handle(self, chat: int, text: str) -> str | None:
        if self.notify_only:
            return None
        if chat not in self.ids:
            self.repo.log("Telegram no autorizado")
            return None
        cmd = text.strip().split()
        if not cmd:
            return None
        op = cmd[0].split("@")[0]
        r = self.repo
        if (
            op == "/resume"
            and self.repo.db.execute(
                "SELECT 1 FROM accounts WHERE login=? AND updated_at!=?",
                (r.login, r.get("LOADED_REVISION", 0)),
            ).fetchone()
        ):
            return "Hay cambios pendientes de reinicio"
        if op in ("/pause", "/resume", "/kill"):
            if op == "/resume" and r.get("KILL_SWITCH"):
                return "Parada de emergencia activa. Desbloqueo solo local."
            if op == "/kill":
                r.request_kill()
                return "Emergencia activa. Cierres propios en cola hasta tener calendario vigente, fuera de noticias y tras la duración mínima."
            r.set("PAUSED", op != "/resume")
            r.log("Telegram " + op)
            return "Entradas pausadas" if op != "/resume" else "Pausa manual retirada"
        if op == "/close" and len(cmd) == 5 and cmd[2:4] == ["--force-close", "CONFIRMAR"]:
            r.log("Telegram · solicitud de cierre forzado")
            return self.query(" ".join([op, *cmd[1:]]))
        if op in (
            "/status",
            "/account",
            "/positions",
            "/signals",
            "/ab_report",
            "/news_lock",
            "/ai_cost",
            "/reset_ai_budget",
        ) or (op == "/close" and len(cmd) == 2):
            r.log("Telegram " + op)
            return self.query(op + (" " + cmd[1] if op == "/close" else ""))
        return "Comando desconocido"

    async def _updates(self, client: httpx.AsyncClient, url: str) -> list:
        if self.notify_only:
            # getMe comprueba la conexión sin consumir mensajes de otro receptor.
            if not self.last_success or utc() - self.last_success >= 30:
                resp = await client.post(url + "getMe")
                if resp.raise_for_status().json().get("ok") is not True:
                    raise ValueError("Telegram no disponible")
                self.last_success = utc()
            return []
        resp = await client.post(
            url + "getUpdates",
            json={"offset": self.repo.get("TG_OFFSET", 0), "allowed_updates": ["message"]},
        )
        return resp.raise_for_status().json()["result"]

    async def run(self) -> None:
        if not self.ids:
            return
        url = "https://api.telegram.org/bot" + self.token + "/"
        async with httpx.AsyncClient(timeout=8, trust_env=False) as client:
            while True:
                try:
                    for event in await self._updates(client, url):
                        msg = event.get("message", {})
                        self.repo.set("TG_OFFSET", event["update_id"] + 1)
                        if not 0 <= utc() - msg.get("date", 0) < 60:
                            continue
                        chat = msg["chat"]["id"]
                        reply = self.handle(chat, msg.get("text", ""))
                        if reply:
                            self.queue.put_nowait(({chat}, reply))
                    while not self.queue.empty():
                        ids, body = self.queue.get_nowait()
                        for chat in ids:
                            text = display(utc(), self.zone) + " · " + body[:3900]
                            if self.notify_only:
                                text = "[Consensus] " + text
                            resp = await client.post(
                                url + "sendMessage", json={"chat_id": chat, "text": text}
                            )
                            if resp.raise_for_status().json().get("ok") is not True:
                                raise ValueError("Aviso no entregado")
                    if not self.notify_only:
                        self.last_success = utc()
                except Exception as exc:
                    self.last_success = 0
                    self.repo.log("Fallo Telegram " + type(exc).__name__)
                    await asyncio.sleep(6)
                await asyncio.sleep(2)
