"""Verifica las reglas de Git en un repositorio temporal, sin tocar el índice del usuario."""

import shutil
import subprocess
from pathlib import Path

import pytest


def test_private_environment_and_sqlite_files_are_ignored(tmp_path):
    git = shutil.which("git")
    if not git:
        pytest.skip("Se necesita Git para comprobar las exclusiones")
    shutil.copyfile(Path(__file__).parents[1] / ".gitignore", tmp_path / ".gitignore")
    subprocess.run([git, "init", "-q"], cwd=tmp_path, check=True)
    private = [
        ".env",
        "config/.env",
        "tmp/bot.db",
        "bot.db-wal",
        "bot.db-shm",
        "bot.sqlite",
        "tmp/bot.sqlite-shm",
        "tmp/bot.sqlite3-journal",
    ]
    candidates = [*private, "config/.env.example", "src/storage/db.py"]
    result = subprocess.run(
        [git, "-c", "core.excludesFile=", "check-ignore", "--no-index", "--", *candidates],
        cwd=tmp_path,
        text=True,
        capture_output=True,
        check=True,
    )
    assert result.stdout.splitlines() == private
