# orchestration-center Automated Tests

This directory is the automated test package for the `orchestration-center` module (profile: **pytest**, zero test-only Python dependencies), covering the 26-winter **sandbox verification**, **execution observation / management-plane**, **deterministic generation**, **external channel** and **role pilot execution** capabilities against a real orchestration-center + registry-center deployment.

> Scope boundary: cross-module calls between `orchestration-center` and `registry-center` (AgentCard registration, listing, resolution), the sandbox dry-run lifecycle over the internal API, the host-reported execution-observation chain, center-to-host signed dispatch, the management-plane APIs, the unified PSOP generation entry (intent / PreFlow / SPG PDF with a deterministic model stub), the external authoring + retrieval + dispatch channel, the template library, and the confirmed role-execution flow (pilot mode). Module-internal unit tests stay in the `orchestration-center` repository; DFX probes are out of scope this cycle (test plan §1.2).

Source case table: `docs/plans/26-winter/testcases-orchestration-center.csv` (33 reviewed cases, all `Automatable=Yes`; 25 automated by the two earlier rounds — 15 merged, 10 under PR review — and the remaining 8 by this package's batch A).
Test plan: `docs/plans/26-winter/orchestration-center-test-plan.md`.

## Test scope

All 33 cases of the 26-winter table are automated here (P0 5 / P1 20 / P2 8 — the plan §5.2 distribution plus the batch-A additions). The 15 `sandbox-verify` cases assert the stub dry-run report contract; 10 cases of the observation/dispatch/management round cover execution observation, PSOP revision pinning, signed dispatch, BPMN export, solution packages, the role catalog and workflow pagination; batch A adds the 8 generation/channel/template/role-execution cases.

### sandbox-verify (previous round, merged)

| Case ID | What it verifies | Type | Priority | Status |
| --- | --- | --- | --- | --- |
| `FIT-orchestration-center-sandbox-verify-001` | Default stub dry-run of a valid linear PSOP produces a `pass` report with full static checks and generated stub interactions | Functional Test | P0 | ✅ |
| `FIT-orchestration-center-sandbox-verify-002` | Context passing: SelfLoop merge step receives both parallel branch outputs (`context_trace`) | Functional Test | P0 | ✅ |
| `FIT-orchestration-center-sandbox-verify-003` | Cycle in the PSOP fails static validation; no stub execution starts | Exception Test | P1 | ✅ |
| `FIT-orchestration-center-sandbox-verify-004` | `error` stub scenario produces a `fail` report with `stub.task_failed` evidence | Functional Test | P1 | ✅ |
| `FIT-orchestration-center-sandbox-verify-005` | Unregistered task agent fails `agents.missing`; no stub interaction is simulated | Exception Test | P1 | ✅ |
| `FIT-orchestration-center-sandbox-verify-006` | Step-scoped and agent-scoped stub templates: persistence (PUT/GET) and application (request body) | Functional Test | P1 | ✅ |
| `FIT-orchestration-center-sandbox-verify-007` | Invalid template payloads (extra field, out-of-range `delay_ms`, 201 entries) rejected with 400; 200-entry boundary accepted | Exception Test | P2 | ✅ |
| `FIT-orchestration-center-sandbox-verify-008` | Unsaved editor snapshot dry-run (`body.psop`); malformed snapshot rejected with 400 | Functional Test | P2 | ✅ |
| `FIT-orchestration-center-sandbox-verify-009` | Empty Registry Center lists an empty collection (never 404) at the dependency layer | Functional Test | P1 | ✅ |
| `FIT-orchestration-center-sandbox-verify-010` | Dry-run rejected deterministically with the error envelope when no AgentCard is registered | Exception Test | P1 | ✅ |
| `FIT-orchestration-center-sandbox-verify-011` | Isolated step yields `warning` verdict with `structure.reachability` evidence; stub execution still runs | Exception Test | P1 | ✅ |
| `FIT-orchestration-center-sandbox-verify-012` | `delay` scenario: interaction fields verified without wall-clock assertions | Functional Test | P2 | ✅ |
| `FIT-orchestration-center-sandbox-verify-013` | `negotiation` scenario: deterministic `negotiation_request`/`negotiation_resolved` event sequence and `negotiation_rounds=1` | Functional Test | P2 | ✅ |
| `FIT-orchestration-center-sandbox-verify-014` | Template specificity: step+subtask_index (7) beats agent+skill (6) when both match | Functional Test | P2 | ✅ |
| `FIT-orchestration-center-sandbox-verify-015` | Role-bound PSOP (`binding=role`) is refused with `422 ROLE_SANDBOX_NOT_SUPPORTED` before the registry is queried or a session is queued | Exception Test | P1 | 🆕 |

### execution-observation, dispatch and management plane (this round)

| Case ID | What it verifies | Type | Priority | Status |
| --- | --- | --- | --- | --- |
| `FIT-orchestration-center-execution-observation-001` | Host-reported run: an SDK host driver loads the published PSOP (revision + reporting identity), runs it once with a deterministic remote stub and an `ExecutionReporter`; the run appears in raw events, timeline, execution detail and the merged record list | Functional Test | P0 | 🆕 |
| `FIT-orchestration-center-execution-observation-002` | Unpublished `psop_revision` is rejected `422 REVISION_NOT_FOUND` (problem+json) and a malformed revision with `422 INVALID_EXECUTION_START`; neither execution becomes queryable | Exception Test | P1 | 🆕 |
| `FIT-orchestration-center-execution-observation-003` | Replay: raw events page with `after_cursor`/`limit=2` until the empty page, SSE resumes with `Last-Event-ID`, and a terminal stream re-open answers `204` + `X-Execution-Stream-State: complete` + `X-Execution-Cursor` | Functional Test | P2 | 🆕 |
| `FIT-orchestration-center-psop-revision-001` | Frozen revisions: `GET /api/v1/orchestrate/psop/{id}?revision=` returns the old definition for R1 and the edited one for R2, unknown revision is 404, malformed 422, unqualified read returns the current revision | Functional Test | P1 | 🆕 |
| `FIT-orchestration-center-dispatch-proof-001` | Signed center dispatch: the host claims the proof once and executes; a replay of the captured signed message and a credential-less PSOP snapshot are both rejected with failed task status and no second execution | Functional Test | P1 | 🆕 |
| `FIT-orchestration-center-dispatch-proof-002` | `workflow_host` routing: only the PSOP-declared host accepts the dispatch for each execution id, and both runs complete | Functional Test | P1 | 🆕 |
| `FIT-orchestration-center-bpmn-export-001` | Branching PSOP exports to BPMN 2.0 on the internal and external routes with identical XML node/flow structure and DI diagram; unknown id answers 404 with the error envelope | Functional Test | P1 | 🆕 |
| `FIT-orchestration-center-solution-package-001` | Solution packages: list (19 bundled + 1 disposable), detail, delete and second-delete 404; the seed set is left untouched | Functional Test | P2 | 🆕 |
| `FIT-orchestration-center-role-catalog-001` | Role catalog: 76 approved roles / 88 skills, exact version filter, unknown `catalog_version` rejected with the 422 error envelope | Functional Test | P1 | 🆕 |
| `FIT-orchestration-center-workflow-query-001` | `GET /workflows` pagination: disjoint pages, exact `pagination{offset,limit,has_more}`, boundary shrink after a delete | Functional Test | P2 | 🆕 |

### generation, channel, template and role execution (batch A)

| Case ID | What it verifies | Type | Priority | Status |
| --- | --- | --- | --- | --- |
| `FIT-orchestration-center-workflow-generation-001` | Unified generation from all three sources (JSON intent, JSON PreFlow, SPG PDF upload) with the deterministic model stub; the saved role-bound graph reads back over the public PSOP API (64-hex revision, resolved (role, version, skill) bindings, SelfLoop stripped); the intent draft then executes end to end through a pilot-mode Host driver to the technical instance (one host invocation, one success record with the fixed technical reply) | Functional Test | P0 | 🆕 |
| `FIT-orchestration-center-workflow-generation-002` | Refusal paths stay read-only: unknown source 422, unavailable `catalog_version` 422 `CATALOG_VERSION_UNAVAILABLE`, invalid role-skill binding 422 `INVALID_ROLE_SKILL` after exactly one model retry; the workflow store, the execution records and the stub's auth counter are unchanged | Exception Test | P1 | 🆕 |
| `FIT-orchestration-center-workflow-query-002` | Ranked external search: two uniquely named PSOPs are returned in first-occurrence order for a naming intent, the first hit's public detail carries the full graph, an unmatched intent answers the empty list | Functional Test | P1 | 🆕 |
| `FIT-orchestration-center-workflow-template-001` | Template library: the listing carries `template_spn_cross_city_diagnosis` (3 steps / 3 agents), two imports return distinct fresh ids that 404 until an explicit save, the edited save reads back identically through current and revision-pinned views, a third import still returns the pristine template data, and deleting the saved copy leaves the template listed | Functional Test | P1 | 🆕 |
| `FIT-orchestration-center-api-channel-001` | External authoring: JSON `sop_content` and multipart SOP text both store the deterministic two-step instance-bound graph, `/intent` authors from the intent text, a credential-less call 401s and a malformed one 422s without storing, public and internal reads return the same stored definition, and the internal `parse-pdf` answers PreFlow content plus a readable solution package | Functional Test | P1 | 🆕 |
| `FIT-orchestration-center-api-channel-002` | Retrieval channel: `retrieve-by-intent` / `retrieve-topn-by-intent` / external `search` agree on the fixture and answer null/empty for the unmatched intent; a matched external `execute` dispatches the PSOP snapshot exactly once while the unmatched task answers `PSOP_NOT_FOUND` with zero dispatch and zero creation; the intent-only `dispatch` sends no snapshot and the Host loads its own PSOP (self-check through the center's account token) to a successful record | Functional Test | P1 | 🆕 |
| `FIT-orchestration-center-role-execution-001` | Confirmed role execution (REQ74): preview resolves the scoped instance and exposes a resolution fingerprint without dispatching or booking; after a controlled PSOP edit the stale fingerprint is refused `RESOLUTION_MISMATCH` with zero dispatch and exactly one FAILED record preserving the submitted digest; the fresh fingerprint executes through the pilot Host driver to the technical instance (one dispatch, success record with the confirmed fingerprint and the fixed technical reply) | Functional Test | P0 | 🆕 |
| `FIT-orchestration-center-execution-observation-004` | Dual-source scoping: each `OPENAN_EXECUTION_HOSTS` source ingests only its pinned PSOP, a cross-source start is refused 403 `PSOP_FORBIDDEN` with no record, and replaying each owner's batch reports only duplicates leaving both records byte-identical | Exception Test | P1 | 🆕 |

### By test file

| File | Covered case IDs | Responsibility |
| --- | --- | --- |
| `test_sandbox_verify.py` | sandbox-verify-001 … 015 | The 15 sandbox dry-run FIT cases; shared flows in `oc_support/` |
| `test_execution_observation.py` | execution-observation-001 … 004 | Host-reported runs, ingest negatives, cursor/SSE replay, dual-source scoping |
| `test_psop_revision.py` | psop-revision-001 | Frozen PSOP revisions over the external PSOP API |
| `test_dispatch_proof.py` | dispatch-proof-001/002 | Signed center-to-host dispatch, replay/snapshot rejection, host routing |
| `test_bpmn_export.py` | bpmn-export-001 | BPMN 2.0 export on both routes (XML parsed, never text-compared) |
| `test_solution_package.py` | solution-package-001 | Bundled solution-package list/detail/delete |
| `test_role_catalog.py` | role-catalog-001 | SPG role-catalog read path and version pinning |
| `test_workflow_query.py` | workflow-query-001/002 | Stable workflow listing pagination; ranked external search |
| `test_workflow_generation.py` | workflow-generation-001/002 | Unified generation (3 sources, refusal paths) with the deterministic model stub |
| `test_workflow_generation_profiles.py` | Isolated generation and API variants, storage restart | Real center, live SDK and deterministic model |
| `test_workflow_template.py` | workflow-template-001 | Template library import/edit/save and source immutability |
| `test_api_channel.py` | api-channel-001/002 | External authoring forms, dual reads, PDF import; retrieval, select-and-execute, intent-only dispatch |
| `test_role_execution.py` | role-execution-001 | Preview / stale-fingerprint refusal / confirmed role dispatch through the pilot Host |

## Directory structure

```text
e2e/orchestration-center/
├── README.md               # this file (orchestration doc)
├── conftest.py             # env load, marker registration, OC login session, ingest credential, driver helpers,
│                           #   model-stub / technical-pilot / dual-source session fixtures
├── fixtures/               # committed batch-A fixtures (no credentials)
│   ├── models-stub.yaml    #   LLM_CONFIG_FILE model table pointing at the chat stub (openai_compatible,
│   │                       #     api_key_env LLM_CHAT_API_KEY, url http://127.0.0.1:18993)
│   └── role-registry-e2e.json  #   role_registry_path served to the center: technical-a/b endpoints + skills
├── oc_support/
│   ├── __init__.py
│   ├── env.py              # e2e/.env loading + typed accessors (extended for both rounds)
│   ├── http.py             # curl subprocess HTTP client (+ request_multipart for uploads; used for every call)
│   ├── oc.py               # OC API client: login, workflows CRUD + pagination, sandbox, BPMN,
│   │                       #   solution packages, role catalog, execution records/events/stream,
│   │                       #   unified generate-psop (JSON + multipart), parse-pdf, retrieval trio,
│   │                       #   external sop/intent/search/execute, dispatch, templates, role-execution,
│   │                       #   external PSOP reads, external account token
│   ├── registry.py         # Registry API client: AgentCard register/list/delete (unchanged)
│   ├── drivers.py          # driver subprocess lifecycle (HostDriver + run_sdk_driver + ModelStubDriver
│   │                       #   + TechnicalPilotDriver, stdlib only)
│   ├── observation.py      # CloudEvents batch builders + POST /api/v1/execution-events client
│   │                       #   + ingest-credential resolution (host token or account token)
│   └── psops.py            # PSOP fixtures (extended: branching BPMN, role-bound, remote+SelfLoop,
│                           #   host-owned SelfLoop, pagination set, role pilot triple + scope) + AgentCard fixtures
└── drivers/                # subprocess drivers, run with OC_DRIVER_PYTHON (not imported by pytest)
    ├── __init__.py
    ├── sdk_runner.py       # execution-observation-001: SDK host driver — load_psop(revision=),
    │                       #   execute_psop with a recording stub engine client + ExecutionReporter
    ├── host_server.py      # dispatch-proof + api-channel + role cases: standalone HostAgentExecutor A2A
    │                       #   server (host_agent.service.create_agent_app) with intake capture
    │                       #   + introspection routes + role-execution pilot mode
    └── model_stub.py       # generation/query cases: deterministic chat-completion stub (stdlib
                            #   http.server) routing by prompt prefix, Bearer-checked, with
                            #   /__e2e/health|records|shutdown introspection
```

The technical pilot instances are **the product's own code** — the `technical_pilot` session fixture runs `OC_DRIVER_PYTHON -m samples.role_pilot.technical_server` from the orchestration-center checkout (`OC_REPO_PATH`), serving the fixed executor reply plus `/.well-known/agent-card.json` on `OC_TECHNICAL_PORT_A/B`; the test package ships no copy of it.

Each test function's docstring first line carries the stripped case ID (e.g. `FIT-orchestration-center-execution-observation-001: …`), so a failure traces back to the CSV row.

## fixtures / test data

All fixtures are generated at runtime and deleted by each case's cleanup step — no fixture is committed with real credentials.

1. **OC session** (`oc_client`, session-scoped): `POST /rest/v1/orchestrate/auth/login` with `admin` + `ORCH_ACCESS_PASSWORD`. Use a prepared test account. Once the endpoint and credentials are configured, login errors fail tests.
2. **External account token** (`external_token`, session-scoped, read-only): `POST /api/v1/auth/token` with `admin` + `ORCH_ACCESS_PASSWORD` → `access_token` (the user-mode external credential; also the ingest fallback credential). Falls back to `OPENAN_PSOP_ACCESS_TOKEN` when the center runs `external.auth.mode=bearer`.
3. **Ingest credential** (`ingest_credential`, session-scoped, read-only): resolves the CloudEvents-reporting identity — `OPENAN_EXECUTION_TOKEN` + `OPENAN_EXECUTION_SOURCE` when the environment provisions a host entry (`OPENAN_EXECUTION_HOSTS` on the center), otherwise the account token + the `execution_reporting_source` returned by `GET /api/v1/orchestrate/psop/{id}` (user-mode identity URN). Cases skip with an actionable reason when neither path is available.
4. **AgentCard fixtures** (`oc_support/psops.py`): unchanged sandbox cards `agent-a`/`agent-b`, plus the host driver cards for the dispatch cases (name `e2e-host-a` / `e2e-host-b`, JSONRPC interface on the driver's loopback port, no security schemes — the center dispatches them without credentials).
5. **PSOP fixtures**: the previous round's set, plus: a two-conditional-branch PSOP for BPMN (branch point → one exclusiveGateway), a role-bound PSOP (subtask `binding=role` + `role_version`, PSOP `catalog_version=spg-v1`), a remote-step + SelfLoop-merge PSOP for the observation smoke case, host-owned single SelfLoop PSOPs for the dispatch cases, and a five-workflow set for pagination.
6. **CloudEvents fixtures** (`oc_support/observation.py`): batch builders following the verified contract — `execution.started` (seq "1", `psop_id` + 64-hex `psop_revision`), `step.started/finished` (`step_ref` `s0`), `task.started/finished` (`task_ref` `s0/t0`, UUID `task_id`, `attempt 1`), `execution.finished` (`outcome succeeded`); ISO-8601 UTC times, `source`/`subject` bound to the resolved ingest credential.
7. **Driver fixtures**: `drivers/sdk_runner.py` writes a JSON result (execution_id, loaded revision, bound reporting source, delivery outcome, stub invocation log); `drivers/host_server.py` serves A2A on `<port>` plus introspection routes (`GET /__e2e/health`, `GET /__e2e/records`, `POST /__e2e/shutdown`) and records every raw A2A request, verified dispatch id, claim outcome, task invocation and error task event. Batch A extends it with `--role-execution-mode/--deployment-environment` (the HostAgentConfig pilot shaping for the role chain) and the host-side PSOP self-check reads `OPENAN_PSOP_ACCESS_TOKEN` as the Bearer for the center's account token.
8. **`empty_registry` fixture** (sandbox 009/010): unchanged — saves the registered cards, establishes the empty store, restores the exact set in teardown.
9. **Model stub** (`model_stub`, session-scoped, batch A): `drivers/model_stub.py` as a stdlib `http.server` subprocess on `OC_MODEL_STUB_PORT` (fixed 18993 to match `fixtures/models-stub.yaml`). It answers the openai-compatible chat wire (`{"model","messages"}` → `choices[0].message.content`), enforces the `LLM_CHAT_API_KEY` Bearer (rejections counted), and routes by prompt prefix: the generation prompt (`## Available capabilities` JSON list where each skill's `skill` field is the sN token and `name` the human label) gets a two-step AllSuccess draft whose task agent/skill resolve from the `capability:<skill name>` marker in the intent text (fallback: the first two tokens; `invalid-skill-binding` marker → the bogus `s-bogus-token` INVALID_ROLE_SKILL fixture); the retrieval prompt (`## Available PSOP Workflows`) gets a fenced JSON name array ranked by the name's first occurrence in the intent. `GET /__e2e/records` exposes the per-route call counters and every prompt, so the cases assert "the generator really called the model" and "retried exactly once" instead of trusting the response alone.
10. **Role pilot fixtures** (batch A, session-scoped `technical_pilot` + the committed `fixtures/role-registry-e2e.json`): two technical instances (technical-a/b) on `OC_TECHNICAL_PORT_A/B` run the product's `samples.role_pilot/technical_server.py`; the center's `role_registry_path` serves the committed registry file (skills `ig1526a-ran-energy-optimization`/`explore-energy-intent` v1.0.0, instance_skill_id `explore-a`/`explore-b`, execution_skill `Explore A`/`Explore B`, scope `technical-demo/city-a|b/ran-a|b`), shaped by the environment provider through server.conf (`role_execution_mode=pilot`, `deployment_environment=testing`). Cards are fetched live from `/.well-known/agent-card.json` and registered under the e2e organization.
11. **Dual-source observation credential** (`observation_dual_sources`, session-scoped, batch A): the two `OPENAN_EXECUTION_HOSTS` entries (source URNs `OPENAN_EXECUTION_SOURCE_A/B`, tokens `OPENAN_EXECUTION_TOKEN_A/B` ≥ 32 bytes, pinned psop_ids `e2e-obs004-a/b`) resolved from `e2e/.env`; the case publishes exactly those fixed ids so the pinned authorization and the fixtures always agree.

## Environment variables

All loaded from the repo-root `e2e/.env.template` (copy it to `e2e/.env` locally; **never commit `.env` to git**; new variables are synced to the template and registered in the table below):

```bash
# Orchestration Center under test (backend; the plan's FIT contract is plain http)
ORCHESTRATION_CENTER_URL=http://127.0.0.1:5001
ORCH_ACCESS_PASSWORD=
# Registry Center under test (token-protected /rest/v1/registry-center/*)
REGISTRY_CENTER_URL=https://127.0.0.1:5000
REGISTRY_ACCESS_TOKEN=
# TLS verification for the registry endpoint
REGISTRY_VERIFY_TLS=false
# ---- this round ----
# Center-side execution observation (choose ONE provisioning mode):
#   user-mode (default): nothing extra; the test mints an account token and reads
#     execution_reporting_source from the PSOP API
#   host-token mode: the center runs OPENAN_EXECUTION_HOSTS and these two values match one entry
OPENAN_EXECUTION_TOKEN=
OPENAN_EXECUTION_SOURCE=
# Static external token (only when the center runs external.auth.mode=bearer)
OPENAN_PSOP_ACCESS_TOKEN=
# Shared HMAC key for signed center dispatch (center AND host driver; >= 32 bytes)
OPENAN_CENTER_DISPATCH_KEY=
# Driver subprocess runtime: interpreter with orchestration-center's dependency set
# (a2a, workflow_engine >= 0.1.2, fastapi, uvicorn, loguru) and the repo checkout to import
# host_agent from; unset -> driver cases skip
OC_DRIVER_PYTHON=
OC_REPO_PATH=
# Center's solution-packages directory (filesystem access needed by solution-package-001;
# = <center data root>/solution_packages); unset -> the case skips
OC_SOLUTION_PACKAGES_DIR=
# ---- batch A ----
# Loopback port of the deterministic chat stub (must match fixtures/models-stub.yaml; the
# center must run LLM_CONFIG_FILE=<this pkg>/fixtures/models-stub.yaml and the same
# LLM_CHAT_API_KEY as e2e/.env); unset -> the generation/query/channel cases skip
OC_MODEL_STUB_PORT=18993
# Shared HMAC key for the signed ROLE dispatch (center AND host driver; >= 32 bytes);
# unset -> the role-execution and generation-execute chains skip
ORCH_ROLE_DISPATCH_KEY=
# The two technical pilot instance ports (must match fixtures/role-registry-e2e.json;
# the center's server.conf must run role_registry_path pointing at that file with
# role_execution_mode=pilot and deployment_environment=testing)
OC_TECHNICAL_PORT_A=18991
OC_TECHNICAL_PORT_B=18992
# Dual-source observation (execution-observation-004): must match the center's
# OPENAN_EXECUTION_HOSTS entries (token_env names, >= 32-byte tokens, pinned
# psop_ids e2e-obs004-a / e2e-obs004-b); unset -> the case skips
OPENAN_EXECUTION_TOKEN_A=
OPENAN_EXECUTION_SOURCE_A=
OPENAN_EXECUTION_TOKEN_B=
OPENAN_EXECUTION_SOURCE_B=
```

| Variable | Purpose | Default behavior |
| --- | --- | --- |
| `ORCHESTRATION_CENTER_URL` | OC base URL for every internal-API step | Cases skip (`ORCHESTRATION_CENTER_URL is not set`) |
| `ORCH_ACCESS_PASSWORD` | Admin password for login and the external account token | Configured login failures fail the test |
| `REGISTRY_CENTER_URL` | Registry base URL for AgentCard register/list/delete | Cases skip |
| `REGISTRY_ACCESS_TOKEN` | Bearer token for `/rest/v1/registry-center/*` | Card-registering cases skip |
| `REGISTRY_VERIFY_TLS` | TLS toggle for the registry client | `false` |
| `OPENAN_EXECUTION_TOKEN` / `OPENAN_EXECUTION_SOURCE` | Host ingest credential (must match a center `OPENAN_EXECUTION_HOSTS` entry) | Falls back to the account-token identity path |
| `OPENAN_PSOP_ACCESS_TOKEN` | Static external token when the center runs bearer mode | Unused in user mode |
| `OPENAN_CENTER_DISPATCH_KEY` | Shared dispatch-proof HMAC key (the center under test must run the same value) | Dispatch-proof cases skip |
| `OC_DRIVER_PYTHON` / `OC_REPO_PATH` | Driver subprocess interpreter and orchestration-center checkout | Driver cases skip with an actionable reason |
| `OC_SOLUTION_PACKAGES_DIR` | The center's solution-packages store directory | solution-package-001 skips |
| `OC_MODEL_STUB_PORT` | Loopback port of the deterministic chat stub | generation/query/channel cases skip |
| `ORCH_ROLE_DISPATCH_KEY` | Shared HMAC key for the signed role dispatch (≥ 32 bytes) | role-execution-001 and the generation execute step skip |
| `OC_TECHNICAL_PORT_A` / `OC_TECHNICAL_PORT_B` | The two technical pilot instance ports (registry-file contract) | role/generation cases with instance execution skip |
| `OPENAN_EXECUTION_TOKEN_A/B` + `OPENAN_EXECUTION_SOURCE_A/B` | The two dual-source ingest credentials (must match the center's `OPENAN_EXECUTION_HOSTS`) | execution-observation-004 skips |

> Center-side requirements (documented for the environment provider): execution observation must be enabled (`external.auth.mode` user/custom default, or `OPENAN_EXECUTION_HOSTS` set) for the observation, revision and ingest cases; `OPENAN_CENTER_DISPATCH_KEY` must be exported to the center process with the same value as the test's for the dispatch-proof cases; `sandbox_run_timeout_seconds`/`sandbox_max_concurrent_runs` remain code defaults (60 s / 4). Batch A adds three more center-side shape requirements, all satisfied by env/server.conf shaping without touching product code: (1) `LLM_CONFIG_FILE` pointing at this package's `fixtures/models-stub.yaml` with the same `LLM_CHAT_API_KEY` as the test's `.env` (the stub proves the credential path by rejecting mismatches); (2) `ORCH_ROLE_DISPATCH_KEY` (≥ 32 bytes) shared with the host driver; (3) `role_registry_path` → this package's `fixtures/role-registry-e2e.json` with `role_execution_mode=pilot` + `deployment_environment=testing` in server.conf, and — for execution-observation-004 only — an `OPENAN_EXECUTION_HOSTS` with the two pinned entries documented above.

## Cross-component topology

| Service | Source | Startup method | Port |
| --- | --- | --- | --- |
| orchestration-center | `project-openan/orchestration-center` | deployed by the environment (K8s Helm or compose); `persistence_mode=file`, `agent_registry_url` → registry; batch A shaping: `LLM_CONFIG_FILE` → stub model table, `LLM_CHAT_API_KEY`, `ORCH_ROLE_DISPATCH_KEY`, `OPENAN_EXECUTION_HOSTS` (dual source), server.conf `role_registry_path` + `role_execution_mode=pilot` + `deployment_environment=testing` | 5001 |
| registry-center | `project-openan/registry-center` | deployed by the environment; token-protected API | 5000 |
| SDK host driver (observation-001) | `drivers/sdk_runner.py` | **started by the test** as a subprocess (`OC_DRIVER_PYTHON`) — the "host-side SDK driver" of the case | ephemeral |
| standalone Host Agent (dispatch/channel/role cases) | `drivers/host_server.py` | **started by the test** as a subprocess (`OC_DRIVER_PYTHON`); composed from `host_agent.service`/`host_agent.runtime` of the orchestration-center checkout; pilot mode (`--role-execution-mode pilot --deployment-environment testing`) for the role chain | ephemeral |
| deterministic chat stub (generation/query/channel cases) | `drivers/model_stub.py` | **started by the test** as a session-scoped subprocess (`OC_DRIVER_PYTHON`); the center's configured chat model endpoint | 18993 (`OC_MODEL_STUB_PORT`) |
| technical pilot instances (role chain) | the product's `samples/role_pilot/technical_server.py` | **started by the test** as a session-scoped subprocess (`OC_DRIVER_PYTHON -m samples.role_pilot.technical_server`); fixed executor reply + agent card at `/.well-known/agent-card.json` | 18991 / 18992 (`OC_TECHNICAL_PORT_A/B`) |
| domain agents | — | **never started** (the deterministic remote stub lives inside the SDK driver as a recording stub engine client with a fixed text reply; no mockagent process is needed) | — |

Startup order and readiness: center + registry up and mutually configured before the suite starts (probed implicitly by the login fixture and the registry listing); the batch-A session fixtures (chat stub, technical pilot instances) start once per session and stop at session teardown; other driver subprocesses are started per case and stopped in the case's cleanup step. The drivers need `workflow_engine` ≥ 0.1.2 (the `ExecutionReporter`/`load_psop(revision=)` contract) importable by `OC_DRIVER_PYTHON` — a stale 0.1.1 install makes the driver fail fast with an explicit message instead of silently skipping.

## Suite lifecycle

Setup phase:

1. `oc_env` (session, autouse): loads `e2e/.env`, validates `ORCHESTRATION_CENTER_URL`.
2. `oc_client` (session): login → Bearer token (or no-token when auth is disabled); read-only.
3. `external_token` / `ingest_credential` (session): minted lazily, read-only.
4. Per case: register the case's AgentCards → create the workflow → (driver cases) start the driver subprocess and poll `/__e2e/health` → drive the steps → assert → cleanup.

Teardown phase (per case, the CSV's final step): the sandbox cases keep their existing discipline; the new cases additionally delete execution records first (admin-gated `DELETE /rest/v1/orchestrate/execution-records/{id}`, re-query 404), stop driver subprocesses through `POST /__e2e/shutdown` (failure path: terminate by PID), remove disposable solution-package fixture files, and delete their workflows and cards as before. The `CleanupPlan` LIFO sweeper covers the failure path of every case.

Polling: every wait is a bounded poll (0.5–2 s interval) against a queryable resource — sandbox verifications (unchanged), driver health, report delivery (`reporter.await_delivery` inside the SDK driver with a 120 s budget), execution record visibility. No wall-clock value is ever asserted.

## Case behavior notes (new cases)

- **Response envelopes**: success uses `ok`/`created` (`{"code":200|201,...,"status":"success","data":…}`); business rejections via the app's `HTTPException` handler (`{"code":…,"message":…,"status":"error","data":null}`); an `HTTPException(detail={"code":…,"message":…})` puts the dict into `message` (`message.code`) — `sandbox-verify-015` and `role-catalog-001` assert exactly that shape. The CloudEvents ingest is the one API outside the envelope convention: success answers `200` with a plain `{execution_id, accepted, duplicates, contiguous_through, observed_through, missing_ranges}` body, and validation failures answer `application/problem+json` with `code` and `event_index` (`REVISION_NOT_FOUND` → 422, `INVALID_EXECUTION_START` → 422) — asserted verbatim by `execution-observation-002`.
- **Cursor semantics**: `cursor` in the events API is the run's *insertion* counter (committed order), not the event `seq`; paging stops when a page returns no rows (its `next_cursor` then equals the previous page's). `execution-observation-003` pages with `limit=2` from `after_cursor=0`, asserts the ordered raw stream matches the ingested fixture without duplicates, resumes the SSE stream with `Last-Event-ID` = the first page's `next_cursor`, and re-opens with the final cursor to get `204` + `X-Execution-Stream-State: complete` + `X-Execution-Cursor`.
- **Timeline projection**: `view=timeline` maps `step.started/finished` → `step_start/step_complete`, `task.started` → `task_request`, `task.progressed` (interaction `agent_call` sent/received) → `agent_request/agent_response`, `task.finished` → `task_response` (with `data.result.summary`), `execution.finished` → `complete`; `execution.started` and gap declarations are filtered out but still advance the cursor (an empty first timeline page with a non-zero `next_cursor` is valid).
- **Deterministic remote stub** (observation-001): the SDK driver's stub engine client records every logical task invocation and returns a fixed text reply, and mirrors the real `WorkflowEngineClient` interaction contract (emits `agent_request`/`agent_response` events carrying the reply) so the reply provably reaches the remote task's `task.finished` `result.summary`. The case asserts the stub recorded exactly one invocation; the card registration still exercises the registry coupling.
- **Signed dispatch chain** (dispatch-proof-001/002): `GET /rest/v1/orchestrate/execute?psop_id=` (SSE, read with a bounded curl budget) triggers the center's `OrchestrationEngine` to embed `__orch_center_dispatch__` (HMAC over the execution id with `OPENAN_CENTER_DISPATCH_KEY`) + `__orch_psop_revision__` + the `__orch_psop__` snapshot into the A2A Task-T message for the PSOP-declared `workflow_host`. The driver host (`HostAgentExecutor` with a fixed-reply ControlPoint) verifies and claims the proof, runs the snapshot, and records the raw request; the test replays the captured signed message under a fresh A2A envelope (fresh jsonrpc/message ids, same proof) and submits a credential-less snapshot, asserting both are rejected with a failed task status + SDK error event ("already received" / "PSOP snapshots require an authenticated center dispatch…") and that no second workflow execution happens. Center-signed runs are booked by the center (`GET /rest/v1/orchestrate/execution-records/{id}` shows one success record) and the independent observation events route answers 404 for the same id.
- **PSOP revisions** (psop-revision-001): revisions are published on every save while observation is enabled; R1/R2 are read back through `GET /api/v1/orchestrate/psop/{id}?revision=` (frozen definitions), an absent-but-valid revision answers 404, a malformed one 422, the unqualified read returns the current revision, and deleting the workflow makes the unqualified lookup 404.
- **BPMN export** (bpmn-export-001): the XML is parsed and compared structurally — one `bpmn:task` per step, exactly one `bpmn:exclusiveGateway` at the branch point, one `bpmn:sequenceFlow` per step edge, one `BPMNShape` per node and one `BPMNEdge` per flow; both routes answer `200 application/xml` with an inline `Content-Disposition` whose `filename*` is the RFC 5987 encoding of the PSOP name, and the unknown-id route answers the 404 error envelope with no XML body.
- **Solution packages** (solution-package-001): the disposable fixture is a copy of a bundled package record with a unique `pdf_filename`, placed as `<OC_SOLUTION_PACKAGES_DIR>/it-delete-001.json` by the case; DELETE removes the record file and the second DELETE answers the 404 envelope; the bundled 19 survive untouched (asserted against the pre-case baseline snapshot).
- **Role catalog** (role-catalog-001): the bundled `spg-v1.json` baseline (76 approved roles / 88 skills) is asserted from the API, the `catalog_version` parameter is an exact filter, and an unknown version answers the 422 error envelope with `message.code=CATALOG_VERSION_UNAVAILABLE`.
- **Pagination** (workflow-query-001): on an isolated (empty) PSOP store the CSV's exact assertions hold (five fixtures, two pages, `has_more` boundaries, empty page at offset 5, first page empty after deleting all five). On a shared store the case snapshots the pre-existing ids first and runs the equivalent anchored assertions (fixtures newest-first, pages disjoint, every fixture visited exactly once, tail shrinks after a delete, foreign set unchanged) — the deviation is logged so operators can tell which mode ran.
- **Role-bound sandbox** (sandbox-verify-015): a stored PSOP with a `binding=role` subtask (role name + skill taken from the loaded catalog, `role_version`, PSOP `catalog_version`) is refused `422` with `message.code=ROLE_SANDBOX_NOT_SUPPORTED`, `data=null`, before any verification is queued (the verification list stays at the baseline) and before the registry is consulted (at least one card is registered so the rejection cannot come from the empty-registry guard).
- **Unified generation** (workflow-generation-001/002): `POST /rest/v1/orchestrate/generate-psop` takes JSON `{source: intent|preflow, input, name, binding, catalog_version}` or multipart (`source=spg_pdf` + file + name). The model stub's drafts are two-step AllSuccess graphs whose tasks bind `agent=catalog role`, the skill resolved through the `capability:` marker in the intent text; the server strips its own fields (id/created_at/related_preflow/user_intent/source/creator/catalog_version and the task's binding/role_version/binding_group/task_id/status are re-derived) and the role binding removes the SelfLoop step type. A generation failure retries the model exactly once (the retry prompt appends `Correct the previous PSOP: `), which the cases assert through the stub's call counters. The SPG PDF source copies a bundled `IG1526A_*.pdf` under a unique name, links the stored package to the generated workflow, and both are deleted by the case. The refusal contract (002): unknown source and unavailable `catalog_version` are rejected *before* any model call (2 total calls for the whole case), while the invalid-binding fixture drives the retry pair; `RoleGenerationError` answers `422` with `detail` as `{"code","message"}`.
- **Ranked search** (workflow-query-002): the retrieval stub ranks candidate workflows by their name's first occurrence in the intent, so a naming intent with "secondary before primary" fixes the order deterministically; the public detail read of the first hit is matched field-by-field against the search summary and the full graph against the fixture definition.
- **Template library** (workflow-template-001): `POST /templates/{id}/import` returns a fresh uuid draft (201) that stays unpersisted (public read 404) until an explicit `POST /workflows {psop}` save (201, same id); the template name is compared against the listing summary (never hard-coded, it carries CJK text); after the edit + save both the current and the `?revision=`-pinned public reads show the new name and the changed task description with the DAG preserved; a later import still returns pristine template data; deleting the saved copy removes it from listing and detail while the template stays listed.
- **External authoring + reads** (api-channel-001): `POST /api/v1/orchestrate/sop` accepts JSON `sop_content` and a multipart text file (both store the deterministic two-step instance-bound graph; the SOP text and intent name the capability through the `capability:` marker), `/intent` authors from the intent text; public and internal reads return the same stored definition (id + name) with the revision on the public side; the unauthorized call answers 401 and the malformed one 422, neither storing anything; the internal `parse-pdf` returns PreFlow content and stores a readable solution package under the uploaded unique file name (the case's PDF copy and package record are deleted).
- **Retrieval + dispatch channel** (api-channel-002): the internal `retrieve-by-intent` (single result, `data=null` on no match) and `retrieve-topn-by-intent` (list, `[]` on no match) and the public `search` (list, `[]`) agree on the fixture for the matched intent. The matched external `execute` (Task-T) dispatches exactly once with the `__orch_psop__` snapshot in the A2A message metadata; the unmatched task answers `PSOP_NOT_FOUND` in the stream with zero dispatches and zero workflow creation. The intent-only internal `dispatch` (GET, `intent` + `agent_name`) sends no snapshot — the Host loads the PSOP itself through `OrchestrationWorkflowRepository` with `OPENAN_PSOP_ACCESS_TOKEN` = the test-minted account token, so the self-check exercises the real host→center read path — and the run is booked as a success record.
- **Confirmed role execution** (role-execution-001): `POST /rest/v1/orchestrate/role-execution/preview` (psop_id + scope) resolves the scoped instance (one candidate, `can_execute`, no issues) and exposes the `resolution_fingerprint`; it is read-only (no dispatch, no record). A controlled PSOP edit (new revision) invalidates the fingerprint: the stale confirm answers `200` SSE containing `RESOLUTION_MISMATCH` plus exactly one FAILED record that preserves the submitted `confirm_fingerprint`, with zero dispatches. The fresh fingerprint dispatches once through the pilot Host driver (`role_execution_mode=pilot`): the center signs `__orch_role_proof__` with `ORCH_ROLE_DISPATCH_KEY`, the Host bridges the card-declared `instance_skill_id`/`execution_skill` to an instance binding, the technical instance (the product's deterministic executor) returns its fixed reply, and the center books a success record carrying the confirmed fingerprint and the fixed technical result.
- **Dual-source observation** (execution-observation-004): the two `OPENAN_EXECUTION_HOSTS` entries pin disjoint psop_ids (`e2e-obs004-a/b`, published by the case under exactly those fixed ids); each source's batch is fully accepted (`{accepted, duplicates}`), the cross-source start answers `403 PSOP_FORBIDDEN` (problem+json) with no record and no events for the fresh id, and replaying each owner's original batch reports only duplicates with both record snapshots byte-identical to their pre-replay values.

## Running

Run from the repository root, **one feature directory per pytest invocation** (the conftest refuses to load when another package's `utils` is already imported):

```bash
cp e2e/.env.template e2e/.env     # fill real values on the test host
cd e2e

pytest orchestration-center/ -v                    # all cases applicable to this environment
pytest orchestration-center/ -m smoke              # the five P0 cases (PR gate)
pytest orchestration-center/ -m full               # everything the smoke gate leaves out
pytest orchestration-center/test_execution_observation.py -v       # single file
pytest orchestration-center/ -k execution_observation_001          # single case by docstring
pytest orchestration-center/ -m "P0 or P1"                          # priority filter
```

Serial execution only: no `pytest-xdist` (cases mutate shared state — the registry card set — and the empty-registry cases require a dedicated empty deployment). Minimal validation before delivery: `pytest orchestration-center/ --collect-only -q`.

## Labels

Every case carries (strict markers, registered in `conftest.py`):

| Dimension | Marker | Source |
| --- | --- | --- |
| feature | `orchestration-center` | module `pytestmark` |
| milestone | `26-winter` | per test function |
| Case ID | `FIT-orchestration-center-sandbox-verify-001` … `FIT-orchestration-center-role-execution-001` (33) | per test function, registered in `conftest.py::CASE_IDS` |
| environment | `with-workload-cluster` | module `pytestmark` |
| components | `registry-center` (every row) plus `host-agent`, applied at module level on the host-driving files (`test_execution_observation.py`, `test_dispatch_proof.py`, `test_api_channel.py`, `test_workflow_generation.py`, `test_role_execution.py` — plan §5.3 interpretation of the CSV `Component Deps`) | module `pytestmark` |
| priority | `P0` / `P1` / `P2` | per test function |
| execution | `smoke` (sandbox-verify-001/002, execution-observation-001, workflow-generation-001, role-execution-001) / `full` (the rest) | per test function |

## Known limitations

1. **Environment-provided services**: the package assumes a deployed, mutually configured OC + registry pair; it skips with an explicit reason when the URLs/tokens are unset.
2. **Shared registry state**: unchanged from the previous round — serial execution only; the empty-registry cases read only, using a pre-provisioned empty registry.
3. **Driver runtime**: observation-001 and the dispatch cases need `OC_DRIVER_PYTHON` + `OC_REPO_PATH` (a local orchestration-center checkout with `workflow_engine` ≥ 0.1.2 importable). On an environment that only exposes remote HTTP endpoints the driver cases skip with an actionable reason. The dispatch cases additionally require the center to run the same `OPENAN_CENTER_DISPATCH_KEY`.
4. **Ingest credential**: host-token mode requires the center's `OPENAN_EXECUTION_HOSTS` to list the test's `OPENAN_EXECUTION_SOURCE`; user-mode (the default) needs only the admin password. Bearer-mode centers without `OPENAN_EXECUTION_HOSTS` cannot ingest (observation disabled) — those cases skip.
5. **First-boot admin password**: configure a usable fixture account before starting E2E. The suite does not change it.
6. **Registry TLS**: unchanged (`REGISTRY_VERIFY_TLS=false` default for self-signed deployments).
7. **Sandbox server-side timeouts**: unchanged (60 s run budget, 180 s poll budget).
8. **Solution-package filesystem access**: the disposable fixture must be placed in the center's `solution_packages` directory; remote/K8s-only test hosts skip the case. The exact 19/20 counts additionally require the center's data root to be at its seeded baseline (asserted against the pre-case snapshot; deviations surface as failures with the observed baseline).
9. **Workflow pagination on shared stores**: exact CSV assertions require the isolated fixture documented in the case; on a shared store the anchored mode runs and logs the deviation.
10. **SSE reading**: the stream is read with a bounded curl budget; a completed execution's stream closes after catch-up (EOF), so no unbounded waits occur.
11. **Model-stub wiring**: the generation/query/channel cases assert the center really called the stub (call counters per route), so a mis-wired center (`LLM_CONFIG_FILE` unset or a different port) fails loudly instead of silently passing; the cases skip only when `OC_MODEL_STUB_PORT` is unset. The stub binds the fixed port 18993 on loopback — a colliding local service makes the session fixture fail fast.
12. **Role pilot shaping**: the role-execution chain needs the center's server.conf `role_registry_path` → `fixtures/role-registry-e2e.json` with `role_execution_mode=pilot` + `deployment_environment=testing`, and `ORCH_ROLE_DISPATCH_KEY` (≥ 32 bytes) shared by the center and the host driver; the environment provider applies this by env/server.conf shaping (backup → edit → restore; the local server.conf carries operator passwords and is never committed). The technical instances run the product's own sample server, so a checkout with `host_agent` importable by `OC_DRIVER_PYTHON` is required — on remote/K8s-only environments those cases skip with an actionable reason.
13. **Dual-source observation**: execution-observation-004 needs the center's `OPENAN_EXECUTION_HOSTS` pinned to the exact fixed psop ids `e2e-obs004-a/b` with the `token_env` names matching the test's `.env`; the source URNs must be `urn:openan:*`-style unique values. A single-source (or user-mode) center cannot serve the scoping contract — the case skips.
14. **Fixed technical reply assertions**: the terminal-record assertions match the product sample server's fixed reply text (`Technical RAN A` / `technical-a`), which is part of the committed deterministic contract of `samples/role_pilot/technical_server.py`; a product-side rename surfaces as a loud failure (by design — the e2e contract tracks the sample).
