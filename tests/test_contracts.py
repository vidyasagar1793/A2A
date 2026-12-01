"""Contract tests that protect the public alert payload from accidental drift."""

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from etl_incident_triage.contracts import Alert, IncidentStatus, RootCause


def test_alert_accepts_a_valid_v1_payload() -> None:
    alert = Alert(
        pipeline="daily_orders",
        run_id="run-20261201-001",
        error_summary="Column customer_tier is missing",
        occurred_at=datetime(2026, 12, 1, 9, 30, tzinfo=UTC),
    )

    assert alert.pipeline == "daily_orders"
    assert alert.schema_version == "v1"


@pytest.mark.parametrize("field", ["pipeline", "run_id", "error_summary"])
def test_alert_rejects_blank_required_text(field: str) -> None:
    payload = {
        "pipeline": "daily_orders",
        "run_id": "run-20261201-001",
        "error_summary": "job failed",
        "occurred_at": "2026-12-01T09:30:00Z",
    }
    payload[field] = "   "

    with pytest.raises(ValidationError):
        Alert.model_validate(payload)


def test_taxonomy_and_initial_incident_state_are_fixed() -> None:
    assert RootCause.SCHEMA_DRIFT == "schema_drift"
    assert RootCause.UNKNOWN == "unknown"
    assert IncidentStatus.RECEIVED == "received"
