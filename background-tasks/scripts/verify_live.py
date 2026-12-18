"""Manually verify background execution against a running server.

Start the server first (``uvicorn app.main:app``), then run:

    python scripts/verify_live.py [base_url]

The script prints how long each POST took to respond, every status change
seen while polling, and the final report result and notification log.
"""

import sys
import time

import httpx

POLL_INTERVAL_SECONDS = 0.1
TIMEOUT_SECONDS = 10.0


def verify_report(client: httpx.Client) -> None:
    print("== Report ==")
    started = time.perf_counter()
    response = client.post("/reports", json={"report_type": "sales", "rows": 100})
    elapsed = time.perf_counter() - started
    response.raise_for_status()
    accepted = response.json()
    print(f"POST /reports -> {response.status_code} in {elapsed * 1000:.1f} ms")
    print(f"  body: {accepted}")

    last_status = None
    while time.perf_counter() - started < TIMEOUT_SECONDS:
        report = client.get(accepted["status_url"]).json()
        if report["status"] != last_status:
            last_status = report["status"]
            print(f"  t={time.perf_counter() - started:5.2f}s  status={last_status}")
        if last_status in {"complete", "failed"}:
            print(f"Final report: {report}")
            return
        time.sleep(POLL_INTERVAL_SECONDS)
    raise SystemExit("Report did not finish before the timeout.")


def verify_notification(client: httpx.Client) -> None:
    print("== Notification ==")
    payload = {"recipient": "manager@example.com", "message": "Your report is ready."}
    baseline = client.get("/reports/notifications/log").json()["count"]
    started = time.perf_counter()
    response = client.post("/reports/notifications", json=payload)
    elapsed = time.perf_counter() - started
    response.raise_for_status()
    code, milliseconds = response.status_code, elapsed * 1000
    print(f"POST /reports/notifications -> {code} in {milliseconds:.1f} ms")
    count_now = client.get("/reports/notifications/log").json()["count"]
    print(f"  log immediately after: count={count_now} (was {baseline} before POST)")

    while time.perf_counter() - started < TIMEOUT_SECONDS:
        log = client.get("/reports/notifications/log").json()
        if log["count"] > baseline:
            seconds = time.perf_counter() - started
            print(f"  t={seconds:5.2f}s  delivered: {log['notifications'][-1]}")
            return
        time.sleep(POLL_INTERVAL_SECONDS)
    raise SystemExit("Notification was not delivered before the timeout.")


def main() -> None:
    base_url = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
    with httpx.Client(base_url=base_url, timeout=5) as client:
        verify_report(client)
        verify_notification(client)


if __name__ == "__main__":
    main()
