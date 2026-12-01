"""Tests for the FastAPI gateway and in-memory incident store."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from etl_incident_triage.contracts import IncidentReport, IncidentStatus, RootCause
from etl_incident_triage.gateway import InMemoryIncidentStore, create_app


def _sample_alert_payload(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "pipeline": "daily_orders",
        "run_id": "run-20261201-001",
        "error_summary": "Column customer_tier is missing in staging_orders",
        "occurred_at": "2026-12-01T09:30:00Z",
    }
    payload.update(overrides)
    return payload


def test_submit_incident_creates_and_replays_idempotently() -> None:
    store = InMemoryIncidentStore()
    client = TestClient(create_app(store))
    payload = _sample_alert_payload()

    first = client.post(
        "/incidents",
        json=payload,
        headers={"Idempotency-Key": "alert-key-1", "X-Correlation-ID": "corr-123"},
    )
    assert first.status_code == 201
    assert first.headers["X-Correlation-ID"] == "corr-123"
    body = first.json()
    assert body["status"] == "received"
    incident_id = body["incident_id"]

    replay = client.post(
        "/incidents",
        json=payload,
        headers={"Idempotency-Key": "alert-key-1"},
    )
    assert replay.status_code == 200
    assert replay.json() == body

    detail = client.get(f"/incidents/{incident_id}")
    assert detail.status_code == 200
    assert detail.json()["alert"]["pipeline"] == "daily_orders"
    assert len(store.list_events(uuid4())) == 0
    assert len(store.list_events(UUID(incident_id))) == 1


def test_submit_incident_rejects_missing_or_conflicting_idempotency_key() -> None:
    client = TestClient(create_app(InMemoryIncidentStore()))

    missing = client.post("/incidents", json=_sample_alert_payload())
    assert missing.status_code == 400
    assert missing.json()["code"] == "missing_idempotency_key"
    assert missing.json()["correlation_id"]

    first = client.post(
        "/incidents",
        json=_sample_alert_payload(),
        headers={"Idempotency-Key": "shared-key"},
    )
    assert first.status_code == 201

    conflict = client.post(
        "/incidents",
        json=_sample_alert_payload(run_id="run-20261201-002"),
        headers={"Idempotency-Key": "shared-key"},
    )
    assert conflict.status_code == 409
    assert conflict.json()["code"] == "idempotency_conflict"


def test_get_incident_and_report_lifecycle() -> None:
    store = InMemoryIncidentStore()
    client = TestClient(create_app(store))

    unknown_id = uuid4()
    missing_detail = client.get(f"/incidents/{unknown_id}")
    assert missing_detail.status_code == 404
    assert missing_detail.json()["code"] == "incident_not_found"

    created = client.post(
        "/incidents",
        json=_sample_alert_payload(),
        headers={"Idempotency-Key": "report-key-1"},
    )
    incident_id = created.json()["incident_id"]

    not_ready = client.get(f"/incidents/{incident_id}/report")
    assert not_ready.status_code == 409
    assert not_ready.json()["code"] == "report_not_ready"

    parsed_id = UUID(incident_id)
    report = IncidentReport(
        incident_id=parsed_id,
        root_cause=RootCause.SCHEMA_DRIFT,
        confidence=0.92,
        evidence=["Missing column customer_tier"],
        anomalies=["staging_orders schema mismatch"],
        suggested_fix="Add customer_tier column or update downstream projection.",
        degraded=True,
        agent_versions={"log_analyst": "stub-v1"},
        prompt_versions={},
        created_at=datetime(2026, 12, 1, 9, 31, tzinfo=UTC),
    )
    store.save_report(parsed_id, report, status=IncidentStatus.REPORTED)

    fetched_report = client.get(f"/incidents/{incident_id}/report")
    assert fetched_report.status_code == 200
    assert fetched_report.json()["root_cause"] == "schema_drift"
    assert fetched_report.json()["degraded"] is True

    fetched_detail = client.get(f"/incidents/{incident_id}")
    assert fetched_detail.status_code == 200
    assert fetched_detail.json()["status"] == "reported"


def test_health_and_readiness_endpoints() -> None:
    store = InMemoryIncidentStore(ready=True)
    client = TestClient(create_app(store))

    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"

    ready = client.get("/ready")
    assert ready.status_code == 200
    assert ready.json()["checks"]["store"] == "ok"

    store.set_ready(False)
    not_ready = client.get("/ready")
    assert not_ready.status_code == 503
    assert not_ready.json()["status"] == "unavailable"
