import logging
import json
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path
from src.core.clock import display


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return json.dumps(
            dict(
                ts=display(int(record.created)),
                level=record.levelname,
                login=getattr(record, "login", None),
                signal_id=getattr(record, "signal_id", None),
                message=record.getMessage(),
            ),
            ensure_ascii=False,
        )


def setup(directory: Path) -> logging.Logger:
    directory.mkdir(exist_ok=True, parents=True)
    logger = logging.getLogger("bot")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    file = TimedRotatingFileHandler(
        directory / "bot.jsonl", when="midnight", utc=True, backupCount=30, encoding="utf-8"
    )
    for h in (file, logging.StreamHandler()):
        h.setFormatter(JsonFormatter())
        logger.addHandler(h)
    for name in ("httpx", "httpcore", "openai", "telegram"):
        logging.getLogger(name).disabled = True
    return logger
