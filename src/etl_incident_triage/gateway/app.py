"""FastAPI gateway exposing incident submission, status, reports, and health checks."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from uuid import UUID, uuid4

from fastapi import FastAPI, Header, Request, Response, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from etl_incident_triage.contracts import (
    Alert,
    ErrorEnvelope,
    HealthStatus,
    IncidentCreated,
    IncidentDetail,
    IncidentReport,
)
from etl_incident_triage.gateway.store import (
    IdempotencyConflictError,
    IncidentStore,
    InMemoryIncidentStore,
)


class GatewayError(Exception):
    """Domain error mapped to a structured ErrorEnvelope HTTP response."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


def _get_correlation_id(request: Request) -> str:
    correlation_id = getattr(request.state, "correlation_id", None)
    if isinstance(correlation_id, str) and correlation_id:
        return correlation_id
    return str(uuid4())


def _error_response(
    request: Request,
    *,
    status_code: int,
    code: str,
    message: str,
) -> JSONResponse:
    correlation_id = _get_correlation_id(request)
    envelope = ErrorEnvelope(
        code=code,
        message=message,
        correlation_id=correlation_id,
    )
    return JSONResponse(
        status_code=status_code,
        content=envelope.model_dump(mode="json"),
        headers={"X-Correlation-ID": correlation_id},
    )


def create_app(store: IncidentStore | None = None) -> FastAPI:
    """Create and configure the FastAPI gateway application."""
    incident_store: IncidentStore = store if store is not None else InMemoryIncidentStore()
    app = FastAPI(
        title="ETL Incident Triage Gateway",
        version="0.1.0",
    )
    app.state.store = incident_store

    @app.middleware("http")
    async def attach_correlation_id(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        incoming = request.headers.get("X-Correlation-ID", "").strip()
        correlation_id = incoming or str(uuid4())
        request.state.correlation_id = correlation_id
        response = await call_next(request)
        response.headers["X-Correlation-ID"] = correlation_id
        return response

    @app.exception_handler(GatewayError)
    async def handle_gateway_error(request: Request, exc: GatewayError) -> JSONResponse:
        return _error_response(
            request,
            status_code=exc.status_code,
            code=exc.code,
            message=exc.message,
        )

    @app.exception_handler(IdempotencyConflictError)
    async def handle_idempotency_conflict(
        request: Request,
        exc: IdempotencyConflictError,
    ) -> JSONResponse:
        return _error_response(
            request,
            status_code=status.HTTP_409_CONFLICT,
            code="idempotency_conflict",
            message=str(exc),
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request,
        exc: RequestValidationError,
    ) -> JSONResponse:
        return _error_response(
            request,
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            code="validation_error",
            message=f"Request validation failed: {len(exc.errors())} error(s).",
        )

    @app.post(
        "/incidents",
        response_model=IncidentCreated,
        status_code=status.HTTP_201_CREATED,
    )
    def submit_incident(
        alert: Alert,
        response: Response,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    ) -> IncidentCreated:
        cleaned_key = idempotency_key.strip() if idempotency_key is not None else ""
        if not cleaned_key:
            raise GatewayError(
                status_code=status.HTTP_400_BAD_REQUEST,
                code="missing_idempotency_key",
                message="A non-blank Idempotency-Key header is required.",
            )

        detail, created = incident_store.create_incident(alert, cleaned_key)
        if not created:
            response.status_code = status.HTTP_200_OK
        return IncidentCreated(incident_id=detail.incident_id, status=detail.status)

    @app.get("/incidents/{incident_id}", response_model=IncidentDetail)
    def get_incident(incident_id: UUID) -> IncidentDetail:
        detail = incident_store.get_incident(incident_id)
        if detail is None:
            raise GatewayError(
                status_code=status.HTTP_404_NOT_FOUND,
                code="incident_not_found",
                message=f"Incident {incident_id} was not found.",
            )
        return detail

    @app.get("/incidents/{incident_id}/report", response_model=IncidentReport)
    def get_incident_report(incident_id: UUID) -> IncidentReport:
        detail = incident_store.get_incident(incident_id)
        if detail is None:
            raise GatewayError(
                status_code=status.HTTP_404_NOT_FOUND,
                code="incident_not_found",
                message=f"Incident {incident_id} was not found.",
            )
        report = incident_store.get_report(incident_id)
        if report is None:
            raise GatewayError(
                status_code=status.HTTP_409_CONFLICT,
                code="report_not_ready",
                message=f"Report for incident {incident_id} is not available yet.",
            )
        return report

    @app.get("/health", response_model=HealthStatus)
    def health() -> HealthStatus:
        return HealthStatus(status="ok", checks={"gateway": "ok"})

    @app.get("/ready", response_model=HealthStatus)
    def ready(response: Response) -> HealthStatus:
        if not incident_store.is_ready():
            response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
            return HealthStatus(status="unavailable", checks={"store": "unavailable"})
        return HealthStatus(status="ok", checks={"store": "ok"})

    return app


app = create_app()
