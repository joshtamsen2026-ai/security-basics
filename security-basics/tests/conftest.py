"""Shared fixtures: every test starts with an empty database and a fresh
rate-limit budget, so tests never affect each other."""

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from app.main import app, rate_limiter
from app.routers import items


@pytest.fixture(autouse=True)
def clean_state() -> Iterator[None]:
    items.reset_database()
    rate_limiter.reset()
    yield
    items.reset_database()
    rate_limiter.reset()


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client
