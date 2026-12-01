"""Incident persistence boundary and thread-safe in-memory implementation."""

from __future__ import annotations

from datetime import UTC, datetime
from hashlib import sha256
from threading import RLock
from typing import Protocol
from uuid import UUID, uuid4

from etl_incident_triage.contracts import (
    Alert,
    IncidentDetail,
    IncidentEvent,
    IncidentReport,
    IncidentStatus,
)


class IdempotencyConflictError(Exception):
    """Raised when an Idempotency-Key is reused with a different alert payload."""


class IncidentNotFoundError(Exception):
    """Raised when an operation references an unknown incident ID."""


class IncidentStore(Protocol):
    """Storage contract for incidents, idempotency keys, events, and reports."""

    def create_incident(self, alert: Alert, idempotency_key: str) -> tuple[IncidentDetail, bool]:
        """Store a new incident or return the existing one for the idempotency key."""
        ...

    def get_incident(self, incident_id: UUID) -> IncidentDetail | None:
        """Return incident details by ID, or None if not found."""
        ...

    def get_report(self, incident_id: UUID) -> IncidentReport | None:
        """Return the report for an incident, or None if not yet available."""
        ...

    def list_events(self, incident_id: UUID) -> list[IncidentEvent]:
        """Return recorded events for an incident in chronological order."""
        ...

    def is_ready(self) -> bool:
        """Return True when the backing store can serve requests."""
        ...


class InMemoryIncidentStore:
    """Thread-safe in-memory incident store for the initial vertical slice and tests."""

    def __init__(self, *, ready: bool = True) -> None:
        self._lock = RLock()
        self._ready = ready
        self._incidents: dict[UUID, IncidentDetail] = {}
        self._idempotency: dict[str, tuple[str, UUID]] = {}
        self._events: dict[UUID, list[IncidentEvent]] = {}

    def set_ready(self, ready: bool) -> None:
        """Toggle store readiness for health/readiness testing."""
        with self._lock:
            self._ready = ready

    def is_ready(self) -> bool:
        with self._lock:
            return self._ready

    def create_incident(self, alert: Alert, idempotency_key: str) -> tuple[IncidentDetail, bool]:
        fingerprint = _alert_fingerprint(alert)
        with self._lock:
            existing = self._idempotency.get(idempotency_key)
            if existing is not None:
                existing_fingerprint, existing_id = existing
                if existing_fingerprint != fingerprint:
                    raise IdempotencyConflictError(
                        "Idempotency-Key was already used with a different alert payload."
                    )
                return self._incidents[existing_id], False

            now = datetime.now(UTC)
            incident_id = uuid4()
            detail = IncidentDetail(
                incident_id=incident_id,
                status=IncidentStatus.RECEIVED,
                alert=alert,
                created_at=now,
            )
            self._incidents[incident_id] = detail
            self._idempotency[idempotency_key] = (fingerprint, incident_id)
            self._events[incident_id] = [
                IncidentEvent(
                    id=uuid4(),
                    incident_id=incident_id,
                    event_type="incident.received",
                    payload={
                        "pipeline": alert.pipeline,
                        "run_id": alert.run_id,
                    },
                    created_at=now,
                )
            ]
            return detail, True

    def get_incident(self, incident_id: UUID) -> IncidentDetail | None:
        with self._lock:
            return self._incidents.get(incident_id)

    def get_report(self, incident_id: UUID) -> IncidentReport | None:
        with self._lock:
            detail = self._incidents.get(incident_id)
            if detail is None:
                return None
            return detail.report

    def list_events(self, incident_id: UUID) -> list[IncidentEvent]:
        with self._lock:
            return list(self._events.get(incident_id, []))

    def save_report(
        self,
        incident_id: UUID,
        report: IncidentReport,
        status: IncidentStatus = IncidentStatus.REPORTED,
    ) -> IncidentDetail:
        """Attach a generated report and update incident status."""
        with self._lock:
            detail = self._incidents.get(incident_id)
            if detail is None:
                raise IncidentNotFoundError(f"Incident {incident_id} not found.")
            updated = detail.model_copy(
                update={
                    "status": status,
                    "degraded": report.degraded,
                    "report": report,
                }
            )
            self._incidents[incident_id] = updated
            self._events[incident_id].append(
                IncidentEvent(
                    id=uuid4(),
                    incident_id=incident_id,
                    event_type="incident.reported",
                    payload={
                        "root_cause": report.root_cause.value,
                        "degraded": report.degraded,
                    },
                    created_at=datetime.now(UTC),
                )
            )
            return updated


def _alert_fingerprint(alert: Alert) -> str:
    canonical = alert.model_dump_json()
    return sha256(canonical.encode("utf-8")).hexdigest()
