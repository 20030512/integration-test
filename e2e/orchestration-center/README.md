# orchestration-center Automated Tests

This directory is the automated test package for the `orchestration-center` module (profile: **pytest + pytest-asyncio + httpx**), verifying the 26-winter **sandbox verification** capability: a stub-based dry run that validates PSOP structure, reachability, context passing and stub contracts against a real Registry Center, without contacting real agents.

> Scope boundary: cross-module calls between `orchestration-center` and `registry-center` (AgentCard registration, listing, resolution) and the sandbox dry-run lifecycle over the internal API. Module-internal unit tests stay in the `orchestration-center` repository; DFX probes and role-based orchestration are out of scope this cycle (test plan §1.2).

Source case table: `docs/plans/26-winter/testcases-orchestration-center.csv` (14 reviewed cases, all `Automatable=Yes`).
Test plan: `docs/plans/26-winter/orchestration-center-test-plan.md`.

## Test scope

All 14 `sandbox-verify` cases are automated here (P0 2 / P1 7 / P2 5 — matching the plan §5.2 distribution).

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

### By test file

| File | Covered case IDs | Responsibility |
| --- | --- | --- |
| `test_sandbox_verify.py` | sandbox-verify-001 … 014 (all) | The 14 FIT cases; shared flows live in `utils/` |

## Directory structure

```text
e2e/orchestration-center/
├── README.md               # this file (orchestration doc)
├── conftest.py             # env load, marker registration, OC login session, empty-registry save/restore
├── utils/
│   ├── __init__.py
│   ├── env.py              # e2e/.env loading + typed accessors
│   ├── oc.py               # OC API client: login, workflows CRUD, sandbox run/poll/report/events, templates
│   ├── registry.py         # Registry API client: AgentCard register/list/delete
│   └── psops.py            # PSOP JSON fixtures, AgentCard JSON fixtures, stub template payloads
└── test_sandbox_verify.py  # the 14 cases (file header maps case IDs)
```

Each test function's docstring first line carries the stripped case ID (e.g. `FIT-orchestration-center-sandbox-verify-001: …`), so a failure traces back to the CSV row.

## fixtures / test data

All fixtures are generated at runtime and deleted by each case's cleanup step — no fixture is committed with real credentials.

1. **OC session** (`oc_client`, session-scoped, read-only): `POST /rest/v1/orchestrate/auth/login` with `admin` + `ORCH_ACCESS_PASSWORD`. Handles three deployments: auth disabled (`auth_required=false` → no token), file/DB mode (session cookie → `Authorization: Bearer <token>`), and first-boot forced password change (`must_change_password=true` → `POST /auth/change-password` to `<password>1aA!`, then re-login). A failed login skips the suite with an explicit reason.
2. **AgentCard fixtures** (`utils/psops.py`): sandbox cards `agent-a`/`agent-b` (Task-T extension, skills `skill-a`/`skill-b`, organization `e2e-orchestration-center`, unreachable A2A URLs on purpose — the dry run must prove no real agent is contacted), plus the reserved empty-registry probe identity `it-org`/`it-empty-probe` that is never registered.
3. **PSOP fixtures**: linear 2-step, parallel 2-branch + SelfLoop merge, cyclic, missing-agent, isolated-step, single-step two-subtask, and the unsaved editor snapshot `draft-workflow-001`.
4. **Stub template fixtures**: step-scoped (`step` + `subtask_index`), agent-scoped, invalid-field, out-of-range `delay_ms`, the five-entry specificity ladder (generic / `card_name` / `agent` / `agent`+`skill` / `step`+`subtask_index`), and 200/201-entry boundary lists.
5. **`empty_registry` fixture** (cases 009/010): saves the currently registered cards, deletes them to establish the case's documented precondition (an empty agent store), and **restores the exact saved cards in teardown** — the shared environment is left as found even when the case fails. The Host Agent card, if registered, is part of this save/restore set.

## Environment variables

All loaded from the repo-root `e2e/.env.template` (copy it to `e2e/.env` locally; **never commit `.env` to git**; new variables are synced to the template and registered in the table below):

```bash
# Orchestration Center under test (backend; the plan's FIT contract is plain http)
ORCHESTRATION_CENTER_URL=http://127.0.0.1:5001
ORCH_ACCESS_PASSWORD=
# Registry Center under test (token-protected /rest/v1/registry-center/*)
REGISTRY_CENTER_URL=https://127.0.0.1:5000
REGISTRY_ACCESS_TOKEN=
# TLS verification for the registry endpoint; false matches the repo-wide
# "curl -k" convention for self-signed test deployments, true verifies (pair with REGISTRY_CA_CERT)
REGISTRY_VERIFY_TLS=false
```

| Variable | Purpose | Default behavior |
| --- | --- | --- |
| `ORCHESTRATION_CENTER_URL` | OC base URL for every internal-API step | Cases skip (`ORCHESTRATION_CENTER_URL is not set`) |
| `ORCH_ACCESS_PASSWORD` | Admin password for `POST /rest/v1/orchestrate/auth/login` (file mode: `access_password`; deployed stack: the wizard admin password) | Login failure skips the suite with the server's message; on a first-boot forced change the client rotates to `<password>1aA!` automatically |
| `REGISTRY_CENTER_URL` | Registry base URL for direct AgentCard register/list/delete | Cases skip (`REGISTRY_CENTER_URL is not set`) |
| `REGISTRY_ACCESS_TOKEN` | Bearer token for `/rest/v1/registry-center/*` (the same token `orchestration-center` itself consumes via its `agent_registry.token_env`) | Card-registering cases skip (`REGISTRY_ACCESS_TOKEN is not set`) |
| `REGISTRY_VERIFY_TLS` | `false` disables server-certificate verification for the registry client (self-signed deployments); `true` enables it | `false` (repo-wide convention for test HTTPS endpoints) |

> The plan §6.4 names `OC_BASE_URL` / `REGISTRY_BASE_URL` / `OC_ACCESS_TOKEN`; this package reuses the pre-existing template names above instead of duplicating variables for the same endpoints. No OC token variable is needed — the suite logs in and mints its own session.

## Cross-component topology

| Service | Source | Startup method | Port |
| --- | --- | --- | --- |
| orchestration-center | `project-openan/orchestration-center` | deployed by the environment (K8s Helm or compose); `persistence_mode=file`, `agent_registry_url` → registry | 5001 |
| registry-center | `project-openan/registry-center` | deployed by the environment; token-protected API | 5000 |
| domain agents | — | **never started** (sandbox dry run uses in-process generated stubs) | — |

Startup order and readiness conditions: both services must be up and mutually configured (`agent_registry_url`, `REGISTRY_ACCESS_TOKEN` exported to the OC process) **before** the suite starts — the package does not deploy them (Framework §5.1: FIT runs on the real environment). Readiness is probed implicitly by the login fixture and by the registry listing; a failed login/listing skips with the endpoint's error rather than fabricating a deployment.

## Suite lifecycle

Setup phase:

1. `oc_env` (session, autouse): loads `e2e/.env`, validates that `ORCHESTRATION_CENTER_URL` is set (skip otherwise).
2. `oc_client` (session): login → Bearer token (or no-token when auth is disabled); never mutates state.
3. Per case: register the case's AgentCards → create the workflow via `POST /rest/v1/orchestrate/workflows` → run → poll → assert → cleanup (the CSV's final step).

Teardown phase (per case, in the CSV's final step):

- `DELETE /rest/v1/orchestrate/sandbox/verifications/{id}` (asserts `data.deleted`),
- reset saved templates with `PUT /sandbox/templates/{workflow_id}` body `[]` (asserts `template_count=0`, template cases only),
- `DELETE /rest/v1/orchestrate/workflows/{workflow_id}` (re-query returns 404),
- deregister every card the case registered (detail GET returns 200 with an empty `agentCards` list).

Cases 009/010 additionally restore the pre-existing registry cards in the `empty_registry` fixture teardown (LIFO, try/finally), so the Host Agent registration survives the suite.

Polling: every wait uses a bounded poll (2 s interval, 180 s deadline ≈ 3× the server's `sandbox_run_timeout_seconds=60` default) against `GET /rest/v1/orchestrate/sandbox/verifications/{id}`; no wall-clock value is ever asserted, and the poll raises with the last observed status when the deadline expires.

## Running

Run from the repository root, **one feature directory per pytest invocation** (every feature package exposes a top-level `utils` package; the conftest refuses to load when another package's `utils` is already imported):

```bash
cp e2e/.env.template e2e/.env     # fill real values on the test host
cd e2e

pytest orchestration-center/ -v                    # all cases applicable to this environment
pytest orchestration-center/ -m smoke              # the two P0 cases (PR gate)
pytest orchestration-center/ -m "not slow"         # local self-check
pytest orchestration-center/test_sandbox_verify.py -v                  # single file
pytest orchestration-center/ -k sandbox_verify_001                     # single case by docstring
pytest orchestration-center/ -m "P0 or P1"                             # priority filter
```

Serial execution only: no `pytest-xdist` (cases mutate shared state — the registry card set — and the empty-registry cases rely on it). Minimal validation before delivery: `pytest orchestration-center/ --collect-only -q` (all 14 cases discovered).

## Labels

Every case carries (strict markers, registered in `conftest.py`):

| Dimension | Marker | Source |
| --- | --- | --- |
| feature | `orchestration-center` | module `pytestmark` |
| milestone | `26-winter` | per test function |
| Case ID | `FIT-orchestration-center-sandbox-verify-001` … `014` | per test function, registered in `conftest.py::CASE_IDS` |
| environment | `with-workload-cluster` | module `pytestmark` |
| components | `registry-center` (every row's Component Deps) | module `pytestmark` |
| priority | `P0` / `P1` / `P2` | module `pytestmark` (P0 file-level for the two smoke cases, per-function otherwise) |
| execution | `smoke` (001, 002) / `full` (the rest) | per test function |

## Case behavior notes

- **Response envelopes**: success uses `ok`/`created` (`{"code":200|201,"status":"success","data":…}`); business rejections go through the app's `HTTPException` handler (`{"code":<status>,"message":<detail>,"status":"error","data":null}`) — case 010 asserts exactly this envelope for the `404 "No available agents found"` rejection from `get_agent_cards()` (`orchestrate/server/response_utils.py`).
- **Template dual contract** (case 006): `PUT/GET /sandbox/templates/{workflow_id}` persists templates, but a run only applies the `templates` array of the **request body** — both behaviours are asserted so the actual contract is locked.
- **Registry detail GET on a missing card** answers `200` with an empty `agentCards` list (not 404); every card-deregister cleanup asserts that shape.
- **Deterministic assertions only**: HTTP status codes, envelope fields, report field values (`verdict`, `mode`, `verification_scope`, `route_policy`, `execution_path`, `context_trace`, `stub_interactions`, `static_checks`, `risks`, `suggestions`), event type sequences. LLM-generated text is never asserted; stub `response_text` is only asserted where the template rendered it from whitelisted variables.
- **Cases 009/010** run against the `empty_registry` fixture (see fixtures §5): the case bodies assert the empty collection and the deterministic 404 rejection, and the teardown restores the environment's own cards.

## Known limitations

1. **Environment-provided services**: the package assumes a deployed, mutually configured OC + registry pair; it does not install or start them (skip with an explicit reason when the URLs/tokens are unset).
2. **Shared registry state**: cases register and deregister cards in the shared registry; parallel execution with another feature package or with `xdist` is not supported. The empty-registry cases save and restore the pre-existing card set so a FIT run leaves the environment as found.
3. **First-boot admin password**: on a freshly deployed stack the first login forces a password change; the client rotates the password to `<ORCH_ACCESS_PASSWORD>1aA!` and continues (the same documented flow as `e2e/openan-installation/utils/oc_auth.py`). Operators who pre-change the password should set `ORCH_ACCESS_PASSWORD` to the final value.
4. **Registry TLS**: `REGISTRY_VERIFY_TLS=false` (default) disables server-certificate verification, matching the repo-wide convention for self-signed test deployments; production-grade verification requires `true` plus `REGISTRY_CA_CERT`.
5. **Sandbox server-side timeouts** (`sandbox_run_timeout_seconds=60`, `sandbox_max_concurrent_runs=4`) are code defaults absent from `server.conf.example`; slow environments produce `status=timed_out` instead of a verdict. Cases poll with a bounded budget (180 s) and fail with the last observed status rather than hanging.
