"""Manually verify the hardening against a running server.

Start the server first (``uvicorn app.main:app``), then run:

    python scripts/verify_security.py [base_url]

Checks, in order: CORS (allowed vs unknown origin, allowed vs unused
method), input sanitization (<script> tags stripped), and rate limiting
(11 rapid requests -> the 11th gets 429). Run it on a freshly started server:
rate-limit budgets are per IP and last 60 seconds.
"""

import sys

import httpx

ITEMS_PATH = "/items"
ALLOWED_ORIGIN = "http://localhost:3000"
UNKNOWN_ORIGIN = "https://evil.example.com"


def preflight(client: httpx.Client, origin: str, method: str) -> httpx.Response:
    return client.options(
        ITEMS_PATH,
        headers={"Origin": origin, "Access-Control-Request-Method": method},
    )


def verify_cors(client: httpx.Client) -> None:
    print("== CORS ==")
    for origin, method in [
        (ALLOWED_ORIGIN, "POST"),
        (ALLOWED_ORIGIN, "DELETE"),
        (UNKNOWN_ORIGIN, "GET"),
    ]:
        response = preflight(client, origin, method)
        allowed = response.headers.get("access-control-allow-origin", "(none)")
        print(
            f"preflight {method:<6} from {origin:<26} -> {response.status_code}  "
            f"allow-origin: {allowed}"
        )


def verify_sanitization(client: httpx.Client) -> None:
    print("== Sanitization ==")
    payload = {
        "name": "  <script>alert('xss')</script><b>Widget</b>  ",
        "description": "<img src=x onerror=alert(1)>Safe text",
    }
    response = client.post(ITEMS_PATH, json=payload)
    print(f"sent:   {payload}")
    print(f"stored: {response.status_code} {response.json()}")


def verify_rate_limit(client: httpx.Client, already_sent: int) -> None:
    print("== Rate limiting ==")
    print(f"(requests already counted this minute: {already_sent})")
    for attempt in range(already_sent + 1, 12):
        response = client.get(ITEMS_PATH)
        remaining = response.headers.get("x-ratelimit-remaining")
        retry = response.headers.get("retry-after", "-")
        print(
            f"request {attempt:>2}: {response.status_code}  "
            f"remaining={remaining}  retry-after={retry}"
        )
        if response.status_code == 429:
            print(f"body: {response.json()}")
            return
    raise SystemExit("No 429 received - rate limiting is not working.")


def main() -> None:
    base_url = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
    with httpx.Client(base_url=base_url, timeout=5) as client:
        verify_cors(client)  # preflights are not rate limited
        verify_sanitization(client)  # 1 request
        verify_rate_limit(client, already_sent=1)


if __name__ == "__main__":
    main()
