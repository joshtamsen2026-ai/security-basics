"""Hardened FastAPI application: CORS, per-IP rate limiting, sanitized input.

Run the development server from the ``exercises/security-basics`` directory:

    uvicorn app.main:app --reload
"""

import math
import os
import time
from collections import deque
from collections.abc import Awaitable, Callable
from typing import NamedTuple

from fastapi import FastAPI, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.routers import items

# --------------------------------------------------------------------------
# Configuration
# --------------------------------------------------------------------------

# Front-end origins allowed to call this API from a browser. Override with a
# comma-separated ALLOWED_ORIGINS environment variable, e.g.
#     ALLOWED_ORIGINS="https://app.example.com,https://admin.example.com"
DEFAULT_ALLOWED_ORIGINS = ("http://localhost:3000", "http://localhost:5173")

# Only the methods this API actually serves. (CORS preflight OPTIONS requests
# are answered by the CORS middleware itself.)
ALLOWED_METHODS = ["GET", "POST"]

RATE_LIMIT_REQUESTS = 10
RATE_LIMIT_WINDOW_SECONDS = 60.0


def load_allowed_origins() -> list[str]:
    """Return the allowed CORS origins, refusing a wildcard.

    Origins come from ALLOWED_ORIGINS when it is set, otherwise from
    DEFAULT_ALLOWED_ORIGINS. A trailing "/" is removed, because browsers
    send the Origin header without one.
    """
    raw = os.environ.get("ALLOWED_ORIGINS")
    if raw is None:
        return list(DEFAULT_ALLOWED_ORIGINS)

    origins = [origin.strip().rstrip("/") for origin in raw.split(",")]
    origins = [origin for origin in origins if origin]
    if "*" in origins:
        raise ValueError(
            "ALLOWED_ORIGINS must list specific origins; the wildcard '*' is "
            "not allowed."
        )
    if not origins:
        raise ValueError("ALLOWED_ORIGINS is set but contains no origins.")
    return origins


# --------------------------------------------------------------------------
# Rate limiting
# --------------------------------------------------------------------------


class RateLimitDecision(NamedTuple):
    allowed: bool
    remaining: int
    retry_after_seconds: float


class RateLimiter:
    """Sliding-window rate limiter: at most ``limit`` requests per window per key.

    Each key (a client IP) keeps the timestamps of its requests from the last
    ``window_seconds``. A request is allowed while fewer than ``limit`` of
    them remain. A sliding window cannot be gamed by bursting across a fixed
    window boundary (e.g. 10 requests at 0:59 and 10 more at 1:00).

    The middleware calls ``check`` from the event loop without awaiting in
    between, so no lock is needed. State is in memory and per process.
    """

    # Above this many tracked clients, idle ones are pruned to bound memory.
    MAX_TRACKED_CLIENTS = 10_000

    def __init__(
        self,
        limit: int,
        window_seconds: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.limit = limit
        self.window_seconds = window_seconds
        self._clock = clock
        self._requests: dict[str, deque[float]] = {}

    def check(self, key: str) -> RateLimitDecision:
        """Record a request for ``key`` if it is within the limit."""
        now = self._clock()
        if len(self._requests) > self.MAX_TRACKED_CLIENTS:
            self._prune_idle_clients(now)

        timestamps = self._requests.setdefault(key, deque())
        while timestamps and now - timestamps[0] >= self.window_seconds:
            timestamps.popleft()

        if len(timestamps) >= self.limit:
            retry_after = self.window_seconds - (now - timestamps[0])
            return RateLimitDecision(False, 0, retry_after)

        timestamps.append(now)
        return RateLimitDecision(True, self.limit - len(timestamps), 0.0)

    def reset(self) -> None:
        """Forget all clients (used to isolate tests)."""
        self._requests.clear()

    def _prune_idle_clients(self, now: float) -> None:
        idle = [
            key
            for key, timestamps in self._requests.items()
            if not timestamps or now - timestamps[-1] >= self.window_seconds
        ]
        for key in idle:
            del self._requests[key]


rate_limiter = RateLimiter(RATE_LIMIT_REQUESTS, RATE_LIMIT_WINDOW_SECONDS)


# --------------------------------------------------------------------------
# Application
# --------------------------------------------------------------------------

app = FastAPI(
    title="Hardened Items API",
    description=(
        "Demonstrates API hardening: CORS restricted to specific origins and "
        f"methods, per-IP rate limiting ({RATE_LIMIT_REQUESTS} requests per "
        f"{RATE_LIMIT_WINDOW_SECONDS:g} seconds), HTML sanitization of input, "
        "and parameterized SQL queries."
    ),
    version="1.0.0",
)


@app.middleware("http")
async def rate_limit_requests(
    request: Request, call_next: Callable[[Request], Awaitable[Response]]
) -> Response:
    """Reject clients that exceed the rate limit with 429 Too Many Requests.

    Clients are identified by the connecting IP address. Behind a reverse
    proxy that would be the proxy's IP; see the README before deploying.
    """
    client_ip = request.client.host if request.client else "unknown"
    decision = rate_limiter.check(client_ip)
    limit_header = str(RATE_LIMIT_REQUESTS)

    if not decision.allowed:
        retry_after = max(1, math.ceil(decision.retry_after_seconds))
        return JSONResponse(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            content={
                "detail": (
                    f"Rate limit exceeded: at most {RATE_LIMIT_REQUESTS} requests "
                    f"per {RATE_LIMIT_WINDOW_SECONDS:g} seconds. "
                    f"Try again in {retry_after} seconds."
                )
            },
            headers={
                "Retry-After": str(retry_after),
                "X-RateLimit-Limit": limit_header,
                "X-RateLimit-Remaining": "0",
            },
        )

    response = await call_next(request)
    response.headers["X-RateLimit-Limit"] = limit_header
    response.headers["X-RateLimit-Remaining"] = str(decision.remaining)
    return response


# CORS is added *after* the rate limiter, which makes it the outermost
# middleware (the last one added runs first). That matters twice over:
#   * 429 responses still carry CORS headers, so a browser front end sees the
#     real "Too Many Requests" instead of an opaque CORS error;
#   * preflight OPTIONS requests are answered here and never use up a
#     client's request budget.
app.add_middleware(
    CORSMiddleware,
    allow_origins=load_allowed_origins(),
    allow_methods=ALLOWED_METHODS,
    allow_headers=["Content-Type"],
    allow_credentials=False,
    expose_headers=["Retry-After", "X-RateLimit-Limit", "X-RateLimit-Remaining"],
    max_age=600,
)

app.include_router(items.router, prefix="/items")
