# ETL Incident Triage

Multi-agent triage for **synthetic** ETL incidents. The system will accept an
alert, gather findings from specialist agents, and prepare a human-approved
remediation recommendation.

The repository is intentionally starting with a small Python foundation. The
first vertical slice is a deterministic alert-to-report flow; A2A, Redis,
PostgreSQL, and model-provider integrations follow after that slice is tested.

## Prerequisites

- Python 3.11 or newer
- [uv](https://docs.astral.sh/uv/) (recommended), or pip

## Set up

```powershell
$env:UV_CACHE_DIR = "$PWD/.uv-cache"
$env:UV_PYTHON_INSTALL_DIR = "$PWD/.uv-python"
uv sync --extra dev
Copy-Item .env.example .env
uv run pytest
uv run ruff check .
uv run mypy src
```

With pip instead of uv:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
pytest
```

## Layout

```text
src/etl_incident_triage/
  contracts.py       Shared versioned API and agent payload models
  gateway/           FastAPI boundary (next implementation step)
  orchestrator/      State machine and report merging
  agents/            ADK and LangGraph specialist adapters
  mcp_tools/         Read-only synthetic log and data-quality tools
  model_gateway/     Provider, quota, retry, and response-cache boundary
  data_gen/          Synthetic fixtures and labels
  evals/             Replay and scoring harness
tests/               Fast, isolated unit and contract tests
```

See [the system design](ETL%20Incident%20Triage%20System%20Design.md) for the
target architecture and delivery sequence.
