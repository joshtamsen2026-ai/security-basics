"""Report generation and notification endpoints backed by BackgroundTasks.

Each POST endpoint does only fast, non-blocking work (validate, record,
schedule) and returns immediately. The slow work is handed to FastAPI's
``BackgroundTasks``, which runs it *after* the HTTP response has been sent.
The background functions are plain ``def`` functions, so FastAPI runs them
in a worker thread and their blocking ``time.sleep()`` never stalls the
event loop.

State lives in memory: it is lost on restart and is not shared between
multiple worker processes. See the README for details.
"""

import logging
import time
from datetime import datetime, timezone
from threading import Lock
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, HTTPException, Response, status

from app.schemas import (
    ErrorResponse,
    NotificationAccepted,
    NotificationCreate,
    NotificationLog,
    NotificationRecord,
    Report,
    ReportAccepted,
    ReportCreate,
    ReportResult,
    ReportStatus,
)

logger = logging.getLogger(__name__)

router = APIRouter(tags=["reports"])

# The ~2 s of simulated report work is split into two phases so that a client
# polling GET /reports/{report_id} can observe every lifecycle state.
REPORT_QUEUED_SECONDS = 1.0  # waiting to be picked up: status stays "pending"
REPORT_PROCESSING_SECONDS = 1.0  # doing the work: status is "processing"
REPORT_GENERATION_SECONDS = REPORT_QUEUED_SECONDS + REPORT_PROCESSING_SECONDS
NOTIFICATION_DELIVERY_SECONDS = 1.0

# --------------------------------------------------------------------------
# In-memory state
#
# Background tasks run in worker threads while requests are being served,
# so every read and write goes through ``_state_lock``. The lock is held only
# for the instant a value is read or replaced -- never while sleeping.
# Report records are immutable snapshots: updates replace the whole record,
# so a reader can never observe a half-updated report.
# --------------------------------------------------------------------------

_state_lock = Lock()
_reports: dict[str, Report] = {}
_notification_log: list[NotificationRecord] = []


def reset_state() -> None:
    """Clear all reports and notifications (used to isolate tests)."""
    with _state_lock:
        _reports.clear()
        _notification_log.clear()


def _save_report(report: Report) -> None:
    with _state_lock:
        _reports[report.report_id] = report


def _get_report(report_id: str) -> Report | None:
    with _state_lock:
        return _reports.get(report_id)


def _update_report(report_id: str, **changes: object) -> None:
    with _state_lock:
        _reports[report_id] = _reports[report_id].model_copy(update=changes)


# --------------------------------------------------------------------------
# Background tasks
# --------------------------------------------------------------------------


def _build_report_result(report_type: str, rows: int) -> ReportResult:
    """Produce the simulated output of a finished report."""
    return ReportResult(
        summary=(
            f"{report_type.capitalize()} report generated successfully "
            f"from {rows} rows."
        ),
        rows_processed=rows,
        generated_at=datetime.now(timezone.utc),
    )


def generate_report(report_id: str, report_type: str, rows: int) -> None:
    """Simulate generating a report: ``pending -> processing -> complete``.

    The report is created as ``pending`` by ``POST /reports``. This task first
    simulates the time a job waits before work begins (still ``pending``),
    then marks it ``processing`` while simulating the work itself, and finally
    stores the result and marks it ``complete``.

    If anything unexpected goes wrong, the report is marked ``failed`` with a
    safe message (the full traceback goes to the server log, not the client),
    so clients polling the report are never left waiting forever.
    """
    time.sleep(REPORT_QUEUED_SECONDS)
    _update_report(report_id, status=ReportStatus.PROCESSING)
    logger.info("Report %s: processing", report_id)

    try:
        time.sleep(REPORT_PROCESSING_SECONDS)
        result = _build_report_result(report_type, rows)
    except Exception:
        logger.exception("Report %s: generation failed", report_id)
        _update_report(
            report_id,
            status=ReportStatus.FAILED,
            error="Report generation failed due to an internal error.",
        )
        return

    _update_report(report_id, status=ReportStatus.COMPLETE, result=result)
    logger.info("Report %s: complete", report_id)


def send_notification(recipient: str, message: str) -> None:
    """Simulate delivering a notification, then record it in the log.

    The record is appended only *after* the simulated delivery finishes, so
    the log never lists a notification that has not been delivered yet.
    """
    time.sleep(NOTIFICATION_DELIVERY_SECONDS)
    record = NotificationRecord(
        notification_id=str(uuid4()),
        recipient=recipient,
        message=message,
        delivered_at=datetime.now(timezone.utc),
    )
    with _state_lock:
        _notification_log.append(record)
    logger.info("Notification %s delivered", record.notification_id)


# --------------------------------------------------------------------------
# Endpoints
#
# The static ``/notifications...`` routes are declared before the dynamic
# ``/{report_id}`` route so they can never be captured by it.
# --------------------------------------------------------------------------


@router.post(
    "/notifications",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Schedule a notification",
    description=(
        "Validates the notification and schedules its delivery as a background "
        "task. Responds immediately with **202 Accepted**; the notification "
        "appears in the log once its simulated delivery "
        f"(~{NOTIFICATION_DELIVERY_SECONDS:g}s) has finished."
    ),
)
async def create_notification(
    notification: NotificationCreate, background_tasks: BackgroundTasks
) -> NotificationAccepted:
    background_tasks.add_task(
        send_notification, notification.recipient, notification.message
    )
    return NotificationAccepted(
        recipient=notification.recipient, message=notification.message
    )


@router.get(
    "/notifications/log",
    summary="List delivered notifications",
    description=(
        "Returns every notification whose simulated delivery has completed, "
        "oldest first. Returns `count: 0` and an empty list when none exist."
    ),
)
async def get_notification_log() -> NotificationLog:
    with _state_lock:
        delivered = list(_notification_log)
    return NotificationLog(count=len(delivered), notifications=delivered)


@router.post(
    "",
    status_code=status.HTTP_202_ACCEPTED,
    summary="Create a report",
    description=(
        "Creates a report in the `pending` state and schedules its generation "
        "as a background task. Responds immediately with **202 Accepted** and "
        "a `status_url` (also sent as the `Location` header) to poll. "
        f"Generation takes ~{REPORT_GENERATION_SECONDS:g}s."
    ),
)
async def create_report(
    report_request: ReportCreate,
    background_tasks: BackgroundTasks,
    response: Response,
) -> ReportAccepted:
    report = Report(
        report_id=str(uuid4()),
        report_type=report_request.report_type,
        rows=report_request.rows,
        status=ReportStatus.PENDING,
    )
    _save_report(report)
    background_tasks.add_task(
        generate_report, report.report_id, report.report_type, report.rows
    )

    status_url = f"/reports/{report.report_id}"
    response.headers["Location"] = status_url
    return ReportAccepted(
        report_id=report.report_id,
        report_type=report.report_type,
        status=report.status,
        status_url=status_url,
    )


@router.get(
    "/{report_id}",
    summary="Get a report's status and result",
    description=(
        "Returns the report's current lifecycle status. `result` is populated "
        "once the status is `complete`."
    ),
    responses={status.HTTP_404_NOT_FOUND: {"model": ErrorResponse}},
)
async def get_report(report_id: str) -> Report:
    report = _get_report(report_id)
    if report is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Report '{report_id}' not found.",
        )
    return report
