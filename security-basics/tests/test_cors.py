"""Tests for the CORS configuration."""

import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import DEFAULT_ALLOWED_ORIGINS, load_allowed_origins

ALLOWED_ORIGIN = DEFAULT_ALLOWED_ORIGINS[0]
UNKNOWN_ORIGIN = "https://evil.example.com"


def preflight(client: TestClient, origin: str, method: str) -> httpx.Response:
    return client.options(
        "/items",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": method,
            "Access-Control-Request-Headers": "content-type",
        },
    )


@pytest.mark.parametrize("origin", DEFAULT_ALLOWED_ORIGINS)
@pytest.mark.parametrize("method", ["GET", "POST"])
def test_preflight_from_allowed_origin_succeeds(
    client: TestClient, origin: str, method: str
) -> None:
    response = preflight(client, origin, method)

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == origin
    allowed_methods = {
        m.strip() for m in response.headers["access-control-allow-methods"].split(",")
    }
    assert allowed_methods == {"GET", "POST"}  # only what the API uses
    assert "content-type" in response.headers["access-control-allow-headers"].lower()


@pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE"])
def test_preflight_for_unused_method_is_rejected(
    client: TestClient, method: str
) -> None:
    response = preflight(client, ALLOWED_ORIGIN, method)

    assert response.status_code == 400


def test_preflight_from_unknown_origin_is_rejected(client: TestClient) -> None:
    response = preflight(client, UNKNOWN_ORIGIN, "GET")

    assert response.status_code == 400
    assert "access-control-allow-origin" not in response.headers


def test_allowed_origin_receives_cors_headers(client: TestClient) -> None:
    response = client.get("/items", headers={"Origin": ALLOWED_ORIGIN})

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == ALLOWED_ORIGIN
    exposed = response.headers["access-control-expose-headers"].lower()
    assert "retry-after" in exposed
    assert "x-ratelimit-remaining" in exposed


def test_unknown_origin_receives_no_cors_headers(client: TestClient) -> None:
    """No wildcard: an origin that is not listed is never allowed."""
    response = client.get("/items", headers={"Origin": UNKNOWN_ORIGIN})

    assert "access-control-allow-origin" not in response.headers


def test_credentials_are_not_allowed(client: TestClient) -> None:
    response = client.get("/items", headers={"Origin": ALLOWED_ORIGIN})

    assert "access-control-allow-credentials" not in response.headers


def test_preflight_does_not_use_rate_limit_budget(client: TestClient) -> None:
    for _ in range(20):
        assert preflight(client, ALLOWED_ORIGIN, "POST").status_code == 200

    assert client.get("/items").headers["x-ratelimit-remaining"] == "9"


# --------------------------------------------------------------------------
# load_allowed_origins
# --------------------------------------------------------------------------


def test_default_origins_are_specific(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("ALLOWED_ORIGINS", raising=False)

    origins = load_allowed_origins()

    assert origins == list(DEFAULT_ALLOWED_ORIGINS)
    assert "*" not in origins


def test_origins_can_be_configured(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "ALLOWED_ORIGINS", " https://app.example.com/ , https://admin.example.com"
    )

    assert load_allowed_origins() == [
        "https://app.example.com",
        "https://admin.example.com",
    ]


@pytest.mark.parametrize("value", ["*", "https://app.example.com,*", " , "])
def test_wildcard_or_empty_origins_are_refused(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("ALLOWED_ORIGINS", value)

    with pytest.raises(ValueError):
        load_allowed_origins()
