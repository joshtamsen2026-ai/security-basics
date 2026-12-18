"""Tests for the per-IP rate-limiting middleware and the RateLimiter class."""

import pytest
from fastapi.testclient import TestClient

from app.main import (
    DEFAULT_ALLOWED_ORIGINS,
    RATE_LIMIT_REQUESTS,
    RATE_LIMIT_WINDOW_SECONDS,
    RateLimiter,
    rate_limiter,
)


class FakeClock:
    """A controllable clock, so window expiry is tested without waiting."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


# --------------------------------------------------------------------------
# Through the application
# --------------------------------------------------------------------------


def test_configured_limit_is_ten_per_minute() -> None:
    assert RATE_LIMIT_REQUESTS == 10
    assert RATE_LIMIT_WINDOW_SECONDS == 60


def test_eleventh_rapid_request_gets_429(client: TestClient) -> None:
    """The assignment's check: call an endpoint 11 times rapidly."""
    statuses = [client.get("/items").status_code for _ in range(11)]

    assert statuses == [200] * 10 + [429]


def test_429_response_explains_when_to_retry(client: TestClient) -> None:
    for _ in range(RATE_LIMIT_REQUESTS):
        client.get("/items")

    response = client.get("/items")

    assert response.status_code == 429
    assert response.headers["retry-after"].isdigit()
    assert 1 <= int(response.headers["retry-after"]) <= 60
    assert response.headers["x-ratelimit-remaining"] == "0"
    assert "Rate limit exceeded" in response.json()["detail"]


def test_remaining_requests_are_reported(client: TestClient) -> None:
    remaining = [
        client.get("/items").headers["x-ratelimit-remaining"] for _ in range(3)
    ]

    assert remaining == ["9", "8", "7"]


def test_limit_counts_every_endpoint_and_method(client: TestClient) -> None:
    for index in range(RATE_LIMIT_REQUESTS):
        if index % 2:
            client.get("/items")
        else:
            client.post("/items", json={"name": f"item {index}"})

    assert client.post("/items", json={"name": "one too many"}).status_code == 429
    assert client.get("/openapi.json").status_code == 429


def test_rejected_request_is_not_processed(client: TestClient) -> None:
    for index in range(RATE_LIMIT_REQUESTS):
        client.post("/items", json={"name": f"item {index}"})

    assert client.post("/items", json={"name": "blocked"}).status_code == 429

    rate_limiter.reset()
    names = [item["name"] for item in client.get("/items").json()]
    assert "blocked" not in names
    assert len(names) == RATE_LIMIT_REQUESTS


def test_429_still_carries_cors_headers(client: TestClient) -> None:
    """A browser front end must be able to read the 429, not a CORS error."""
    origin = DEFAULT_ALLOWED_ORIGINS[0]
    for _ in range(RATE_LIMIT_REQUESTS):
        client.get("/items", headers={"Origin": origin})

    response = client.get("/items", headers={"Origin": origin})

    assert response.status_code == 429
    assert response.headers["access-control-allow-origin"] == origin


# --------------------------------------------------------------------------
# RateLimiter (unit tests with a fake clock)
# --------------------------------------------------------------------------


def test_limiter_allows_up_to_limit_then_blocks() -> None:
    limiter = RateLimiter(limit=3, window_seconds=60, clock=FakeClock())

    decisions = [limiter.check("1.2.3.4") for _ in range(4)]

    assert [d.allowed for d in decisions] == [True, True, True, False]
    assert [d.remaining for d in decisions] == [2, 1, 0, 0]


def test_limiter_tracks_each_ip_separately() -> None:
    limiter = RateLimiter(limit=1, window_seconds=60, clock=FakeClock())

    assert limiter.check("1.1.1.1").allowed
    assert not limiter.check("1.1.1.1").allowed
    assert limiter.check("2.2.2.2").allowed


def test_limiter_allows_again_after_window_passes() -> None:
    clock = FakeClock()
    limiter = RateLimiter(limit=2, window_seconds=60, clock=clock)
    limiter.check("ip")
    limiter.check("ip")

    clock.now += 59.9
    assert not limiter.check("ip").allowed

    clock.now += 0.1
    assert limiter.check("ip").allowed


def test_limiter_window_slides_instead_of_resetting() -> None:
    """Requests leave the window one by one, 60 s after each was made."""
    clock = FakeClock()
    limiter = RateLimiter(limit=2, window_seconds=60, clock=clock)
    limiter.check("ip")  # t=0
    clock.now += 30
    limiter.check("ip")  # t=30

    clock.now += 30  # t=60: the first request has expired, the second has not
    assert limiter.check("ip").allowed
    assert not limiter.check("ip").allowed


def test_limiter_reports_retry_after() -> None:
    clock = FakeClock()
    limiter = RateLimiter(limit=1, window_seconds=60, clock=clock)
    limiter.check("ip")

    clock.now += 45
    decision = limiter.check("ip")

    assert not decision.allowed
    assert decision.retry_after_seconds == 15


def test_blocked_requests_do_not_extend_the_window() -> None:
    clock = FakeClock()
    limiter = RateLimiter(limit=1, window_seconds=60, clock=clock)
    limiter.check("ip")
    for _ in range(5):
        clock.now += 10
        assert not limiter.check("ip").allowed

    clock.now += 10  # 60 s after the only *accepted* request
    assert limiter.check("ip").allowed


def test_limiter_prunes_idle_clients(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = FakeClock()
    limiter = RateLimiter(limit=5, window_seconds=60, clock=clock)
    monkeypatch.setattr(RateLimiter, "MAX_TRACKED_CLIENTS", 3)
    for ip in ("a", "b", "c", "d"):
        limiter.check(ip)

    clock.now += 61
    limiter.check("e")

    assert set(limiter._requests) == {"e"}
