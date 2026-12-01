"""Versioned data contracts shared by the gateway and specialist agents."""

from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class RootCause(StrEnum):
    """Fixed root-cause taxonomy used for evaluation and reporting."""

    SCHEMA_DRIFT = "schema_drift"
    LATE_OR_MISSING_FILE = "late_or_missing_file"
    DUPLICATE_KEYS = "duplicate_keys"
    TYPE_MISMATCH = "type_mismatch"
    SOURCE_OUTAGE = "source_outage"
    UNKNOWN = "unknown"


class IncidentStatus(StrEnum):
    """Allowed lifecycle states for an incident."""

    RECEIVED = "received"
    TRIAGED = "triaged"
    DELEGATED = "delegated"
    MERGING = "merging"
    REPORTED = "reported"
    AWAITING_APPROVAL = "awaiting_approval"
    ACTIONED = "actioned"
    CLOSED = "closed"
    NEEDS_REVIEW = "needs_review"
    DEAD_LETTER = "dead_letter"


class Alert(BaseModel):
    """Validated input accepted when an ETL failure is reported."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    pipeline: str = Field(min_length=1, max_length=128)
    run_id: str = Field(min_length=1, max_length=128)
    error_summary: str = Field(min_length=1, max_length=4_000)
    occurred_at: datetime
    schema_version: str = "v1"

    @field_validator("pipeline", "run_id")
    @classmethod
    def must_not_be_blank(cls, value: str) -> str:
        if not value:
            raise ValueError("must not be blank")
        return value


class IncidentCreated(BaseModel):
    """Stable response returned after an alert is durably accepted."""

    incident_id: UUID
    status: IncidentStatus = IncidentStatus.RECEIVED


class IncidentEvent(BaseModel):
    """Append-only event emitted as an incident moves through triage."""

    id: UUID
    incident_id: UUID
    event_type: str = Field(min_length=1, max_length=64)
    payload: dict[str, object] = Field(default_factory=dict)
    created_at: datetime


class IncidentReport(BaseModel):
    """Final merged diagnosis produced for an incident."""

    incident_id: UUID
    root_cause: RootCause
    confidence: float = Field(ge=0.0, le=1.0)
    evidence: list[str] = Field(default_factory=list)
    anomalies: list[str] = Field(default_factory=list)
    suggested_fix: str
    degraded: bool = False
    agent_versions: dict[str, str] = Field(default_factory=dict)
    prompt_versions: dict[str, str] = Field(default_factory=dict)
    created_at: datetime


class IncidentDetail(BaseModel):
    """Current state and optional report for a single incident."""

    incident_id: UUID
    status: IncidentStatus
    alert: Alert
    degraded: bool = False
    severity: str | None = None
    created_at: datetime
    closed_at: datetime | None = None
    report: IncidentReport | None = None


class HealthStatus(BaseModel):
    """Liveness or readiness check payload."""

    status: str
    checks: dict[str, str] = Field(default_factory=dict)


class ErrorEnvelope(BaseModel):
    """Consistent machine-readable error payload returned by the gateway."""

    code: str
    message: str
    correlation_id: str
