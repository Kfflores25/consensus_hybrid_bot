import pytest
from src.config import load
from src.core.models import AccountState
from src.markets.base import SignalCandidate
from src.storage.db import connect
from src.storage.repositories import Repo


@pytest.fixture
def cfg():
    return load(True)


@pytest.fixture
def acct():
    return AccountState("OFFLINE", 5000, 5000, 0, 5000, 100, {"currency": "USD"})


@pytest.fixture
def candidate():
    return SignalCandidate(
        "s1", "EURUSD", "forex", 1, 0.001, 1700000000, 80, 80, 80, 4, 1.1, 0, 0, 1
    )


@pytest.fixture
def repo():
    db = connect(":memory:")
    yield Repo(db, "OFFLINE", "SIMULATION")
    db.close()
