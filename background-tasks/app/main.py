"""FastAPI application entry point.

Run the development server from the ``exercises/background-tasks`` directory:

    uvicorn app.main:app --reload
"""

import logging

from fastapi import FastAPI

from app.routers import reports

# Show the background tasks' INFO log lines next to uvicorn's own output.
logging.basicConfig(level=logging.INFO, format="%(levelname)s:     %(message)s")

app = FastAPI(
    title="Background Task Management System",
    description=(
        "Demonstrates FastAPI `BackgroundTasks`: endpoints schedule slow work "
        "(report generation, notification delivery) and respond immediately, "
        "while the work finishes after the response has been sent."
    ),
    version="1.0.0",
)

app.include_router(reports.router, prefix="/reports")


@app.get("/", tags=["meta"], summary="Service information")
async def root() -> dict[str, str]:
    """Confirm the service is running and point to the interactive docs."""
    return {"service": app.title, "status": "ok", "docs": "/docs"}
