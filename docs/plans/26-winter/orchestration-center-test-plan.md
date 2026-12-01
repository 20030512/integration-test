# Orchestration Center Test Plan (Sandbox Verification and Execution Observability)

> Version: v0.7 | Date: 2026-12-01 | Author: Orchestration Center WG test owner | Review status: Pending review
> Related feature proposals: [integration-test#11](https://github.com/project-openan/integration-test/issues/11) (sandbox verification, upstream [orchestration-center#76](https://github.com/project-openan/orchestration-center/issues/76)); [orchestration-center#208](https://github.com/project-openan/orchestration-center/issues/208) (execution observation and center-to-host dispatch, design notes `docs/design/host-center-boundary.md`, `docs/design/execution-observation.md`) | Version milestone: `26-winter`
> Archive path: `docs/plans/26-winter/`

## Revision history

| Version | Date | Author | Change |
|------|------|------|------|
| v0.3 | 2026-11-19 | Integration Testing WG | Previous baseline: sandbox-verification scope, 14 `sandbox-verify` cases, sandbox report contract |
| v0.4 | 2026-12-01 | Integration Testing WG | Refreshed against `orchestration-center` main `e8d1b6fcf6` (2026-11-30): new precondition-3 session-cookie wording; 14 -> 25 cases (+11: execution observation/replay, PSOP revision pinning, center-to-host dispatch proof, BPMN 2.0 export, solution packages, SPG role catalog, workflow pagination, role sandbox rejection); #74-closed correction; environment, fixtures, gates and risks refreshed |
| v0.5 | 2026-12-01 | Integration Testing WG | Add production generation, template import and save, search, role confirmation and reporting-scope cases on `d78337da` (25 → 31), and map the 14 merged Sandbox tests |
| v0.6 | 2026-12-01 | Integration Testing WG | Add backend, deployment and feature configuration profiles (31 → 41 FIT cases) |
| v0.7 | 2026-12-01 | Integration Testing WG | Trace mounted internal and external routes; add five channel FIT cases (41 → 46) |

---

## 1. Overview

### 1.1 Purpose

Verify that `orchestration-center` delivers the 26-winter capabilities covered by this plan, and that it meets the Feature Integration Test (FIT) entry and exit quality requirements:

- **Sandbox-level verification with a generated stub default agent** (topic `sandbox-verify`, issue #11, upstream #76): before real execution, a dry-run validates PSOP structure integrity, step reachability, context passing and exception paths, using stub agents generated from the registered AgentCards instead of contacting real agents. The first 14 Sandbox cases have merged automation, including both Sandbox P0 cases.
- **Execution observation, replay and center-to-host dispatch** (upstream #208): the Host Agent reports CloudEvents batches to the center, the merged execution records expose one run view, the timeline view and the SSE stream replay the reported events (including cursor resumption), PSOP revisions are frozen and queryable, and center-to-host dispatch carries a signed execution id bound to the PSOP-declared `workflow_host`.
- **Management-plane APIs delivered since the 2026-11-19 baseline**: BPMN 2.0 export, solution packages, the SPG role catalog read path and stable `GET /workflows` pagination. The production path also covers PSOP generation, template import and save, ranked retrieval, and role preview and confirmation.

### 1.2 Scope

**In scope** (aligned with the integration testing boundaries in Framework §5.2):

- Cross-module calls between `orchestration-center` and `registry-center` (AgentCard registration, listing and resolution)
- The sandbox dry-run lifecycle over the internal API: start, poll, read report and events, delete, plus the Stub Template contract
- Business-level negatives of the dry run: structurally invalid PSOP (cycle), unreachable/isolated step (warning level), unregistered task agent, stub error scenario, invalid template payload
- The empty-registry contract on both sides of the boundary: the AgentCard listing answers an empty collection, and the dry run rejects the run deterministically when no card exists
- The remaining stub scenarios (`delay`, `negotiation`) and the stub-template specificity rule when several templates match the same subtask
- Formal workflow authoring and execution: generation from intent, preflow or SPG PDF, template import as an editable draft followed by explicit save, ranked retrieval, declared-host dispatch and role preview/confirmation
- Storage parity on file, PostgreSQL and MySQL, SQL replica behavior, and supported configuration profiles in §6.5
- **Added in this refresh** (upstream main `e8d1b6fcf6`, 2026-11-30):
  - Execution observation and replay: Host Agent CloudEvents batch reporting, merged execution records (list/detail), timeline projection, and SSE stream resumption (`after_cursor` / `Last-Event-ID`, terminal `204` + `X-Execution-Stream-State: complete`), plus the deterministic rejection of an unpublished `psop_revision`
  - Immutable PSOP revisions: `GET /api/v1/orchestrate/psop/{psop_id}?revision=` returns a frozen definition, an unknown revision is rejected and an unqualified read returns the current revision
  - Center-to-host dispatch proof: signed `execution_id` claim on the Host Agent, replay rejection, credential-less snapshot rejection, and PSOP-declared `workflow_host` routing including the host-mismatch refusal
  - BPMN 2.0 export on both the internal and the external route (XML structure, DI diagram, attachment headers, unknown-id 404)
  - Solution-package management (list/detail/delete over the 19 bundled SPG packages)
  - The SPG 76-role catalog read path, plus the two role-execution guard rails this FIT table keeps: the catalog read and the sandbox `ROLE_SANDBOX_NOT_SUPPORTED` rejection
  - `GET /workflows` pagination stability (`offset` / `limit` / `pagination.has_more`)

**Out of scope**:

- Combinatorial role selection across authorization scopes and binding groups remains tracked by [integration-test#10](https://github.com/project-openan/integration-test/issues/10). The basic preview, stale confirmation and fresh execution path is covered here.
- Module-internal unit tests of the `orchestration-center` repository (for example `tests/test_sandbox_validator.py`)
- Frontend rendering of the workflow designer graph (frontend manual/UI automation)
- Performance, stress, long-duration stability, fault-injection, security and compatibility probes - these belong to the DFX plans (Framework §10); only functional correctness is asserted here
- Real business output of domain agents (LLM-generated content is never asserted; only status, event and structural fields)
- DAG-traversal and per-subtask dispatch internals owned by the workflow engine SDK (the `workflow-engine-sdk` feature, issue #13)

### 1.3 References

| Document | Link/Path |
|------|----------|
| OpenAN Integration Testing Process and Framework | `docs/OpenAN Integration Testing Process and Framework.md` (§4.2, §5.2, §6, §7, §8) |
| OpenAN Test Checklist | `docs/openan-test-checklist.md` |
| Feature requirement | integration-test#11; upstream [orchestration-center#76](https://github.com/project-openan/orchestration-center/issues/76) |
| Orchestration Center API surface | `orchestrate/server/frontend_support_server.py` (internal `/rest/v1/orchestrate/*`), `orchestrate/server/external_api.py` (external `/api/v1/*`), `orchestrate/server/sandbox_api.py` (sandbox routes) |
| Orchestration Center design notes | `orchestration-center/AGENTS.md`, `orchestration-center/README.md` |
| PSOP data model | `orchestrate/core/model/psop.py` |
| Execution observation design notes | `orchestration-center/docs/design/execution-observation.md`, `docs/design/host-center-boundary.md`, `docs/design/psop-execution-reporting.md` |
| Management-plane requirement traceability | upstream #208 (observation/dispatch); PR #210 (BPMN export), PR #213-#214 (SPG role catalog), PR #215 (solution packages), PR #223 (exact-search execution driver behind the pagination work) |
| Case table (this milestone) | `docs/plans/26-winter/testcases-orchestration-center.csv` |
| Tracking issue | [integration-test#11](https://github.com/project-openan/integration-test/issues/11) |

---

## 2. Objects Under Test

| Component | Repository | Version/Build | Test Layer | Notes |
|------|------|----------|----------|------|
| Orchestration Center | `orchestration-center` | `<tag/commit>` | FIT (module under test) | PSOP storage and retrieval, A2A-T dispatch channel, SSE event relay, execution observation store (merged records + reported events + revisions), BPMN export, solution packages, role catalog, sandbox verification service |
| Registry Center | `registry-center` | `<tag/image digest>` | FIT (dependency) | AgentCard registration and listing; the source of the AgentCards the sandbox resolves |
| Host Agent (`host_agent` package, `mockagent` sample) | `orchestration-center` (`host_agent/*`) plus `openan-demo` `mockagent` | `<tag/commit>` | FIT (dependency) | Receives the center dispatch, verifies the dispatch proof, executes the PSOP and reports CloudEvents batches; its report is the input of the execution-observation cases. Domain agent endpoints are never started for the sandbox cases |
| Workflow Engine SDK | `workflow-engine-sdk-python` (`workflow_engine` package, distribution `workflow_exec_engine 0.1.2`) | `<version>` | Execution engine reached through the Host Agent | Owns DAG traversal and per-subtask dispatch; emits `task_request`/`task_status_changed` events carrying `data.agent`; 0.1.2 adds `ExecutionReporter` (CloudEvents batch reporting) and `load_psop(..., revision=)` |
| Portal / workflow designer | `openan-portal`, `workflow-designer` | `<tag>` | Out of scope | Not exercised by these cases |

---

## 3. Test Strategy

### 3.1 Test Layers

| Layer | Executor | Scope |
|------|--------|------|
| FIT | Orchestration Center WG | Integration correctness of the sandbox dry run, the host-reported execution path and the management-plane APIs against a real Registry Center and a real Host Agent |
| DFX | Integration Testing WG | Logs/metrics/self-healing/performance/security probes of the same feature (not in this plan) |
| SIT | Integration Testing WG | Release-level combinations (for example the SPN complaint closed loop) that reuse these primitives |

### 3.2 Test Types

Aligned with Framework §10; applicable to this feature:

- [x] Functional testing (dry-run report content, context passing, template contract, PSOP round-trip, execution observation and replay, PSOP revision pinning, dispatch proof, BPMN export structure, solution packages, role catalog, pagination)
- [x] Exception testing (business negatives: invalid structure, unreachable/isolated step warning, unregistered agent, stub error scenario, skill mismatch, invalid template payload, empty registry, unpublished `psop_revision`, replayed/credential-less dispatch, unknown BPMN id, role-bound sandbox rejection)
- [ ] Performance testing / [ ] Stress testing / [ ] Long-duration stability / [ ] Reliability-fault injection
- [ ] Security testing / [ ] Compatibility testing / [ ] Deployment mode testing

### 3.3 Test Method

- Real-environment execution: `orchestration-center` and `registry-center` are deployed (K8s workload cluster or compose stack); only the LLM is externalized. No service is mocked at the integration layer.
- Sandbox cases use the dry-run service, which generates stub responses in-process (`StubAgentRuntime`) from the registered AgentCards; domain agent endpoints are deliberately **not** started, which proves that no real agent is contacted.
- Assertions are deterministic and never touch agent-generated text.
- Execution-observation and dispatch-proof cases run against a real Host Agent process in the same cluster (started from the `orchestration-center` repository); only its reported records, claim outcomes and the projected event timeline are asserted, never LLM output.
- Cleanup is mandatory and is the last step of every case: delete PSOP workflows, execution records, reported executions, sandbox verifications, saved stub templates, disposable solution packages and test AgentCards; every cleanup step has its own assertion (re-query returns 404 / template count 0 / AgentCard re-query returns 200 with an empty list / package count back to the bundled 19).
- Prohibitions: no `sleep`-based synchronisation (poll the verification/execution resource with framework wait/retry); no shared mutable state between cases; no assertion-free steps.

### 3.4 Automation Strategy

- The table contains 46 designed cases. Sandbox cases 001–014 are mapped to their merged pytest functions in `e2e/orchestration-center/test_sandbox_verify.py`. The other 32 await integration automation.
- Distribution: 46 cases, all `Automatable=Yes` (P0 = 5, P1 = 33, P2 = 8).
- `execution_strategy` layering: `smoke` for the five P0 cases (`sandbox-verify-001`, `sandbox-verify-002`, `execution-observation-001`, `workflow-generation-001`, `role-execution-001`), `full` for the other 41.
- Assertions are deterministic: HTTP status codes, envelope `code`/`status`/`data` fields, report field values (`verdict`, `mode`, `verification_scope`, `route_policy`, `execution_path`, `context_trace`, `stub_interactions`, `static_checks`), PSOP revision payloads, execution-record and timeline field values, BPMN XML structure (parsed, never compared as text), and Host Agent claim/rejection outcomes.
- Failed cases are archived as issues with the sandbox report JSON (or the SSE transcript), the request payload and backend logs attached.

---

## 4. Test Scenarios

### Core business coverage

| Business capability | Acceptance cases |
|---|---|
| Author and manage reusable PSOPs | `workflow-generation-001/002` cover intent, preflow and SPG PDF. `workflow-template-001` covers template drafts and explicit save. `psop-revision-001` locks the current and frozen revisions across edits. `workflow-query-001/002` cover list pagination, ranked search and detail readback. |
| Validate before dispatch | `sandbox-verify-001–015` cover graph validation, stub execution, context propagation and the sandbox role guard. |
| Start a real workflow with the intended host | `workflow-generation-001` exercises the formal execution API. `dispatch-proof-001/002` cover the dispatch claim and the PSOP-declared host. `role-execution-001` covers preview, stale confirmation refusal and successful dispatch with a fresh snapshot. |
| Receive and replay host execution reports | `execution-observation-001–004` cover scoped batch ingestion, deduplication, revision validation, execution records, node result projection and cursor-based replay. |


| Scenario ID | Scenario Description | Components | Priority | Notes |
|---------|---------|----------|--------|-------|
| SCN-orchestration-center-001 | Default stub dry-run of a valid PSOP produces a `pass` report with all static checks and generated stub interactions | orchestration-center, registry-center | P0 | Case `sandbox-verify-001`; the core dry-run path of issue #11 |
| SCN-orchestration-center-002 | Context passing: a SelfLoop merge step receives both parallel branch outputs, verified through `context_trace` | orchestration-center, registry-center | P0 | Case `sandbox-verify-002` |
| SCN-orchestration-center-003 | Structure integrity gate: an invalid PSOP is rejected by static validation and no stub execution happens | orchestration-center, registry-center | P1 | Case `sandbox-verify-003` |
| SCN-orchestration-center-004 | Exception paths in the dry-run: stub error scenario report, unregistered task agent, stub template override and invalid template payloads | orchestration-center, registry-center | P1-P2 | Cases `sandbox-verify-004` to `sandbox-verify-007` |
| SCN-orchestration-center-005 | Editor snapshot dry-run: an unsaved PSOP is verified without persistence and a malformed snapshot is rejected | orchestration-center, registry-center | P2 | Case `sandbox-verify-008` |
| SCN-orchestration-center-006 | Empty-registry and extended stub-scenario coverage: the empty AgentCard listing, the deterministic no-agents rejection of a dry run, an isolated-step reachability warning, the `delay` and `negotiation` stub scenarios, and stub-template specificity | orchestration-center, registry-center | P1-P2 | Cases `sandbox-verify-009` to `sandbox-verify-014` |
| SCN-orchestration-center-007 | Host-reported execution: a CloudEvents batch is merged into the execution records and projected into the timeline view | orchestration-center, host-agent, registry-center | P0 | Case `execution-observation-001`; the execution-center entry point of issue #208 |
| SCN-orchestration-center-008 | Observation negatives and replay resumption: an unpublished `psop_revision` is rejected, `after_cursor` / `Last-Event-ID` continue the replay, and a terminal stream answers `204` with the completed state | orchestration-center, host-agent, registry-center | P1-P2 | Cases `execution-observation-002` and `execution-observation-003` |
| SCN-orchestration-center-009 | Frozen PSOP revisions: an old revision returns the old definition, an unknown revision is a 404, and an unqualified read returns the current revision | orchestration-center, registry-center | P1 | Case `psop-revision-001` |
| SCN-orchestration-center-010 | Center-to-host dispatch trust: a signed dispatch is claimed once, a replay and a credential-less snapshot are rejected, and a PSOP-declared `workflow_host` controls the receiving host | orchestration-center, host-agent, registry-center | P1 | Cases `dispatch-proof-001` and `dispatch-proof-002` |
| SCN-orchestration-center-011 | BPMN 2.0 export of a branching PSOP on the internal and external routes, including the DI diagram and the unknown-id 404 | orchestration-center, registry-center | P1 | Case `bpmn-export-001` |
| SCN-orchestration-center-012 | Solution-package management over the bundled SPG packages: list, detail, delete and second-delete 404 | orchestration-center, registry-center | P2 | Case `solution-package-001` |
| SCN-orchestration-center-013 | SPG role-catalog read plus the role-bound sandbox rejection guard | orchestration-center, registry-center | P1 | Cases `role-catalog-001` and `sandbox-verify-015` |
| SCN-orchestration-center-014 | Stable `GET /workflows` pagination: two pages do not intersect, `pagination.has_more` is correct, and the boundary shrinks after a delete | orchestration-center, registry-center | P2 | Case `workflow-query-001` |

---

## 5. Test Case Design

### 5.1 Numbering Rules

- FIT cases: `[FIT-orchestration-center-{topic}-{3 digits}]`, for example `[FIT-orchestration-center-sandbox-verify-001]`
- Topics and their sequences are listed in §5.4. Each topic starts at 001.
- Test file naming (Framework §6.1): one module per topic under `e2e/orchestration-center/` - `test_sandbox_verify.py`, `test_execution_observation.py`, `test_psop_revision.py`, `test_dispatch_proof.py`, `test_bpmn_export.py`, `test_solution_package.py`, `test_role_catalog.py`, `test_workflow_query.py`; test functions named `test_action_expected_result` (for example `test_run_valid_psop_returns_pass_report`)

### 5.2 Priority Definitions

| Priority | Definition | Pass Rate Requirement |
|--------|------|-----------|
| P0 | The core execution path of the tracked feature (dry-run pass; context passing; host-reported execution visible in the execution center) | 100% (TRR entry and release gate) |
| P1 | Main functionality coverage and business negatives of the feature | 100% |
| P2 | Complex variants and payload-level negatives | >= 80% |

Case distribution and totals (must equal the CSV): **46 cases** (P0 5 / P1 33 / P2 8). Execution strategy: 5 smoke and 41 full. Case types: 31 Functional Test, 15 Exception Test.

### 5.3 Label Dimensions

Case labels record the feature, environment, actual component dependencies, priority and execution strategy. The five P0 cases run as smoke. The task-based generation, execution, dispatch and replay cases identify their protocol in the CSV.

### 5.4 Case Table

The 46 cases are carried in [testcases-orchestration-center.csv](testcases-orchestration-center.csv). The latest cases cover unified generation, template import and save, ranked search, stale role confirmation and scoped report ingestion. The CSV contains 14 merged Sandbox automation mappings. The storage and feature configuration cases use the profiles in §6.5.

| Topic | Channel under test | Cases | Count |
|------|------|------|------|
| `sandbox-verify` | `POST /rest/v1/orchestrate/sandbox/{workflow_id}/run`, `GET/DELETE /rest/v1/orchestrate/sandbox/verifications[/{id}]`, `GET .../verifications/{id}/events`, `GET/PUT /rest/v1/orchestrate/sandbox/templates/{workflow_id}`, `GET /rest/v1/registry-center/agent-cards[/{organization}/{name}]` | 001-015 | 15 |
| `execution-observation` | `POST /api/v1/execution-events` (CloudEvents batch), `GET /api/v1/executions[/{execution_id}]`, `GET /rest/v1/orchestrate/execution-records[/{execution_id}]`, `GET /api/v1/executions/{execution_id}/events`, `GET /rest/v1/orchestrate/executions/{execution_id}/events?view=timeline`, `GET /rest/v1/orchestrate/executions/{execution_id}/stream` | 001-004 | 4 |
| `psop-revision` | `GET /api/v1/orchestrate/psop/{psop_id}?revision=` | 001 | 1 |
| `dispatch-proof` | dispatch metadata `__orch_center_dispatch__` / `__orch_psop_revision__` on `GET /rest/v1/orchestrate/execute?psop_id=`, Host Agent claim/report, `PSOP.workflow_host` | 001-002 | 2 |
| `bpmn-export` | `GET /rest/v1/orchestrate/workflows/{workflow_id}/bpmn`, `GET /api/v1/orchestrate/psop/{psop_id}/bpmn` | 001 | 1 |
| `solution-package` | `GET /rest/v1/orchestrate/solution-packages[/{pdf_filename}]`, `DELETE /rest/v1/orchestrate/solution-packages/{pdf_filename}` | 001 | 1 |
| `role-catalog` | `GET /rest/v1/orchestrate/role-catalog[?catalog_version=]` | 001 | 1 |
| `workflow-query` | `GET /rest/v1/orchestrate/workflows?limit=&offset=` (`pagination{offset,limit,has_more}`) | 001-002 | 2 |
| `workflow-template` | `GET /rest/v1/orchestrate/templates`, `POST /templates/{template_id}/import` and explicit workflow save | 001 | 1 |
| `workflow-generation` | `POST /rest/v1/orchestrate/generate-psop` plus PSOP detail and formal execution by ID | 001-002 | 2 |
| `role-execution` | Role preview and confirmed SSE execution | 001 | 1 |
| `storage-backend` | Authoring, Sandbox and execution reporting across storage backends | 001–002 | 2 |
| `storage-deployment` | Backend readiness, runtime outage and cross-replica keyed execution | 001–002 | 2 |
| `feature-configuration` | Retrieval, role admission, report identity, self-registration and TLS | 001–006 | 6 |
| `api-channel` | Public authoring, execution by intent, history and authentication, plus internal registry-backed management | 001–005 | 5 |

Requirement coverage follows the CSV `Requirement Link` and source evidence in `Notes`. Issue #11 tracks this plan, upstream #208 tracks PSOP revisions and execution reporting/dispatch, and issue #10 tracks the broader role-resolution acceptance beyond the preview/confirm scenario.

#### Internal and external API coverage

This matrix follows the routers mounted by `frontend_support_server.py` at `d78337da`. The internal and external clients exercise separate HTTP contracts on the center service.

| Business path | Internal `/rest/v1/orchestrate` | External `/api/v1` | Case coverage |
|---|---|---|---|
| PSOP authoring | `/generate-psop`, `/parse-pdf`, template import, save and workflow detail | `/orchestrate/sop`, `/orchestrate/intent` and PSOP detail | `workflow-generation-001/002`, `workflow-template-001`, `api-channel-001` |
| Search, detail and export | Intent single/top-N retrieval, workflow pagination/detail, BPMN export | `/orchestrate/search`, PSOP by ID/revision and BPMN | `api-channel-002`, `workflow-query-001/002`, `psop-revision-001`, `bpmn-export-001` |
| Execution | Sandbox, declared-host execution, raw host dispatch, role preview/confirmation | Execute saved PSOP by ID or select by task and execute | `sandbox-verify-001–015`, `dispatch-proof-001/002`, `role-execution-001`, `workflow-generation-001`, `api-channel-002` |
| Reporting and records | Execution record list/detail/admin deletion, REST events and SSE replay | `POST /execution-events`, execution list/detail and REST events | `execution-observation-001–004`, `api-channel-003` |
| Access and management | Cookie login/logout/check, self-registration, AgentCards list/update/delete | Account Bearer token/logout and configured external auth profiles | `api-channel-004/005`, `feature-configuration-004/005/006` |

Compatibility authoring aliases (`/generate-from-*` and `/psops`), internal user administration/password-change routes and ancillary health probes have component-level verification or deployment checks. This matrix does not claim dedicated FIT for every alias. Cluster-specific history ownership parity is outside the SDK-observation alias case. The unmounted dedicated durable-run routes are recorded in §6.5.

### 5.5 Case Design Requirements

- Every case includes preconditions (environment/data state only, max 6 items), numbered steps whose last step is the cleanup action, `see result N` markers, and one machine-checkable expected result per marker.
- Sandbox assertions use the report contract verified in `orchestrate/sandbox/models.py` (`SandboxRunReport`) and `orchestrate/validation/sandbox_validator.py` (`SandboxCheck`, check ids `structure.*` and `agents.*`).
- Observation, dispatch, export, catalog and pagination assertions use the contracts verified in `orchestrate/server/execution_observation_api.py`, `orchestrate/persistence/execution_observation.py`, `host_agent/dispatch_proof.py`, `orchestrate/core/bpmn_converter.py`, `orchestrate/solution_package/manager.py` and `orchestrate/server/frontend_support_server.py`. BPMN and XML payloads are parsed and compared structurally; execution replay is asserted on event ids/cursors and status transitions, never on wall-clock timing.
- Cases are independent: each one creates its own PSOP, AgentCards and verifications, and deletes them in the final step. Session-level fixtures are limited to read-only configuration (base URLs, tokens).
- Except for `sandbox-verify-009` and `sandbox-verify-010`, which are the explicit empty-registry cases, the sandbox cases require a **non-empty** Registry Center: `get_agent_cards()` returns `404 "No available agents found"` when the registry lists nothing (`orchestrate/server/response_utils.py`), and the dry-run start route propagates that status. The listing itself stays a `200` with an empty `agentCards` list at the registry layer, so case `sandbox-verify-009` asserts the dependency layer and case `sandbox-verify-010` asserts the orchestration layer instead of conflating them.

---

## 6. Test Environment and Data

### 6.1 Environment Topology

| Item | Value |
|----|------|
| Test topology | Compose or workload cluster hosts the test services. Application `deployment_mode=single` or `cluster` defines the process and storage behavior independently. |
| Orchestration Center | Port 5001; use `persistence_mode=file` for existing Sandbox smoke and the selected backend for §6.5 profiles. Set `agent_registry_url` for registry-dependent cases. |
| Registry Center | `http://<host>:5000`, token-protected `/rest/v1/registry-center/*` (only `/keys` bypasses the token middleware; registration requires an administrator or vendor-agent credential) |
| Sample agents | Register a fixture Host Agent under the name declared by the PSOP SelfLoop, plus a second host for the declared-host check. Use real Task-T mock agents for formal execution and SDK report cases. |
| Sandbox storage | Operational reports and templates live under the data root in file mode or in the selected SQL document store. Bundled workflow templates are read-only assets. |
| Execution observation storage | File mode uses `execution_observation.sqlite3` under the workflow storage root. PostgreSQL and MySQL use `observation_*` tables in the selected database. |
| Bundled seed data | Solution packages `samples/solution_packages/*.json` (19 packages, imported once in file mode when `TESTING` is unset) and the SPG role catalog `etc/config/role_catalog/spg-v1.json` (76 roles / 88 skills, addressed by `role_catalog_path`) |
| Environment provider | Integration Testing WG |

### 6.2 Dependent Services

| Dependency | Configuration | Notes |
|------|---------|------|
| Registry Center | `agent_registry_url`, `agent_registry.token_env=REGISTRY_ACCESS_TOKEN` (see `etc/conf/server.conf.example`) | Required by every sandbox case (AgentCard resolution) |
| Orchestration Center auth | Admin account; `POST /rest/v1/orchestrate/auth/login` sets `Set-Cookie: session_token` (HttpOnly) and no longer returns the token in the body - the cookie value is sent as `Authorization: Bearer <value>` (`orchestrate/server/auth.py`, `orchestrate/server/frontend_support_server.py`). The middleware protects `/rest/v1/orchestrate` and `/psops`; `/api/v1/execution-events` is exempt because the Host Agent reports with its own execution token | Required by every internal-API step |
| Host Agent (reporting + dispatch proof) | `host_agent` process from the `orchestration-center` repository; `OPENAN_CENTER_EVENTS_URL`, `OPENAN_EXECUTION_HOSTS` (reporting-source allow-list), `OPENAN_EXECUTION_TOKEN`, `OPENAN_EXECUTION_SOURCE`, `OPENAN_EXECUTION_SPOOL` and `OPENAN_CENTER_DISPATCH_KEY` are available to fixtures exercising the standalone host process | The reporting smoke case uses an SDK host driver with its center credential and a deterministic remote stub. Signed-dispatch cases use the shared key. The ingest rejection fixture uses a scoped source credential |
| Workflow Engine SDK (python) | `workflow_exec_engine 0.1.2`: `ExecutionReporter` (CloudEvents batch reporting) and `load_psop(..., revision=)` | The Host Agent and the center must run the same contract version; a mixed-version cluster is rejected on purpose by `execution-observation-002` |
| Model endpoints | Deterministic chat, embed and rerank fixtures as required by the profile | Generation and retrieval cases assert graph structure, ranking and call traces. |
| Persistence backend | File, real PostgreSQL and real MySQL | Use the isolated roots and disposable SQL schemas in §6.5. |

### 6.3 Test Data

- AgentCard fixtures: sandbox agents `agent-a`/`agent-b` (Task-T, matching skills), one unregistered name `missing-agent`, and the reserved empty-registry probe identity `it-org`/`it-empty-probe` that is never registered.
- Agent processes: the `openan-demo` `mockagent` scenario package, or the in-repo samples started with `python -m samples.start_agents_server` from the `orchestration-center` repository. Only the Host Agent registration matters; the sandbox cases never start domain agent endpoints.
- PSOP fixtures: linear 2-step, parallel 2-branch plus SelfLoop merge, cyclic (invalid), missing-agent, an isolated-step fixture (`step_1` -> `endNode` plus a `step_2` with no next condition), a single-step two-subtask fixture used for template specificity, and an unsaved editor snapshot `draft-workflow-001`.
- Stub template fixtures: step-scoped (`step` + `subtask_index`), agent-scoped, invalid-field, out-of-range `delay_ms`, a five-entry specificity ladder (generic / `card_name` / `agent` / `agent`+`skill` / `step`+`subtask_index`), and 200/201 entry boundary lists. The `delay` and `negotiation` scenario cases deliberately pass no template so the generated default template (`generated-card-default`) is exercised.
- Execution-observation fixtures: a CloudEvents batch for a complete execution (`execution.started` -> step/task events -> `execution.finished`) with a published `psop_revision`; a batch whose `psop_revision` was never published; a completed run with at least six events for the `after_cursor` / `Last-Event-ID` resumption; and a terminal execution for the `204` + `X-Execution-Stream-State: complete` check.
- Dispatch fixtures: a published PSOP declaring `workflow_host=host-b`, a second PSOP declaring `workflow_host=host-a`, a captured signed dispatch payload for the replay attempt, and a credential-less PSOP snapshot for the reporting-enabled rejection.
- BPMN fixture: the expected structure of a branching PSOP (one `startEvent`, one `endEvent`, one `task` per step, one `exclusiveGateway`, one `sequenceFlow` per edge and the `BPMNShape`/`BPMNEdge` counts) compared as parsed XML, never as text.
- Catalog and package fixtures: the bundled `spg-v1.json` (76 roles / 88 skills) as the expected catalog baseline, the 19 bundled solution packages plus one disposable copy for the delete step, and a five-workflow set for the pagination case.
- All assets are generated by fixtures at runtime and deleted in the case cleanup step; no fixture is committed with real credentials.

### 6.4 Environment Variables

`OC_BASE_URL`, `REGISTRY_BASE_URL`, `OC_ACCESS_TOKEN`, `REGISTRY_ACCESS_TOKEN`, `AGENT_CARD_ORG`, `HOST_AGENT_NAME`, `A2AT_LLM_*` (only if sample agents are started), `USE_MOCK_LLM`.

New in this refresh (names only; values are centralised in `e2e/.env.template` by the environment work stream): `OPENAN_EXECUTION_HOSTS`, `OPENAN_CENTER_EVENTS_URL`, `OPENAN_EXECUTION_TOKEN`, `OPENAN_EXECUTION_SOURCE`, `OPENAN_EXECUTION_SPOOL`, `OPENAN_CENTER_DISPATCH_KEY`, `OPENAN_PSOP_ACCESS_TOKEN`. New variables introduced by this plan must be synchronised to `e2e/.env.template` and documented in the e2e README; secrets never appear in tracked files (Framework §6.6).

### 6.5 Storage and configuration profiles

Source baseline `orchestration-center@d78337da`. Run each mapped profile with isolated data and a clean process, retaining storage only where a step verifies restart or replica sharing. Record effective settings, backend evidence and workflow/execution IDs with secrets redacted.

| Profile | Effective deployment | FIT cases |
|---|---|---|
| ST-FILE | `persistence_mode=file`, `deployment_mode=single`, isolated `ORCH_DATA_DIR` | `storage-backend-001/002` |
| ST-PG | PostgreSQL, single, disposable real database | `storage-backend-001/002` and runtime fault in `storage-deployment-001` |
| ST-MY | MySQL, single, disposable real database | `storage-backend-001/002` and runtime fault in `storage-deployment-001` |
| ST-PG-CLUSTER | PostgreSQL, cluster, two replicas and one initialized schema | `storage-deployment-002` |
| ST-MY-CLUSTER | MySQL, cluster, two replicas and one initialized schema | `storage-deployment-002` |
| ST-INVALID | Unknown backend, file + cluster, PostgreSQL/MySQL + cluster without required schema | `storage-deployment-001` |

The cluster case uses the mounted `GET /api/v1/orchestrate/execute/{psop_id}` with `Idempotency-Key` and `Last-Event-ID`. A client that omits the key receives 428 on submission. The shipped app does not mount the dedicated `/runs` routers. The role confirmation route omits the request object required by the cluster execution branch and returns 503 in cluster mode. Dedicated run APIs and cluster role confirmation require product follow-up before those combinations can be accepted. Storage migration and rollback remain deployment-specific verification.

#### Retrieval profiles

The columns represent `retrieval.vector.enabled`, `retrieval.vector.rerank`, `retrieval.vector.llm_final` and `retrieval.vector.strict`. Use `retrieval.llm.thinking=true` unless specified.

| Profile | Storage | Vector / rerank / final LLM / strict | Expected path |
|---|---|---|---|
| RT-CATALOG | file, PostgreSQL, MySQL | off / off / on / off | Whole-catalog chat |
| RT-VECTOR | file | on / off / off / off | Vector order |
| RT-RERANK | PostgreSQL | on / on / off / off | Rerank order, no chat |
| RT-LLM | MySQL | on / off / on / off | Chat chooses from recall |
| RT-RERANK-LLM | file | on / on / on / off | Rerank then chat; valid empty choice stays empty |
| RT-FALLBACK | PostgreSQL | on / off / off / off, thinking off, embed failure | Catalog chat with thinking disabled |
| RT-STRICT | MySQL | on / off / off / on, embed failure | Public search error |
| RT-RERANK-FAIL | file | on / on / off / off, reranker failure | Vector order |
| RT-INVALID | file | vector on without embed, then rerank on without a rerank model | Startup refusal |

`feature-configuration-001` runs the five valid pipelines. `feature-configuration-002` runs the fallback and startup failure profiles.

#### Role, reporting and access profiles

| Profile | Storage and effective settings | FIT case |
|---|---|---|
| ROLE-OFF | file, single, `disabled/testing`, approved catalog and valid key | `feature-configuration-003` |
| ROLE-PRODUCTION | PostgreSQL, single, `pilot/production`, approved catalog and valid key | `feature-configuration-003` |
| ROLE-PILOT | MySQL, single, `pilot/testing`, approved catalog, candidate registry, scope, authorized instances and shared pilot key | `feature-configuration-003` |
| ROLE-NO-CATALOG | file, single, explicit empty `role_catalog_path` | `feature-configuration-003` |
| OBS-ACCOUNT | file, single, account Bearer, `OPENAN_EXECUTION_HOSTS` unset | `feature-configuration-004`; both SQL profiles also covered by `storage-backend-002` |
| OBS-BEARER-OFF / OBS-BEARER-ALLOWLIST | PostgreSQL, single, legacy `bearer`, `OPENAN_EXECUTION_HOSTS` unset / scoped report credential configured | `feature-configuration-004` |
| OBS-MTLS-OFF / OBS-MTLS-ALLOWLIST | MySQL, single, legacy `mtls` over HTTPS with client verification, same allowlist contrast | `feature-configuration-004` |
| AUTH-REGISTER-FILE / AUTH-REGISTER-PG / AUTH-REGISTER-MY | file, PostgreSQL, MySQL, each with `auth.register.enabled=false/true` | `feature-configuration-005` |
| TLS-HTTP | file, account Bearer, loopback HTTP | `feature-configuration-006` |
| TLS-HTTPS | PostgreSQL, account Bearer, HTTPS with `verify_client=false` | `feature-configuration-006` |
| TLS-MTLS | MySQL, legacy `mtls`, HTTPS with `verify_client=true` | `feature-configuration-006` |
| TLS-PROXY | file, account mode, trusted TLS proxy, explicit `public_scheme=https` and allowed browser origin | `feature-configuration-006` |

Account reporting reuses the PSOP load credential. The allowlist profiles use a dedicated scoped reporting credential because the legacy PSOP query credentials do not yield a reporting source. Custom auth depends on the deployed provider. The existing dispatch-proof cases cover compatible host ownership separately. Rate-limit tuning, migration variants and observability SDK testing belong to their respective plans.

The component repository defines real PostgreSQL/MySQL storage CI jobs and role, retrieval and observation tests. The real-SQL observation test is opt-in. The deployed FIT runs above require individual profile evidence.

---

## 7. Entry and Exit Criteria

| Gate | Criteria | Source |
|------|------|------|
| TRR entry (into FIT) | All 38 P0/P1 cases in the CSV pass across their assigned profiles, including the five smoke cases. P2 pass rate is at least 80% over the eight P2 rows. Existing unit coverage is preserved, the image deploys and the cases are merged. | Framework §8.1 |
| FIT exit | Overall pass rate >= 95% over the automatable cases, every failed case archived as an issue with `skip-temporarily`, report reviewed by the Integration Testing WG | Framework §8.2 |
| SIT exit / release entry | SIT pass rate = 100% with no skips, 7x24h without P0/P1 failures, install/upgrade/rollback passed, no open P0 (P1 only with workarounds) | Framework §8.3 |

Feature-specific exit condition: the five P0 cases listed in §3.4 must pass unattended in `smoke` on the release candidate image before TRR.

---

## 8. Defect Management

- Severity and SLA per Framework §9.1 (P0: 24h response / fix in the current release; P1: 3 business days; P2: next release).
- Each failed case is archived as an issue containing the sandbox report JSON (or the SSE transcript), the execution record, the request payload and backend logs.
- Fix PRs must add a regression case to the matching topic and re-run all cases of this feature (46 this cycle).
- A case that fails because the promised behaviour is not implemented yet is recorded as a product gap, not as a case defect.

---

## 9. Schedule and Responsibilities

| Milestone | Date | Owner | Deliverable |
|------|------|--------|--------|
| Test plan review approved | 2026-11-25 | Integration Testing WG | This plan merged into `docs/plans/26-winter/` |
| Case table and plan refresh (v0.4) | 2026-12-01 | Integration Testing WG | 25-case table plus this plan refreshed against `orchestration-center` main `e8d1b6fcf6` |
| Case writing completed | 2026-12-05 | Integration Testing WG | `testcases-orchestration-center.csv` (46 cases, all `Automatable=Yes`) and the pytest modules under `e2e/orchestration-center/` (cases designed, automation in flight) |
| TRR review | 2026-12-12 | Integration Testing WG | TRR conclusion (Test Checklist Chapter 1); gate set = the 38 P0/P1 cases defined in §7 |
| FIT completed / report review | 2026-12-18 | Integration Testing WG | Test report under `docs/reports/26-winter/` |

---

## 10. Risks and Mitigations

| Risk | Impact | Mitigation |
|------|------|---------|
| Role authorization scope combinations, overrides and binding groups extend beyond the basic preview/confirm path | A passing `role-execution-001` covers stale fingerprint rejection and dispatch with a refreshed snapshot | Track broader role-resolution acceptance under [integration-test#10](https://github.com/project-openan/integration-test/issues/10) |
| Sandbox routes are internal-only (`/rest/v1/orchestrate/sandbox/*`); they are not exposed on `/api/v1` | Automation must use the internal API and therefore needs an account session token; an external-API health check would misleadingly report the feature as absent | Cases use the internal API with a Bearer token; the fact is pinned by `tests/test_sandbox_api.py::test_sandbox_routes_are_not_exposed_by_external_api` |
| The dry-run requires a non-empty Registry Center (otherwise `404 "No available agents found"`), so it cannot run as a pure stub-only offline dry-run | Sandbox cases fail for the wrong reason in a bare environment | Every sandbox case lists `registry-center` in `Component Deps` and registers its AgentCards in the case; the precondition states that agent endpoints are not started, which preserves the "no real agent contacted" property. The empty-registry contract itself is covered on purpose by `sandbox-verify-009` (dependency layer, `200` with an empty collection) and `sandbox-verify-010` (orchestration layer, deterministic `404`), which run against a deliberately empty store |
| Stub templates saved with `PUT /sandbox/templates/{workflow_id}` are **not** automatically applied to a run; the run uses the `templates` array of the request body | A reviewer could expect persisted templates to drive the next dry-run | Case `sandbox-verify-006` asserts both behaviours explicitly (persistence via GET, application via the request body) so the actual contract is locked |
| Unstable or unreachable external LLM / sample agents | Flaky cases | No executed case depends on LLM output (PSOPs are created through the API); sandbox cases need no domain agent endpoint |
| Sandbox timeout and concurrency are code defaults (`sandbox_run_timeout_seconds=60`, `sandbox_max_concurrent_runs=4`) and are absent from `server.conf.example` | A slow environment produces `status=timed_out` instead of a verdict, and parallel cases queue | Cases poll with a bounded retry budget and never assert wall-clock time; the two keys are documented in the e2e README and may be raised in the FIT values file |
| Registry token / mTLS material is environment-specific | Registration steps fail before any feature logic runs | Tokens are injected via environment variables only (Framework §6.6); `client_verify_server` and CA material follow the deployment profile |
| `4c22f68d4f` removed `app.include_router(run_router)` and the cluster startup block (including `sandbox_service.start_scheduler()`), while `orchestrate/server/durable_api.py` still defines `POST/GET /runs*` | `durable /runs*` is unreachable on the production app and multi-instance / restart recovery of the sandbox queue has no scheduler; this is a real HA regression, not a test-design issue | Out of FIT scope (DFX-HA): raise a separate defect to confirm whether the removal was intentional and track recovery behaviour in the DFX-HA plan. The FIT cases keep polling the sandbox verification resource and never depend on the durable run API |
| Execution observation depends on a coherent center-to-host contract: the reported `psop_revision` must be published, the dispatch signature must match `OPENAN_CENTER_DISPATCH_KEY`, and `OPENAN_EXECUTION_SOURCE` must be on the `OPENAN_EXECUTION_HOSTS` allow-list | A mixed-version cluster rejects batches or projects events onto the wrong steps, which looks like a feature failure | Pin the center and the Host Agent to the same build in the FIT environment, assert the rejection paths on purpose (`execution-observation-002`, `dispatch-proof-001`) and record the contract version in the test report |
| The 76-role catalog and the 19 solution packages are seed data shipped with the release, and the catalog version/file changes between builds | Catalog and package cases fail on a stale or partially seeded install for reasons unrelated to code | Assert the seed result after install as part of SIT (`role_catalog_path`, `samples/solution_packages`), capture the bundled `catalog_version` as the FIT fixture baseline, and re-baseline the counts when the release package changes |

---

## 11. Deliverables and Archive

| Deliverable | Archive Path |
|--------|---------|
| Test plan (this document) | `docs/plans/26-winter/orchestration-center-test-plan.md` |
| Case table CSV (46 designed cases) | `docs/plans/26-winter/testcases-orchestration-center.csv` |
| Test code (14 merged Sandbox mappings) | `e2e/orchestration-center/` (cases designed, automation in flight, target 2026-12-05) |
| Test report | `docs/reports/26-winter/` (template: `test-report-template.md`) |

---

## Appendix

### A. Verified API and field reference

Internal API (session token required): `POST /rest/v1/orchestrate/workflows` (201, `data.workflow_id`), `GET /rest/v1/orchestrate/workflows/{workflow_id}`, `GET /rest/v1/orchestrate/workflows?limit=&offset=` (returns `pagination{offset,limit,has_more}`), `DELETE /rest/v1/orchestrate/workflows/{workflow_id}` (200; re-query returns 404), `GET /rest/v1/orchestrate/workflows/{workflow_id}/bpmn` (200 `application/xml` + `Content-Disposition`), `GET /rest/v1/orchestrate/execute?psop_id=&user_intent=&target_agent=&lang=` (SSE), `GET /rest/v1/orchestrate/dispatch?intent=&agent_name=&lang=` (SSE), `GET/DELETE /rest/v1/orchestrate/execution-records[/{execution_id}]`, `GET /rest/v1/orchestrate/executions/{execution_id}/events` and `GET /rest/v1/orchestrate/executions/{execution_id}/stream` (SSE replay with `after_cursor` / `Last-Event-ID`; terminal executions answer `204` + `X-Execution-Stream-State: complete`), `GET /rest/v1/orchestrate/solution-packages[/{pdf_filename}]` and `DELETE /rest/v1/orchestrate/solution-packages/{pdf_filename}`, `GET /rest/v1/orchestrate/role-catalog[?catalog_version=]`, `GET /rest/v1/orchestrate/agent-cards`, and the sandbox routes in §5.4. Liveness: `GET /health` -> `{"status":"ok"}`.

External API: `GET /api/v1/orchestrate/psop/{psop_id}` and `GET /api/v1/orchestrate/psop/{psop_id}?revision=` (frozen revision), `GET /api/v1/orchestrate/psop/{psop_id}/bpmn`, `POST /api/v1/orchestrate/search`, `POST|GET /api/v1/orchestrate/execute[/{psop_id}]`, `GET /api/v1/executions[/{execution_id}]`, `GET /api/v1/executions/{execution_id}/events`, `POST /api/v1/execution-events` (CloudEvents batch ingest, self-authenticated - the route used by `execution-observation-002`), `POST /api/v1/auth/token` (external token endpoint, `orchestrate/server/account_api.py`). Envelope: `{"code":..., "message":..., "status":"success|error", "data":...}` (`orchestrate/server/response_utils.py`: `ok` = 200, `created` = 201).

SSE event vocabulary forwarded by `orchestrate/server/sse_executor.py` from the SDK (`workflow_engine.control.control_points.EventType`): `start`, `psop_update`, `step_start`, `step_complete`, `task_request`, `task_response`, `task_status_changed`, `agent_request`, `agent_response`, `route_decision`, `negotiation_request`, `negotiation_resolved`, `negotiation_failed`, `complete`, `error`; heartbeats are `: heartbeat` comment frames every 15 s. `start` carries `data.phase` (`searching`/`loading`/`dispatching`) and `data.workflow_id`; `task_request`/`task_status_changed` carry `data.step`, `data.subtask_index`, `data.agent`, `data.status`.

Execution record (`orchestrate/core/model/execution_record.py`): `execution_id`, `psop_id`, `psop_name`, `started_at`, `completed_at`, `status` (`running|success|failed|stopped`), `final_psop`, `events`, `error`.

Reported execution and observation store (`orchestrate/persistence/execution_observation.py`): six tables - `versions` (immutable PSOP revisions), `runs`, `events`, `task_ids`, `steps`, `attempts`. A run is keyed by `execution_id` and carries `psop_id`, `psop_revision`, `status`, `started_at` and `completed_at`; the reported CloudEvents are projected into the timeline vocabulary `step_start` / `agent_request` / `agent_response` / `complete`, and the timeline projection uses the pinned revision rather than the current PSOP definition. A reported `psop_revision` that was never published is rejected with `422 REVISION_NOT_FOUND` and creates no run.

Dispatch metadata (`host_agent/dispatch_proof.py`): `__orch_center_dispatch__` carries the signed `execution_id` and `__orch_psop_revision__` pins the definition the host must execute; the host claim rejects a replayed execution id ("already received"), and a dispatch may only be accepted by the host named in the PSOP's `workflow_host`.

BPMN export (`orchestrate/core/bpmn_converter.py`): each step becomes `bpmn:task`, a multi-branch step becomes `bpmn:exclusiveGateway`, each next edge becomes `bpmn:sequenceFlow`, and the document carries a `bpmndi:BPMNDiagram`/`BPMNPlane` with one `BPMNShape` per node and one `BPMNEdge` per flow; the download filename is RFC 5987 encoded in `Content-Disposition`.

Sandbox report (`orchestrate/sandbox/models.py` `SandboxRunReport`): `verification_id`, `workflow_id`, `workflow_name`, `mode=sandbox`, `verification_scope=structure_and_stub_execution`, `route_policy=always_allow_stub`, `scenario`, `verdict` (`pass|warning|fail`), `static_checks[]` (`check_id`, `status`, `detail`, `affected`, `evidence`, `suggestions`), `execution_path[]`, `context_trace[]` (`step`, `subtask_index`, `agent`, `skill`, `upstream_steps`, `upstream_result_count`), `stub_interactions[]` (`step`, `subtask_index`, `agent`, `skill`, `scenario`, `template_id`, `task_state`, `response_text`, `error_code`, `negotiation_rounds`), `risks[]`, `suggestions[]`, `error`, `events_truncated`, `report_truncated`.

Static check ids: `structure.blank_step_name`, `structure.duplicate_step`, `structure.empty_subtasks`, `structure.next_targets`, `structure.cycle`, `structure.reachability` (warning only), `structure.context_sources`, `agents.duplicate_card` (warning), `agents.missing`, `agents.skill_match` (warning), `agents.task_t_extension`, `agents.negotiation_t_extension` (warning).

Stub contract: `scenario` in `success|error|delay|negotiation`; a template matches on `workflow_id`, `step`, `subtask_index`, `agent`, `skill`, `card_name`, and the most specific match wins (step+subtask_index 7 > agent+skill 6 > agent 5 > card_name 4 > generic 3); response text may only use the whitelisted variables `workflow_id`, `workflow_name`, `intent`, `step_name`, `task_description`, `skill`, `agent`; the generated default template id is `generated-card-default`. Verification statuses: `queued`, `running`, `completed`, `failed`, `cancelled`, `timed_out`.

Registry API used by the center (`orchestrate/registry_client/client.py`): `POST /rest/v1/registry-center/agent-cards` (body `{"agentCards":[...]}`), `GET /rest/v1/registry-center/agent-cards[?name=&organization=&provider=]`, `GET|PUT|DELETE /rest/v1/registry-center/agent-cards/{organization}/{name}` (the detail GET answers 200 with an empty `agentCards` list for a missing card).

### B. Verification-source convention

Every CSV row ends with `verification source:` naming the `orchestration-center` repository paths (with line numbers where useful) where the asserted behaviour was verified.

### C. Follow-up for tracking issue #10

`role-execution-001` covers preview, stale fingerprint denial without dispatch, and a fresh confirmation with one host dispatch. Broader role resolution combinations remain tracked in [integration-test#10](https://github.com/project-openan/integration-test/issues/10).
