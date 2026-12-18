"""Pydantic models for the reports and notifications API.

Request models validate client input; response models document and
serialize exactly what the API returns.
"""

from datetime import datetime
from enum import Enum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

# A string that is stripped of surrounding whitespace before validation,
# so values such as "   " are rejected as empty.
NonBlankStr = StringConstraints(strip_whitespace=True, min_length=1)


class ReportStatus(str, Enum):  # str mixin: members compare equal to strings
    """Lifecycle states of a report.

    Normal flow: ``pending -> processing -> complete``.
    ``failed`` is reached only if generation raises an unexpected error,
    so a report can never be stuck in ``processing`` forever.
    """

    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETE = "complete"
    FAILED = "failed"


# --------------------------------------------------------------------------
# Reports
# --------------------------------------------------------------------------


class ReportCreate(BaseModel):
    """Request body for ``POST /reports``."""

    model_config = ConfigDict(
        json_schema_extra={"examples": [{"report_type": "sales", "rows": 100}]}
    )

    report_type: Annotated[str, NonBlankStr, Field(max_length=100)] = Field(
        description="Kind of report to generate, for example 'sales'."
    )
    rows: int = Field(
        ge=1,
        strict=True,
        description="Number of data rows to include in the report (at least 1).",
    )


class ReportResult(BaseModel):
    """Output produced by a successfully generated report."""

    summary: str
    rows_processed: int
    generated_at: datetime


class ReportAccepted(BaseModel):
    """Acknowledgement returned when report generation has been scheduled."""

    report_id: str
    report_type: str
    status: ReportStatus
    status_url: str = Field(description="Where to poll for the report's status.")


class Report(BaseModel):
    """Current state of a report, as returned by ``GET /reports/{report_id}``."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "report_id": "3f1c9a52-6d0e-4a57-9d43-2b8f0c1e7a10",
                    "report_type": "sales",
                    "rows": 100,
                    "status": "complete",
                    "result": {
                        "summary": "Sales report generated successfully from 100 rows.",
                        "rows_processed": 100,
                        "generated_at": "2026-12-17T12:00:02Z",
                    },
                    "error": None,
                }
            ]
        }
    )

    report_id: str
    report_type: str
    rows: int
    status: ReportStatus
    result: ReportResult | None = Field(
        default=None, description="Present only once the status is 'complete'."
    )
    error: str | None = Field(
        default=None, description="Safe error summary, present only if 'failed'."
    )


# --------------------------------------------------------------------------
# Notifications
# --------------------------------------------------------------------------


class NotificationCreate(BaseModel):
    """Request body for ``POST /reports/notifications``."""

    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "recipient": "manager@example.com",
                    "message": "Your sales report is ready.",
                }
            ]
        }
    )

    recipient: Annotated[str, NonBlankStr, Field(max_length=254)] = Field(
        description="Who the notification is for."
    )
    message: Annotated[str, NonBlankStr, Field(max_length=2000)] = Field(
        description="Notification content."
    )


class NotificationAccepted(BaseModel):
    """Acknowledgement returned when a notification has been scheduled."""

    status: Literal["scheduled"] = "scheduled"
    recipient: str
    message: str


class NotificationRecord(BaseModel):
    """A notification whose simulated delivery has finished."""

    notification_id: str
    recipient: str
    message: str
    delivered_at: datetime


class NotificationLog(BaseModel):
    """All delivered notifications, oldest first."""

    count: int
    notifications: list[NotificationRecord]


class ErrorResponse(BaseModel):
    """Error body produced by ``HTTPException``."""

    detail: str
