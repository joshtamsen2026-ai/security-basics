"""Application-level tests: routing, router registration and documentation.

These tests rely only on public behaviour (HTTP responses, the OpenAPI
schema and the router's own route list), not on FastAPI internals.
"""

import warnings

from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from app.main import app
from app.routers import reports

REQUIRED_ENDPOINTS = {
    ("/reports", "POST"),
    ("/reports/{report_id}", "GET"),
    ("/reports/notifications", "POST"),
    ("/reports/notifications/log", "GET"),
}


def duplicate_operation_warnings(application: FastAPI) -> list[str]:
    """Build a fresh OpenAPI schema and return any duplicate-operation warnings.

    FastAPI warns about duplicate operation IDs when the same route is
    registered more than once, e.g. if a router is included twice.
    """
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        get_openapi(title="check", version="0", routes=application.routes)
    return [
        str(w.message) for w in caught if "Duplicate Operation ID" in str(w.message)
    ]


def test_notification_log_route_is_not_captured_by_report_id_route(
    client: TestClient,
) -> None:
    # Create a report so the /{report_id} route has data it could wrongly match.
    client.post("/reports", json={"report_type": "sales", "rows": 1})

    response = client.get("/reports/notifications/log")

    assert response.status_code == 200
    assert response.json() == {"count": 0, "notifications": []}


def test_static_notification_routes_are_declared_before_dynamic_route() -> None:
    paths = [
        route.path for route in reports.router.routes if isinstance(route, APIRoute)
    ]

    dynamic_index = paths.index("/{report_id}")
    assert paths.index("/notifications") < dynamic_index
    assert paths.index("/notifications/log") < dynamic_index


def test_existing_root_route_still_works(client: TestClient) -> None:
    response = client.get("/")

    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_swagger_docs_are_served(client: TestClient) -> None:
    response = client.get("/docs")

    assert response.status_code == 200
    assert "swagger-ui" in response.text


def test_openapi_schema_includes_all_required_endpoints(client: TestClient) -> None:
    paths = client.get("/openapi.json").json()["paths"]

    documented = {
        (path, method.upper())
        for path, operations in paths.items()
        for method in operations
    }
    assert REQUIRED_ENDPOINTS <= documented
    assert paths["/reports"]["post"]["responses"].keys() >= {"202", "422"}
    assert paths["/reports/notifications"]["post"]["responses"].keys() >= {"202"}
    assert "404" in paths["/reports/{report_id}"]["get"]["responses"]


def test_reports_router_is_registered_exactly_once(client: TestClient) -> None:
    assert duplicate_operation_warnings(app) == []

    paths = client.get("/openapi.json").json()["paths"]
    assert not any(path.startswith("/reports/reports") for path in paths)
    assert client.get("/reports/reports/notifications/log").status_code == 404


def test_duplicate_registration_check_detects_a_double_include() -> None:
    """Control: prove the check above would fail if the router were included twice."""
    double_included = FastAPI()
    double_included.include_router(reports.router, prefix="/reports")
    double_included.include_router(reports.router, prefix="/reports")

    assert len(duplicate_operation_warnings(double_included)) == len(REQUIRED_ENDPOINTS)
