# ETL Incident Triage: System Design

Multi-agent incident triage over the A2A protocol. Draft v1. Stack: A2A SDK, ADK, LangGraph, Gemini free tier, PostgreSQL, Redis, Docker Compose. All components are free and open source.

## 1. Overview

The system receives alerts about failed ETL pipeline runs, delegates diagnosis to specialist agents over A2A, merges their findings into an incident report, and gates any remediation behind human approval. It runs on synthetic data only, so it carries no real-data risk.

**Goals**

- Demonstrate A2A as the integration backbone between independently built agents (ADK and LangGraph).
- Diagnose injected ETL failures with measurable accuracy against ground-truth labels.
- Show production habits: durable state, retries, idempotency, tracing, auth, CI evaluation gates.
- Stay within free-tier model quota and zero infrastructure cost.

**Non-goals**

- No real production pipelines or real data.
- No autonomous remediation. Every action is simulated and human-approved.
- No multi-tenant SaaS features, billing, or horizontal autoscaling.

## 2. Requirements and constraints

**Functional**

- F1: Accept an alert (pipeline name, run ID, error summary, timestamp) and return an incident ID.
- F2: Classify the root cause into a fixed taxonomy: schema drift, late or missing file, duplicate keys, type mismatch, source outage, unknown.
- F3: Run data-quality checks on affected tables and report anomalies.
- F4: Merge both findings into a report with root cause, evidence, confidence and suggested fix.
- F5: Require human approval before any simulated remediation, and record it in an audit log.
- F6: Expose status and report retrieval by incident ID, with progress streaming.

**Non-functional**

- Quota: average of 2 to 4 model calls per incident; hard daily budget enforced in code.
- Reliability: no incident lost on restart; retries are safe (idempotent); degraded mode when the model is unavailable.
- Latency target: p95 under 60 seconds from alert to report in normal mode (relaxed when rate-limited).
- Security: authenticated service-to-service calls, least-privilege data access, untrusted-input handling for logs.
- Observability: every incident traceable end to end across services.

**Constraints**

- No Claude models; no local models; Gemini free tier is the only LLM, behind a swappable wrapper.

## 3. Architecture

### 3.1 Component map

```
Alert source / curl
       |
   [Gateway]  auth, rate limit, idempotency, REST + SSE
       |
   [Postgres] <----> [Orchestrator] <----> [Redis: queue, cache, token bucket]
                         |   \
              A2A tasks  |    \  A2A tasks
                         v     v
               [Log Analyst]   [Data Quality]
                (ADK)           (LangGraph)
                   |               |
               [MCP logs]      [MCP db-checks]
                   \               /
                    [Model gateway -> Gemini API]

Cross-cutting: OpenTelemetry -> Jaeger; metrics -> Prometheus -> Grafana
```

### 3.2 Components

| Component | Responsibility | Tech | State |
| --- | --- | --- | --- |
| Gateway | Public API, auth, rate limits, idempotency keys, SSE progress | FastAPI + Uvicorn | Stateless |
| Orchestrator | Triage rules, agent discovery, delegation, merge, report, state machine | Python, A2A SDK client | Postgres |
| Worker | Consumes queue, drives orchestrator steps | Python, Redis streams | Redis, Postgres |
| Log Analyst | Root-cause classification from trimmed logs | ADK, A2A server | Stateless |
| Data Quality | Table checks vs last good run | LangGraph, A2A server | Stateless |
| MCP logs server | Returns trimmed, sanitized log excerpts for a run | MCP server | Read-only |
| MCP db-checks server | Executes whitelisted read-only checks | MCP server | Read-only DB role |
| Model gateway | Single entry point to Gemini: caching, limits, retries, fallback | Python library or tiny service | Redis |
| Approval service | Issues and verifies approvals, writes audit log | Part of orchestrator | Postgres |
| Observability stack | Traces, metrics, dashboards | OTel Collector, Jaeger, Prometheus, Grafana | Volumes |

### 3.3 Key technology decisions

- **A2A between agents:** the point of the project. Each specialist is a separate service discovered through its Agent Card, so the frameworks stay swappable.
- **Two frameworks on purpose:** ADK and LangGraph give a real interoperability test and a comparison for the write-up.
- **Rule-based orchestration:** routing and merging are deterministic code, which saves quota and makes behavior testable.
- **Postgres over SQLite:** durable task and audit state, concurrent access, migrations with Alembic.
- **Redis:** cache, queue and rate limiting in one free component.
- **One model wrapper:** the only code that talks to Gemini, so a provider change touches one module.

## 4. Request lifecycle

1. Alert arrives at the gateway. The gateway authenticates it, enforces the rate limit, and requires an idempotency key. A repeated key returns the existing incident.
2. The incident is stored as `received` and a message is pushed to the Redis stream.
3. A worker picks it up. The orchestrator applies rules: parse the error signature, assign severity, check the diagnosis cache by signature. A cache hit skips to step 7.
4. The orchestrator fetches (or reuses cached) Agent Cards, confirms required skills exist, and attaches credentials.
5. It sends A2A tasks to both specialists in parallel and streams their state updates into the event log.
6. Each specialist calls its MCP tool, then the model gateway with a fixed output schema, validates the result, and returns it as a task artifact.
7. The orchestrator merges findings, computes confidence, and builds the report from a template. At most one extra model call polishes wording.
8. If a remediation is suggested, the incident moves to `awaiting_approval`. A reviewer approves or rejects through the API.
9. On approval the simulated action runs; everything is written to the audit log; the incident is `closed`.

**Incident state machine**

| State | Meaning | Next states |
| --- | --- | --- |
| received | Stored and queued | triaged |
| triaged | Rules applied, cache checked | delegated, reported (cache hit) |
| delegated | A2A tasks running | merging, needs\_review, degraded\_reported |
| merging | Findings being combined | reported, needs\_review |
| reported | Report available | awaiting\_approval, closed |
| awaiting\_approval | Waiting for a human | actioned, closed (rejected) |
| actioned | Simulated remediation executed | closed |
| needs\_review | Low confidence or agent disagreement | closed (manual) |
| dead\_letter | Repeated failure | manual inspection |

A `degraded` flag is set on any report produced without a model call.

## 5. Component design

### 5.1 Gateway

- Validates payloads with schemas; rejects oversized error summaries.
- Verifies bearer tokens; issues per-client rate limits using the Redis token bucket.
- Stores nothing itself beyond the idempotency lookup in Postgres.
- Exposes Server-Sent Events for incident progress, backed by the incident event log.

### 5.2 Orchestrator

- Pure Python state machine; each transition is a database transaction that also appends an event row.
- Steps are idempotent: re-running a step after a crash never duplicates work, because each step checks the recorded state first.
- Agent registry: fetches Agent Cards on startup and on a timer, caches them, tracks health per agent.
- Merge logic: if both agents agree on cause category, confidence is the weighted combination; if they conflict or either is below threshold, the incident goes to `needs_review`.
- Report template: root cause, evidence list, anomalies, suggested fix, confidence, degraded flag, versions of agents and prompts used.

### 5.3 Log Analyst (ADK)

- Single skill: classify\_failure.
- Flow: call MCP logs tool for trimmed excerpts, call model gateway with the taxonomy and a strict output schema, validate, return.
- Output fields: category, confidence, evidence (line references and short text), summary.
- Step cap and timeout enforced so a stuck loop cannot burn quota.

### 5.4 Data Quality agent (LangGraph)

- Single skill: check\_affected\_tables.
- Graph nodes: identify tables from run metadata, run whitelisted checks via MCP, compare to baseline, ask the model only to summarize and rank anomalies.
- Output fields: list of checks (name, table, status, observed, baseline, severity), anomalies, summary.
- Most of the work is deterministic SQL; the model call is small by design.

### 5.5 MCP tool servers

- **logs:** returns at most N lines around the failure, with secrets and long lines stripped. Tool inputs are validated (run ID format only).
- **db-checks:** exposes named checks (row\_count\_delta, null\_rate, schema\_diff, duplicate\_keys), never free-form SQL. Uses a read-only database role.

### 5.6 Model gateway

- Responsibilities: global and per-agent token bucket, daily budget, response cache keyed by hash of prompt plus model plus schema version, retry with jittered backoff on 429 and 5xx, timeouts, optional fallback provider, usage metrics.
- Structured output: requests JSON, validates against a schema, retries once on validation failure, otherwise returns a typed failure.
- Returns a distinct error type for quota exhausted so callers can degrade instead of failing.

### 5.7 Approval service

- Creates an approval row with a one-time token and expiry when a remediation is proposed.
- Approve and reject endpoints verify identity and token, then write the decision and an audit entry in the same transaction.
- Remediations are simulated actions only (for example, mark a file quarantined in a table).

## 6. A2A interaction design

**Discovery:** fetch each agent's Agent Card from the well-known path. Verify protocol version, required skill IDs, streaming support and security scheme. Mark the agent unavailable if any check fails.

**Task lifecycle:** the orchestrator sends a message to start a task and follows its state through submitted, working, completed or failed. Streaming is used so progress lands in the event log. Method names and card fields vary by spec version, so the integration code is isolated in one adapter module and tested against the SDK version pinned in the lockfile.

**Payload contracts (JSON, versioned)**

- Request to Log Analyst: incident\_id, run\_id, pipeline, error\_summary, schema\_version.
- Response from Log Analyst: category, confidence, evidence list, summary, agent\_version, prompt\_version.
- Request to Data Quality: incident\_id, run\_id, pipeline, tables hint (optional).
- Response from Data Quality: checks list, anomalies, summary, agent\_version.

**Error mapping**

- Task failed or timeout: circuit breaker counts it; orchestrator proceeds with the other agent's result if possible and flags the report as partial.
- Auth failure: surfaced as a configuration alert, never retried blindly.
- Schema validation failure on a response: treated as a failed task and logged with the raw payload reference.

**Versioning:** each agent card carries a version. The orchestrator records the versions used in every incident so evaluation results are reproducible.

## 7. Data design

**PostgreSQL tables**

| Table | Key columns | Notes |
| --- | --- | --- |
| incidents | id, idempotency\_key (unique), pipeline, run\_id, status, severity, degraded, signature, created\_at, closed\_at | Core record |
| incident\_events | id, incident\_id, type, payload, created\_at | Append-only event log; drives SSE and replay |
| agent\_runs | id, incident\_id, agent\_name, agent\_version, a2a\_task\_id, state, started\_at, finished\_at, error | One row per delegation |
| findings | id, incident\_id, agent\_name, category, confidence, payload | Validated agent outputs |
| reports | id, incident\_id, root\_cause, confidence, body, prompt\_versions | Final report |
| approvals | id, incident\_id, action, token\_hash, status, decided\_by, expires\_at | One-time approvals |
| audit\_log | id, actor, action, subject, detail, created\_at | Write-once; no update or delete grants |
| eval\_runs | id, git\_sha, accuracy, p95\_latency, degraded\_rate, details | Evaluation history |
| dead\_letters | id, incident\_id, reason, payload | Manual inspection |

Separate synthetic data schemas hold pipeline runs, logs, and business tables for the agents to inspect, kept apart from the system schema.

**Redis keys**

- Stream for incident work and a consumer group for workers.
- Cache entries for diagnosis by error signature, and for model responses by prompt hash, each with a TTL.
- Token bucket counters per client, per agent, and a global daily model budget.
- Circuit breaker state per agent.

## 8. External API

| Method and path | Purpose |
| --- | --- |
| POST /incidents | Submit alert; requires Idempotency-Key header |
| GET /incidents/{id} | Status and summary |
| GET /incidents/{id}/events | SSE progress stream |
| GET /incidents/{id}/report | Final report |
| POST /approvals/{id}/approve | Approve proposed remediation |
| POST /approvals/{id}/reject | Reject it |
| GET /health and GET /ready | Liveness and readiness (dependencies checked) |
| GET /metrics | Prometheus metrics (internal network only) |

Errors use one consistent envelope with a machine-readable code, message and correlation ID.

## 9. LLM usage and quota strategy

- Budget assumption: 2 to 4 model calls per incident (one per specialist, optional one for report wording). Exact free-tier limits are read from the provider dashboard and set through environment variables, never hard-coded.
- Deterministic first: rules handle routing, severity, merging and report structure.
- Small prompts: MCP tools pre-trim logs and check results before the model sees them.
- Smaller model for specialists; the stronger model only where classification quality needs it.
- Cache by prompt hash and by error signature; development runs replay cached responses.
- Hard daily budget in the model gateway. When exhausted, new incidents are processed rules-only and marked degraded.
- Step caps on every agent loop.
- Because free tiers can change or disappear, the wrapper supports an alternative provider by configuration.

## 10. Reliability and failure handling

| Failure | Detection | Response |
| --- | --- | --- |
| Model rate limit (429) | Model gateway | Backoff retry, then rules-only degraded report |
| Model returns invalid JSON | Schema validation | One retry, then typed failure to the agent |
| Agent unreachable or slow | Timeout, circuit breaker | Use the other agent's result, flag partial, or needs\_review |
| Agent disagreement | Merge logic | needs\_review with both findings attached |
| Worker crash mid-incident | Redis pending list, state in Postgres | Another worker resumes from recorded state |
| Duplicate alert | Idempotency key | Return existing incident |
| Repeated failure | Retry counter | dead\_letter table plus alert |
| Postgres or Redis down | Readiness checks | Gateway returns 503; no silent data loss |

Principles: timeouts on every network call, bounded retries with jitter, idempotent steps, state persisted before side effects, and degraded output preferred over no output.

## 11. Security

- **Authentication:** bearer tokens (JWT) on gateway and between services; Agent Cards declare the scheme, and each server enforces it in middleware.
- **Authorization:** separate roles for submitter, reviewer and admin; only reviewers can approve.
- **Untrusted input:** log text and error messages are treated as data, never as instructions. Prompts keep them in a clearly delimited block, outputs are schema-validated, and agents have no tools that can act on instructions found in logs.
- **Least privilege:** the db-checks tool uses a read-only role and named checks only; the logs tool cannot read outside the synthetic data directory.
- **Secrets:** API keys and signing keys come from environment secrets and CI secrets, never committed; a pre-commit secret scan runs locally and in CI.
- **Audit:** every approval and action is written to an append-only table, with database grants that forbid update and delete.
- **Network:** services talk over an internal Compose network; only the gateway is published to the host. TLS is added at the gateway if the project is ever exposed publicly.
- **Data:** synthetic only. No real credentials or personal data in fixtures.

## 12. Observability

- **Tracing:** OpenTelemetry in every service; the incident ID and A2A task ID are span attributes, and trace context is propagated across A2A calls.
- **Metrics:** incidents per minute, time to report, state durations, model calls and tokens per incident, cache hit rate, degraded rate, agent error rate, circuit breaker state, quota remaining.
- **Logs:** structured JSON with correlation IDs; log volume kept low to save disk.
- **Dashboards:** pipeline health, agent latency and errors, model quota usage, evaluation accuracy over time.
- **Alerts (local rules):** degraded rate above threshold, agent unavailable, dead letters growing, daily model budget nearly spent.
- **Optional:** self-hosted Langfuse for prompt-level inspection if the machine has spare memory.

## 13. Testing and evaluation

- **Unit tests:** triage rules, merge logic, schema validators, model gateway behavior, state machine transitions.
- **Contract tests:** each Agent Card validates against the SDK model; expected skills exist; declared auth matches enforcement.
- **Integration tests:** full Compose stack with recorded model responses, so CI uses no quota.
- **Failure injection:** kill an agent, force 429s, corrupt a response, restart a worker mid-incident; verify degraded or recovered outcomes.
- **Evaluation harness:** replay the labeled synthetic incidents and score top-1 root-cause accuracy, confidence calibration, p95 latency, degraded rate and model calls per incident. CI fails if accuracy drops below the agreed threshold.
- **Security tests:** logs containing instruction-like text must not change agent behavior; invalid tokens are rejected.
- **Synthetic data generator:** produces runs, logs and tables with injected failures of each category, including ambiguous cases and noisy logs, each with a ground-truth label.

## 14. Deployment, CI/CD and repo layout

**Compose services:** gateway, orchestrator, worker, log-analyst, data-quality, mcp-logs, mcp-db, postgres, redis, otel-collector, jaeger, prometheus, grafana (Langfuse optional).

**CI on each pull request (GitHub Actions):** lint and type check (ruff, mypy), unit and contract tests, integration tests with recorded responses, evaluation replay with accuracy gate, image build, Compose smoke test.

**Release:** merge to main builds versioned images. A small nightly job runs a live evaluation sized to the free quota.

**Repo layout**

```
/gateway        API, auth, rate limits, SSE
/orchestrator   state machine, registry, merge, report, approvals
/agents/log_analyst    (ADK)
/agents/data_quality   (LangGraph)
/mcp_tools      logs and db-check servers
/model_gateway  Gemini wrapper, cache, limits
/data_gen       synthetic failures and labels
/evals          replay and scoring
/infra          compose, dashboards, alert rules
/docs           architecture, decisions, runbook
```

## 15. Risks, open questions and roadmap

**Risks**

- Free-tier quota or model availability changes. Mitigation: wrapper, caching, degraded mode, provider fallback.
- A2A SDK and spec are evolving. Mitigation: isolate the A2A adapter, pin versions, contract tests.
- Two frameworks increase maintenance effort. Mitigation: keep agents small and the contracts strict.
- Diagnosis quality on noisy logs may be limited. Mitigation: evaluation set with hard cases, and needs\_review as a safe outcome.

**Open questions**

- Which exact Gemini model for each agent, once current free-tier limits are confirmed?
- Whether to add a third agent (notifications) or keep two for quota reasons.
- Whether a simple review UI is worth building or approvals stay API-only.

**Future extensions:** third agent for notifications, real Airflow or dbt log samples that contain no sensitive data, and a small review dashboard.
