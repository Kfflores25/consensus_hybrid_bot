import sqlite3
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def connect(path: str | Path, readonly: bool = False) -> sqlite3.Connection:
    if readonly:
        path = Path(path).resolve().as_uri() + "?mode=ro"
    db = sqlite3.connect(path, uri=readonly, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA busy_timeout=5000")
    if not readonly:
        db.execute("PRAGMA journal_mode=WAL")
        if db.execute("PRAGMA user_version").fetchone()[0] > 1:
            raise RuntimeError("Versión SQLite posterior al bot")
        scripts = [
            (ROOT / p / "schema.sql").read_text(encoding="utf-8")
            for p in ("storage", "markets", "execution", "auditor")
        ]
        db.executescript(
            "BEGIN IMMEDIATE;\n" + "\n".join(scripts) + "\nPRAGMA user_version=1; COMMIT;"
        )
    return db


def backup(db: sqlite3.Connection, folder: Path, now: int) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / (datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d") + ".sqlite")
    if not target.exists():
        temp = target.with_suffix(".tmp")
        out = sqlite3.connect(temp)
        try:
            db.backup(out)
            if out.execute("pragma quick_check").fetchone()[0] != "ok":
                raise OSError("Copia no íntegra")
        finally:
            out.close()
        temp.replace(target)
    return target
