"""Shared fixtures.

Note on TestClient: it runs background tasks *before* returning control to
the test, so these in-process tests verify scheduling and state transitions,
not response timing. Real response timing is verified against a live server
in ``test_live_server.py``.
"""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.routers import reports


@pytest.fixture(autouse=True)
def clean_state() -> Iterator[None]:
    """Give every test empty report and notification stores."""
    reports.reset_state()
    yield
    reports.reset_state()


@pytest.fixture
def no_delay(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Replace ``time.sleep`` with a no-op that records requested durations."""
    sleep_calls: list[float] = []
    monkeypatch.setattr(reports.time, "sleep", sleep_calls.append)
    return sleep_calls


@pytest.fixture
def client(no_delay: list[float]) -> Iterator[TestClient]:
    """A TestClient whose background tasks finish instantly."""
    with TestClient(app) as test_client:
        yield test_client
