"""End-to-end timing tests against a real uvicorn server over real HTTP.

TestClient waits for background tasks before returning, so it cannot prove
that responses are sent *before* the work finishes. These tests start a real
server in a background thread, use real (un-patched) sleeps, and measure the
actual HTTP round-trip time. They take about four seconds in total.
"""

import socket
import threading
import time
from collections.abc import Callable, Iterator

import httpx
import pytest
import uvicorn

from app.main import app
from app.routers import reports

POLL_INTERVAL_SECONDS = 0.05
POLL_TIMEOUT_SECONDS = 10.0


def find_free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
def live_client() -> Iterator[httpx.Client]:
    port = find_free_port()
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 5
    while not server.started:
        assert time.monotonic() < deadline, "server did not start in time"
        time.sleep(0.01)

    with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=5) as client:
        yield client

    server.should_exit = True
    thread.join(timeout=5)


def poll_until(check: Callable[[], bool]) -> None:
    deadline = time.monotonic() + POLL_TIMEOUT_SECONDS
    while not check():
        assert time.monotonic() < deadline, "condition not met before timeout"
        time.sleep(POLL_INTERVAL_SECONDS)


def test_report_response_arrives_before_generation_finishes(
    live_client: httpx.Client,
) -> None:
    started = time.perf_counter()
    response = live_client.post("/reports", json={"report_type": "sales", "rows": 42})
    response_seconds = time.perf_counter() - started

    assert response.status_code == 202
    assert response.json()["status"] == "pending"
    # Well under the 2 s of simulated work: the server did not wait for it.
    assert response_seconds < reports.REPORT_GENERATION_SECONDS / 2

    # Poll like a real client and record each distinct status seen, in order.
    status_url = response.json()["status_url"]
    observed: list[str] = []

    def record_status() -> bool:
        current = live_client.get(status_url).json()["status"]
        if not observed or observed[-1] != current:
            observed.append(current)
        return current == "complete"

    poll_until(record_status)
    completed_after = time.perf_counter() - started

    assert observed == ["pending", "processing", "complete"]
    assert completed_after >= reports.REPORT_GENERATION_SECONDS * 0.9
    assert live_client.get(status_url).json()["result"]["rows_processed"] == 42


def test_notification_response_arrives_before_delivery_finishes(
    live_client: httpx.Client,
) -> None:
    started = time.perf_counter()
    response = live_client.post(
        "/reports/notifications",
        json={"recipient": "ops@example.com", "message": "Nightly job done."},
    )
    response_seconds = time.perf_counter() - started

    assert response.status_code == 202
    assert response_seconds < reports.NOTIFICATION_DELIVERY_SECONDS / 2
    assert live_client.get("/reports/notifications/log").json()["count"] == 0

    poll_until(
        lambda: live_client.get("/reports/notifications/log").json()["count"] == 1
    )
    delivered = live_client.get("/reports/notifications/log").json()["notifications"]
    assert delivered[0]["recipient"] == "ops@example.com"
    assert delivered[0]["message"] == "Nightly job done."
