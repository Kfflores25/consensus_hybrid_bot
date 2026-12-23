import asyncio
import json
import httpx
import pytest
from src.notifications.telegram_bot import Telegram


def test_whitelist_and_controls(repo, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "dummy")
    monkeypatch.setenv("TELEGRAM_ALLOWED_CHAT_IDS", "")
    with pytest.raises(ValueError):
        Telegram(repo, "UTC", str)
    monkeypatch.setenv("TELEGRAM_ALLOWED_CHAT_IDS", "1,-2")
    tg = Telegram(repo, "UTC", str)
    assert not tg.available()
    assert tg.handle(3, "/kill") is None and not repo.get("KILL_SWITCH")
    assert tg.handle(1, "/pause") and repo.get("PAUSED")
    assert tg.handle(-2, "/resume") and not repo.get("PAUSED")
    assert tg.handle(-2, "/kill") and repo.get("KILL_SWITCH")
    assert tg.handle(1, "/resume") and repo.get("PAUSED")
    assert tg.handle(1, "/close 123") == "/close 123"


def test_shared_token_excludes_polling_token(repo, monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "dedicated")
    monkeypatch.setenv("TELEGRAM_NOTIFY_ONLY_TOKEN", "shared")
    monkeypatch.setenv("TELEGRAM_ALLOWED_CHAT_IDS", "1")
    with pytest.raises(ValueError, match="único"):
        Telegram(repo, "UTC", str)
    assert not Telegram(repo, "UTC", str, offline=True).ids


def test_shared_token_send_only(repo, monkeypatch):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.setenv("TELEGRAM_NOTIFY_ONLY_TOKEN", "shared")
    monkeypatch.setenv("TELEGRAM_ALLOWED_CHAT_IDS", "1")
    tg = Telegram(repo, "UTC", lambda _: pytest.fail("comando externo"))
    for chat in (1, 99):
        for op in ("/kill", "/pause", "/status", "/account", "/resume", "/ai_cost"):
            assert tg.handle(chat, op) is None
    assert not repo.get("KILL_SWITCH") and not repo.get("PAUSED")
    calls = []

    def request(req):
        calls.append(req.url.path.split("/")[-1])
        if calls[-1] == "sendMessage":
            body = json.loads(req.content)
            assert body["chat_id"] == 1 and body["text"].startswith("[Consensus] ")
        return httpx.Response(200, json={"ok": True})

    client = httpx.AsyncClient(transport=httpx.MockTransport(request))
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client)

    async def stop(*args):
        raise asyncio.CancelledError

    monkeypatch.setattr(asyncio, "sleep", stop)
    tg.notify("aviso")
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(tg.run())
    assert calls == ["getMe", "sendMessage"]
    assert tg.available() and repo.get("TG_OFFSET") is None
