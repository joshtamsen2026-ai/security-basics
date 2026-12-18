# Hardened Items API

A FastAPI application hardened with **CORS** restricted to specific origins
and methods, **per-IP rate limiting**, **input sanitization** against stored
XSS, and **parameterized SQL** against SQL injection.

## Project structure

```text
security-basics/
├── app/
│   ├── main.py              # CORS, rate-limiting middleware, router wiring
│   └── routers/
│       └── items.py         # ItemCreate sanitization, GET/POST /items, SQL notes
├── tests/
│   ├── test_cors.py         # allowed/unknown origins, allowed/unused methods
│   ├── test_rate_limit.py   # 11th request -> 429; sliding window (fake clock)
│   └── test_items.py        # sanitization, validation, SQL-injection attempts
├── scripts/verify_security.py   # manual check against a running server
├── pyproject.toml           # pytest, ruff and mypy configuration
└── requirements.txt
```

## Setup and running

Requires Python 3.10+. From this directory:

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate    macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload
```

Interactive docs: <http://127.0.0.1:8000/docs>. Loading the docs uses 2 of
your 10 requests per minute (`/docs` and `/openapi.json`).

## Endpoints

| Method | Path | Purpose | Status |
| --- | --- | --- | --- |
| GET | `/items` | List items; optional `?search=` on the name | 200 |
| POST | `/items` | Create an item from sanitized `name`/`description` | 201 / 422 |

Any request beyond the limit returns `429 Too Many Requests`.

## CORS

Configured in `app/main.py` with `CORSMiddleware`:

| Setting | Value |
| --- | --- |
| `allow_origins` | `http://localhost:3000`, `http://localhost:5173` (no `*`) |
| `allow_methods` | `GET`, `POST`, the only methods the API serves |
| `allow_headers` | `Content-Type` (needed for JSON bodies) |
| `allow_credentials` | `False` (the API uses no cookies or auth headers) |
| `expose_headers` | `Retry-After`, `X-RateLimit-Limit`, `X-RateLimit-Remaining` |

To allow other front ends, set a comma-separated `ALLOWED_ORIGINS`
environment variable, e.g.
`ALLOWED_ORIGINS="https://app.example.com,https://admin.example.com"`.
The app refuses to start if it contains `*`.

CORS is the **outermost** middleware, so 429 responses still carry CORS
headers (a browser front end sees the real error), and preflight `OPTIONS`
requests are answered without using up the rate-limit budget.

CORS only instructs *browsers*; it does not stop `curl` or scripts. That is
what the rate limiter and input validation are for.

## Rate limiting

A middleware in `app/main.py` allows **10 requests per 60 seconds per client
IP**, using a sliding window. Every response carries `X-RateLimit-Limit` and
`X-RateLimit-Remaining`. Excess requests get:

```http
HTTP/1.1 429 Too Many Requests
Retry-After: 60

{"detail": "Rate limit exceeded: at most 10 requests per 60 seconds. Try again in 60 seconds."}
```

## Input sanitization

`ItemCreate` has a `@field_validator` (mode `"before"`) on `name` and
`description` that removes HTML tags and strips surrounding whitespace before
the length limits are checked:

| Input | Stored as |
| --- | --- |
| `"  <script>alert('xss')</script>Widget  "` | `"alert('xss')Widget"` |
| `"<b>Super</b> <i>Widget</i>"` | `"Super Widget"` |
| `"<<b>script>alert(1)<</b>/script>"` | `"alert(1)"` |
| `"<b></b>"` | rejected (empty after sanitizing) |
| `"5 < 6"` | `"5 < 6"` (not a tag, kept) |

Only the tags are removed; the text between them is kept. Without its tags,
`alert('xss')` is plain text that a browser displays and never runs. Removal
repeats until nothing changes, so nested tricks cannot reassemble a tag. A
name that is empty after sanitizing is rejected with `422`.

## SQL injection prevention

Items are stored in an in-memory SQLite database. `GET /items` contains a
comment comparing a vulnerable query (an f-string with user input) with the
safe, parameterized form (`?` placeholders), with example payloads. All SQL
in the app is constant text; user input only travels as bound parameters.
LIKE wildcards in `search` are escaped, so `%` matches a literal `%`.

## Testing

```bash
python -m pytest -v
```

### Manual verification

With the server running on a fresh start (budgets last 60 seconds):

```bash
python scripts/verify_security.py
```

It sends CORS preflights, posts an item containing `<script>` tags and
prints what was stored, then sends requests until it receives the 429.

## Limitations

- **In-memory state:** items and rate-limit counters reset on restart and
  are not shared between multiple worker processes. Production systems use a
  shared store such as Redis for rate limits.
- **Client IP behind a proxy:** the limiter uses the connecting IP. Behind a
  reverse proxy or load balancer, every client shares the proxy's IP; run
  uvicorn with `--proxy-headers --forwarded-allow-ips=<proxy IP>` so the real
  client IP is used. Never trust `X-Forwarded-For` from arbitrary clients.
- **Sanitization is defense in depth:** front ends must still escape data
  when rendering it (most frameworks do this by default).
