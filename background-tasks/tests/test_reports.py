"""Tests for report creation, lifecycle, retrieval and validation."""

from datetime import datetime
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from app.routers import reports
from app.schemas import Report, ReportStatus

SALES_REPORT = {"report_type": "sales", "rows": 100}


def create_report(client: TestClient, payload: dict = SALES_REPORT) -> dict:
    response = client.post("/reports", json=payload)
    assert response.status_code == 202, response.text
    return response.json()


# --------------------------------------------------------------------------
# Creation
# --------------------------------------------------------------------------


def test_create_report_returns_accepted_response(client: TestClient) -> None:
    response = client.post("/reports", json=SALES_REPORT)

    assert response.status_code == 202
    body = response.json()
    assert set(body) == {"report_id", "report_type", "status", "status_url"}
    assert UUID(body["report_id"])  # a valid UUID string
    assert body["report_type"] == "sales"
    assert body["status"] == "pending"  # the state at the moment of responding
    assert body["status_url"] == f"/reports/{body['report_id']}"
    assert response.headers["location"] == body["status_url"]


def test_each_report_gets_a_unique_id(client: TestClient) -> None:
    first = create_report(client)
    second = create_report(client)

    assert first["report_id"] != second["report_id"]


def test_new_report_is_stored_as_pending_and_scheduled(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With the background task stubbed out, the stored report stays pending."""
    scheduled_calls: list[tuple[str, str, int]] = []
    monkeypatch.setattr(
        reports,
        "generate_report",
        lambda *args: scheduled_calls.append(args),
    )

    report_id = create_report(client)["report_id"]

    assert scheduled_calls == [(report_id, "sales", 100)]
    body = client.get(f"/reports/{report_id}").json()
    assert body["status"] == "pending"
    assert body["result"] is None


def test_create_report_strips_whitespace_from_report_type(client: TestClient) -> None:
    body = create_report(client, {"report_type": "  inventory  ", "rows": 5})

    assert body["report_type"] == "inventory"


# --------------------------------------------------------------------------
# Lifecycle
# --------------------------------------------------------------------------


def test_report_status_during_each_simulated_phase(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Inspect the stored status at the exact moment each ``time.sleep`` runs."""
    statuses_during_sleeps: list[ReportStatus] = []

    def observe_status(_seconds: float) -> None:
        (report,) = reports._reports.values()
        statuses_during_sleeps.append(report.status)

    monkeypatch.setattr(reports.time, "sleep", observe_status)

    create_report(client)

    # Queued phase, then the work phase.
    assert statuses_during_sleeps == [ReportStatus.PENDING, ReportStatus.PROCESSING]


def test_report_lifecycle_follows_pending_processing_complete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Drive the task function directly and record every state it passes through."""
    report_id = "lifecycle-test"
    reports._save_report(
        Report(
            report_id=report_id,
            report_type="sales",
            rows=10,
            status=ReportStatus.PENDING,
        )
    )

    def current_status() -> ReportStatus:
        report = reports._get_report(report_id)
        assert report is not None, f"report {report_id!r} disappeared from the store"
        return report.status

    observed = [current_status()]
    monkeypatch.setattr(
        reports.time,
        "sleep",
        lambda _seconds: observed.append(current_status()),
    )

    reports.generate_report(report_id, "sales", 10)
    observed.append(current_status())

    assert observed == [
        ReportStatus.PENDING,  # just created
        ReportStatus.PENDING,  # during the queued phase
        ReportStatus.PROCESSING,  # during the work phase
        ReportStatus.COMPLETE,  # after the task finishes
    ]


def test_report_generation_simulates_about_two_seconds(
    client: TestClient, no_delay: list[float]
) -> None:
    create_report(client)

    assert no_delay == [
        reports.REPORT_QUEUED_SECONDS,
        reports.REPORT_PROCESSING_SECONDS,
    ]
    assert sum(no_delay) == pytest.approx(2.0)


def test_report_becomes_complete_after_background_task(client: TestClient) -> None:
    report_id = create_report(client)["report_id"]

    body = client.get(f"/reports/{report_id}").json()

    assert body["status"] == "complete"


def test_completed_report_contains_generated_result(client: TestClient) -> None:
    report_id = create_report(client, {"report_type": "sales", "rows": 250})[
        "report_id"
    ]

    response = client.get(f"/reports/{report_id}")

    assert response.status_code == 200
    body = response.json()
    assert body["report_id"] == report_id
    assert body["report_type"] == "sales"
    assert body["rows"] == 250
    assert body["error"] is None
    result = body["result"]
    assert result["summary"] == "Sales report generated successfully from 250 rows."
    assert result["rows_processed"] == 250
    # Python 3.10's fromisoformat() does not accept a trailing "Z".
    generated_at = result["generated_at"].replace("Z", "+00:00")
    assert datetime.fromisoformat(generated_at).tzinfo is not None


def test_unexpected_generation_error_marks_report_failed(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken_builder(_report_type: str, _rows: int) -> None:
        raise RuntimeError("database password is hunter2")

    monkeypatch.setattr(reports, "_build_report_result", broken_builder)

    report_id = create_report(client)["report_id"]
    body = client.get(f"/reports/{report_id}").json()

    assert body["status"] == "failed"
    assert body["result"] is None
    assert body["error"] == "Report generation failed due to an internal error."
    assert "hunter2" not in str(body)  # internal details are not leaked


# --------------------------------------------------------------------------
# Retrieval and validation errors
# --------------------------------------------------------------------------


def test_unknown_report_returns_404(client: TestClient) -> None:
    response = client.get("/reports/does-not-exist")

    assert response.status_code == 404
    assert response.json() == {"detail": "Report 'does-not-exist' not found."}


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param({"rows": 100}, id="missing-report-type"),
        pytest.param({"report_type": "sales"}, id="missing-rows"),
        pytest.param({"report_type": "", "rows": 100}, id="empty-report-type"),
        pytest.param({"report_type": "   ", "rows": 100}, id="blank-report-type"),
        pytest.param({"report_type": "x" * 101, "rows": 100}, id="long-report-type"),
        pytest.param({"report_type": "sales", "rows": 0}, id="zero-rows"),
        pytest.param({"report_type": "sales", "rows": -5}, id="negative-rows"),
        pytest.param({"report_type": "sales", "rows": "100"}, id="string-rows"),
        pytest.param({"report_type": "sales", "rows": 1.5}, id="fractional-rows"),
        pytest.param({"report_type": "sales", "rows": True}, id="boolean-rows"),
        pytest.param({"report_type": 42, "rows": 100}, id="non-string-report-type"),
        pytest.param([], id="non-object-body"),
    ],
)
def test_invalid_report_input_is_rejected(client: TestClient, payload: object) -> None:
    response = client.post("/reports", json=payload)

    assert response.status_code == 422
    assert "detail" in response.json()
    assert reports._reports == {}  # nothing was created or scheduled


def test_malformed_json_report_body_is_rejected(client: TestClient) -> None:
    response = client.post(
        "/reports",
        content=b'{"report_type": "sales", "rows": ',
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 422
    assert response.json()["detail"][0]["type"] == "json_invalid"


# --------------------------------------------------------------------------
# Many reports
# --------------------------------------------------------------------------


def test_many_reports_are_created_without_id_collisions(client: TestClient) -> None:
    created = [
        create_report(client, {"report_type": f"type-{index}", "rows": index + 1})
        for index in range(25)
    ]

    report_ids = [report["report_id"] for report in created]
    assert len(set(report_ids)) == 25
    for index, report_id in enumerate(report_ids):
        body = client.get(f"/reports/{report_id}").json()
        assert body["report_type"] == f"type-{index}"
        assert body["rows"] == index + 1
        assert body["status"] == "complete"
