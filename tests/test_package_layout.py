"""Smoke tests for the import boundaries established by the scaffold."""

import importlib

import pytest


@pytest.mark.parametrize(
    "module_name",
    [
        "etl_incident_triage.gateway",
        "etl_incident_triage.orchestrator",
        "etl_incident_triage.agents.log_analyst",
        "etl_incident_triage.agents.data_quality",
        "etl_incident_triage.mcp_tools",
        "etl_incident_triage.model_gateway",
        "etl_incident_triage.data_gen",
        "etl_incident_triage.evals",
    ],
)
def test_component_package_is_importable(module_name: str) -> None:
    assert importlib.import_module(module_name) is not None
