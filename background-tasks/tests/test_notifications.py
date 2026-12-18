"""Tests for notification scheduling, delivery logging and validation."""

from datetime import datetime
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from app.routers import reports

NOTIFICATION = {"recipient": "manager@example.com", "message": "Report ready."}


def test_create_notification_returns_accepted_response(client: TestClient) -> None:
    response = client.post("/reports/notifications", json=NOTIFICATION)

    assert response.status_code == 202
    assert response.json() == {
        "status": "scheduled",
        "recipient": "manager@example.com",
        "message": "Report ready.",
    }


def test_delivered_notification_appears_in_log(client: TestClient) -> None:
    client.post("/reports/notifications", json=NOTIFICATION)

    response = client.get("/reports/notifications/log")

    assert response.status_code == 200
    body = response.json()
    assert body["count"] == 1
    (record,) = body["notifications"]
    assert record["recipient"] == "manager@example.com"
    assert record["message"] == "Report ready."
    assert UUID(record["notification_id"])
    # Python 3.10's fromisoformat() does not accept a trailing "Z".
    delivered_at = record["delivered_at"].replace("Z", "+00:00")
    assert datetime.fromisoformat(delivered_at).tzinfo is not None


def test_notification_is_logged_only_after_delivery(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While the simulated delivery is running, the log must still be empty."""
    log_sizes_during_delivery: list[int] = []
    monkeypatch.setattr(
        reports.time,
        "sleep",
        lambda _seconds: log_sizes_during_delivery.append(
            len(reports._notification_log)
        ),
    )

    client.post("/reports/notifications", json=NOTIFICATION)

    assert log_sizes_during_delivery == [0]
    assert client.get("/reports/notifications/log").json()["count"] == 1


def test_notification_delivery_is_simulated_with_sleep(
    client: TestClient, no_delay: list[float]
) -> None:
    client.post("/reports/notifications", json=NOTIFICATION)

    assert no_delay == [reports.NOTIFICATION_DELIVERY_SECONDS]


def test_empty_notification_log(client: TestClient) -> None:
    response = client.get("/reports/notifications/log")

    assert response.status_code == 200
    assert response.json() == {"count": 0, "notifications": []}


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param({"message": "Hi"}, id="missing-recipient"),
        pytest.param({"recipient": "a@example.com"}, id="missing-message"),
        pytest.param({"recipient": "", "message": "Hi"}, id="empty-recipient"),
        pytest.param({"recipient": "   ", "message": "Hi"}, id="blank-recipient"),
        pytest.param({"recipient": "a@example.com", "message": ""}, id="empty-message"),
        pytest.param(
            {"recipient": "a@example.com", "message": "  \n "}, id="blank-message"
        ),
        pytest.param(
            {"recipient": "a@example.com", "message": "x" * 2001}, id="long-message"
        ),
        pytest.param({"recipient": None, "message": "Hi"}, id="null-recipient"),
        pytest.param("not an object", id="non-object-body"),
    ],
)
def test_invalid_notification_input_is_rejected(
    client: TestClient, payload: object
) -> None:
    response = client.post("/reports/notifications", json=payload)

    assert response.status_code == 422
    assert client.get("/reports/notifications/log").json()["count"] == 0


def test_malformed_json_notification_body_is_rejected(client: TestClient) -> None:
    response = client.post(
        "/reports/notifications",
        content=b"{not json}",
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 422
    assert client.get("/reports/notifications/log").json()["count"] == 0


def test_multiple_notifications_are_recorded_in_delivery_order(
    client: TestClient,
) -> None:
    recipients = ["alice@example.com", "bob@example.com", "carol@example.com"]
    for recipient in recipients:
        client.post(
            "/reports/notifications",
            json={"recipient": recipient, "message": f"Hello {recipient}"},
        )

    body = client.get("/reports/notifications/log").json()

    assert body["count"] == 3
    assert [record["recipient"] for record in body["notifications"]] == recipients
    assert [record["message"] for record in body["notifications"]] == [
        f"Hello {recipient}" for recipient in recipients
    ]
    assert len({record["notification_id"] for record in body["notifications"]}) == 3
