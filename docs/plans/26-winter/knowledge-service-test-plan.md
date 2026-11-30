# Knowledge Service Test Plan

> Version: v0.2 (Draft for review) | Date: 2026-11-24 | Author: sunyi | Review status: Pending review
> Related feature proposal: [integration-test#21](https://github.com/project-openan/integration-test/issues/21) (feature and handover) | Version milestone: `26-winter` (OpenAN 26.12)
> Archive path: `docs/plans/26-winter/` (merged via PR after review approval)

---

## 1. Overview

### 1.1 Purpose

Knowledge Service is the knowledge engineering service of OpenAN 26.12. It ships a FastAPI backend, a Vue 3
studio frontend, and a four-service Compose deployment — one Compose project holding PostgreSQL + pgvector, OpenSearch, backend and web. This plan
verifies that the service **integrates correctly with its data stores, its model endpoints, and its own
frontend** in the release environment, and that it meets the Feature Integration Test (FIT) entry and exit
quality requirements in Framework §8.

The object of verification is the behaviour that only appears once the real components are wired together:
real PostgreSQL/OpenSearch round trips, background ingestion tasks observed through their state machine,
streaming answers through the web proxy, and the end-user critical path from "create a knowledge base" to
"get a citation-backed answer".

### 1.2 Scope

**In scope** (aligned with the integration testing boundaries in Framework §5.2):

- Cross-module API calls and cross-service data flows inside the knowledge service: knowledge base management,
  document ingestion (parse → split → embed → index), chunk retrieval, retrieval orchestration, chat with
  evidence, graph knowledge bases, model management
- Retrieval workflow lifecycle: canvas draft → validate → publish → consumed by chat; draft vs re-publish semantics
- End-user critical paths on the deployed instance, exercised through the UI where the UI adds behaviour
  (SSE rendering, evidence panel, canvas editing) and through the HTTP API otherwise
- Model management: registration, connectivity test, default-model selection, enable/disable
- Deployment path of the Compose project: startup ordering, health probes, volume persistence across restart,
  and the documented upgrade path from the base-edition database
- Model credential masking in API responses and encryption at rest with `RKB_SECRET_KEY`

**Out of scope**:

- Boundary conditions of individual functions
- Exception and negative-path scenarios (malformed input, missing parameters, dependency outage, corrupted or
  oversize uploads)
- Authentication and session management
- Pure UI layout, styling, and visual design review (frontend manual/UI automation)
- Large-scale performance benchmarks and 7×24 h stability runs (specialized test plans; this plan only records
  key-path latency observations as a regression baseline)
- The upstream Co-Knowledge feature set that is not exposed in this repository, and defects inside the
  third-party model provider registered by the deployment
- PostgreSQL, OpenSearch, and pgvector internals: they are dependencies, tested through the service surface

### 1.3 References

| Document | Link/Path |
|------|----------|
| OpenAN Integration Testing Process and Framework | `docs/OpenAN Integration Testing Process and Framework.md` |
| Feature proposal | [integration-test#21](https://github.com/project-openan/integration-test/issues/21) — Knowledge Service feature and handover |
| Knowledge Service README (API surface, deployment, FAQ) | `knowledge-service-main/README.md` |
| Compose project definition | `knowledge-service-main/deploy/docker-compose.yml` |
| Environment variable contract | `knowledge-service-main/deploy/.env.example` |
| Test case table field rules | `testcases-template-fields.md` |
| Test checklist | `openan-test-checklist.md` |

---

## 2. Objects Under Test

| Component | Repository | Version/Build | Test Layer | Notes |
|------|------|----------|----------|------|
| Knowledge Studio backend | `knowledge-service` (`backend/`) | Python 3.11, FastAPI | FIT | HTTP endpoints across 9 domains: knowledge base, directory/document, chunk, graph, workflow, chat/trace, model, operator, system |
| Knowledge Studio web | `knowledge-service` (`frontend/`) | Vue 3 + Element Plus, Node.js 22 | UI + FIT | 5 workspaces: document KB, graph KB, retrieval orchestration, chat, model management |
| PostgreSQL + pgvector | `pgvector/pgvector:0.8.7-pg16` | image tag pinned in Compose | FIT dependency | Business data and chunk vectors; volume `pgdata` |
| OpenSearch | `openan/knowledge-opensearch:2.19.6-ik` | image tag pinned in Compose | FIT dependency | Keyword index; requires `vm.max_map_count >= 262144`; volume `osdata` |
| Graph extraction operators | `deploy/operators/general-graph-extract`, `professional-graph-extract` | in-repo packages | FIT dependency | Pluggable packages: `config.json` + `graph_extract.py` |
| Local file storage | `RKB_STORAGE_BACKEND=local` | `/data/kb` in container | FIT dependency | Volume `kbdata`; source documents and parsed artefacts |
| Model endpoints | External, OpenAI-compatible; endpoint supplied by the deployment | provider-managed | SIT dependency | Three kinds: LLM, Embedding, Reranker; external dependency, judged on the service's own behaviour |
| Deployment | `knowledge-service-main/deploy/` | Docker Compose v2, 4 services + 4 volumes | Deployment testing | Ports 8080 (web) and 8091 (backend) |

---

## 3. Test Strategy

### 3.1 Test Layers

| Layer | Executor | Scope |
|------|--------|------|
| FIT | Feature WG | Integration correctness across backend ↔ PostgreSQL/pgvector ↔ OpenSearch ↔ operator packages ↔ web, through both HTTP and UI |
| SIT | Integration Testing WG | Release-level end-to-end closed loops with a real external model, plus deployment/upgrade paths |

### 3.2 Test Types

Aligned with Framework §10; checked for this feature:

- [x] Functional testing (API integration, ingestion-to-retrieval data flow, workflow publication chain)
- [ ] Exception testing
- [ ] A2A-T protocol testing — not applicable (the service exposes no A2A-T surface)
- [x] Performance testing (key-path latency: `POST /retrieval`, first SSE token on `POST /query`, ingestion
      throughput for a 300 KB DOCX) — observation and regression baseline only
- [x] Stress/capacity testing (limited: concurrent uploads and concurrent chat sessions at small scale)
- [ ] Long-duration stability testing (7×24 h)
- [ ] Reliability/fault injection
- [x] Security testing (model credential masking in API responses, encryption at rest)
- [x] Compatibility testing (8 supported input formats `txt`, `md`, `docx`, `html`, `xlsx`, `csv`, `pptx`,
      `pdf`; browser compatibility limited to current Chrome/Edge)
- [x] Deployment mode testing (Offline Compose only: startup order, health probes, volume persistence,
      `down` vs `down -v`, documented base-edition database upgrade sequence)

### 3.3 Test Method

- Real-environment execution: FIT runs against the deployed four-service instance. Services under test are **not**
  mocked at the integration layer.
- LLM dependency handling: cases run against the model endpoint registered in the deployment and assert only
  deterministic properties — HTTP status, response schema, presence of evidence and citation fields, document
  and task state transitions, SSE event framing — **never model-generated text**.
- Sample data: generated from fixtures in `e2e/knowledge-service/fixtures/`, one file per supported format.
  Retrieval ground truth uses a sentinel sentence present in exactly one fixture document, so hit/miss is
  deterministic.
- Prohibitions: no sleep-based synchronization (poll document/task state with a bounded retry helper); no shared
  mutable state between cases (each case creates its own knowledge base with a unique name prefix and tears it
  down); no missing assertions (log-only steps are rejected at review).

### 3.4 Automation Strategy

- 100% of P0/P1 cases automated and repeatable, executed by script:
  - `e2e/knowledge-service/run_smoke.sh` — health, option lists and file-size limits; creates nothing, suitable
    for a PR gate
  - `e2e/knowledge-service/run_fit.sh` — boots a session, runs the FIT suite, writes JUnit XML and archives the
    failure context
  - `e2e/knowledge-service/run_sit.sh` — brings up a dedicated deployment (its own Compose project), runs the SIT cases, tears it down
  - `e2e/knowledge-service/tests/` — pytest + `httpx`, one module per topic, fixtures for session creation and
    resource cleanup
- Execution layering by pytest marker: `p0` (core path, in every FIT run) / `p1` (major functionality) /
  `p2` (concurrency and observability) / `sit` (deployment layer, own Compose project only)
- Test data lifecycle is automated: each case creates resources named `FIT-<case-id>-<random>` and deletes
  them in teardown. **Only resources created by the test account are ever deleted** — see §6.3.
- Failed cases archive the failing request/response pair, the traceback and the captured output under
  `e2e/knowledge-service/reports/failures/`.

---

## 4. Test Scenarios

| Scenario ID | Scenario Description | Components | Priority | Notes |
|---------|---------|----------|--------|-------|
| SCN-knowledge-service-001 | Document ingestion closed loop: create KB → upload → parse → split → embed → index → status 可用 → chunks visible → original downloadable | backend, postgresql, opensearch, web, embedding model | P0 | Core path; the whole feature depends on it |
| SCN-knowledge-service-002 | Retrieval orchestration and publication: canvas Query → Hybrid Search → Rerank → save draft → validate → publish → flow selectable in chat; edit → save draft only → re-publish takes effect | backend, web | P0 | Draft/publish divergence is the highest-risk state bug |
| SCN-knowledge-service-003 | Chat closed loop with evidence: select a published flow → ask the sentinel question → SSE stream completes → answer cites the fixture document → evidence panel and trace record populated | backend, web, LLM, reranker | P0 | Assert structure and trace, never answer text |
| SCN-knowledge-service-004 | Graph KB extraction loop: create graph KB → bind ontology template → submit extraction from a document → status transitions → entities/relations queryable → edit → export | backend, postgresql, opensearch, operator package, web | P0 | Operator packages are the integration seam |
| SCN-knowledge-service-005 | Directory and document management: create nested directories → move a document between directories → rename → delete → download original → slice pagination | backend, web | P1 | `parentId`/`parentPath` consistency |
| SCN-knowledge-service-006 | Model management: register LLM/Embedding/Reranker → connectivity test → set the default → enable/disable → the default model is consumed by retrieval and chat | backend, web, external model | P0 | Credential masking is verified here |
| SCN-knowledge-service-007 | Multi-format parsing matrix: the 8 supported formats ingest to 可用 with non-zero chunks and retrievable content | backend | P1 | README documents 3 formats; the code implements 8 |
| SCN-knowledge-service-008 | Deployment and persistence: cold `up --wait` → both health probes `ok` → upload and index data → restart the deployment → data intact → `down` keeps volumes, `down -v` clears them | deploy, all services | P0 | SIT layer, destructive (`down -v` wipes volumes): own Compose project only |
| SCN-knowledge-service-009 | Direct retrieval API contract: `POST /retrieval` with `type` 0/1, `top_k` bounds and `priority` grouping returns a stable response schema | backend | P1 | Frozen contract for external callers |
| SCN-knowledge-service-010 | Concurrency and capacity: N concurrent uploads into one KB, M concurrent chat sessions → no task loss, no cross-talk in SSE, queue depth observable | backend, postgresql, opensearch | P2 | Small scale (N = M = 5); exposes pool/queue limits |
| SCN-knowledge-service-011 | Observability: query traces listable and inspectable per conversation, backend logs correlate by the request id | backend, web | P2 | Needed to debug failures afterwards |

---

## 5. Test Case Design

### 5.1 Numbering Rules

- FIT cases: `FIT-knowledge-service-<topic>-<number>`
- SIT cases: `SIT-knowledge-service-<number>`

Topics in use: `kb`, `dir`, `doc`, `graph`, `flow`, `chat`, `model`, `retrieval`, `ops`, `sys`, `perf`, `obs`.

### 5.2 Priority Definitions

| Priority | Definition | Pass Rate Requirement |
|--------|------|-----------|
| P0 | Blocks the core closed loop (KB → ingestion → publish → chat) or the deployment itself | 100% (TRR entry and release gate) |
| P1 | Major functionality impaired but with workarounds | 100% |
| P2 | General scenarios | ≥80% |

### 5.3 Label Dimensions

Every case carries its identity in code: the case ID as the first token of the test docstring, the priority as
a pytest marker, and the module as the topic. A single case is selected with `-k`, a whole priority band with
`-m`.

### 5.4 Case Table

Cases are carried in a 16-column CSV archived in the same directory as this plan:
`docs/plans/26-winter/testcases-knowledge-service.csv`. P0/P1 cases must have the requirement link (issue)
filled in to support requirement coverage traceability. The column currently carries the feature issue
`https://github.com/project-openan/integration-test/issues/21`; the module-side requirement issue does not
exist yet (`#21` records it as tracked in the Requirement Proposal, row 31), and its link is to be prepended
as `requirement;feature` once the module repository is created. See
[Test Case Table Field Description](testcases-template-fields.md) for field filling rules and
[testcases-template.csv](testcases-template.csv) for the template.

### 5.5 Case Design Requirements

- Every case includes preconditions, steps, per-step assertions, and a teardown that deletes only the resources
  it created (knowledge base, documents, workflows, graph KBs, models) — see §6.3 for the shared-environment rule
- Cases are independently repeatable; execution order must not matter. Asynchronous steps poll state
  (`document.status`, task status) with a bounded timeout instead of sleeping
- Session-level fixtures are limited to read-only configuration (login state, model list, and an existing
  published workflow when a case needs a stable consumer)
- Every LLM-touching case asserts only status codes, schemas, state transitions, and non-empty evidence —
  never generated text

---

## 6. Test Environment and Data

### 6.1 Environment Topology

| Item | Value |
|----|-------|
| Deployment mode | Offline Compose (single host, Docker Compose v2 with `up --wait` support) |
| Services | `postgresql` (pgvector 0.8.7-pg16), `opensearch` (2.19.6-ik), `backend` (FastAPI, :8091), `web` (nginx + Vue build, :8080) |
| Volumes | `pgdata`, `osdata`, `kbdata` (documents under `/data/kb`), `rkbdata` (logs, runtime files) |
| Host requirement | Linux, `vm.max_map_count >= 262144` for OpenSearch |
| Client requirement | Python 3.11 for automation, `curl`, Chrome/Edge for UI checks |
| Environment provider | Integration Testing WG |

### 6.2 Dependent Services

| Dependency | Configuration | Notes |
|------|---------|------|
| LLM endpoint | Registered in model management, or `GENERATION_GATEWAY_URL` / `GENERATION_MODEL` in `.env` | Required to generate answers |
| Embedding endpoint | Registered in model management, or `MODEL_GATEWAY_URL` / `EMBEDDING_MODEL` / `EMBEDDING_DIMENSION` | Required for ingestion; the embedding dimension must match the knowledge base |
| Reranker endpoint | Registered in model management, or `RERANK_URL` / `RERANK_MODEL` | Required only when a flow contains a rerank node |
| Local file storage | `RKB_STORAGE_BACKEND=local`, `/data/kb` | Volume `kbdata` |
| Image registry | Not needed for an already-built deployment; needed for `--build` | Offline install requires pre-pulled images |

### 6.3 Test Data

Fixture set in `e2e/knowledge-service/fixtures/`, one file per supported format:

| Fixture | Purpose |
|------|------|
| `sentinel.md` | Contains the sentinel sentence `测试环境的归档周期为 30 天`; ground truth for retrieval hit/miss |
| `plain.txt`, `page.html`, `table.xlsx`, `table.csv`, `slides.pptx`, `manual.pdf`, `report.docx` | One per format, small and valid; `report.docx` also carries a merged-cell table (a known parser hot spot) |
| `large.docx` (~300 KB, ~5 000 characters) | Throughput and timeout observation |
| Ontology template JSON | Graph extraction input; also used to seed `graph-schemas` |

**Environment isolation rule.** The test environment may already hold data that this suite did not create.
The suite therefore:

1. only reads pre-existing resources and never mutates or deletes them;
2. creates everything it needs under the name prefix `FIT-` with a random suffix;
3. deletes **only** resources matching its own prefix that it created in the current run.

### 6.4 Environment Variables

See `e2e/.env.template`; variables introduced by this plan must be synchronized there and documented in
`e2e/knowledge-service/README.md`.

| Variable | Purpose |
|------|------|
| `KS_BASE_URL` | Web origin, e.g. `http://localhost:8080` (API is the same-origin proxy path) |
| `KS_API_URL` | Optional direct backend origin, e.g. `http://localhost:8091` |
| `KS_ADMIN_USERNAME`, `KS_ADMIN_PASSWORD` | Test account; read from the environment, never committed |
| `KS_EXPECT_VOLUME_DATA` | Set when the run must verify persistence across a restart |
| `KS_MODEL_MODE` | `real`, the model strategy used by this run |
| `KS_POLL_TIMEOUT_S` | Bounded wait for document/task state transitions (default 180) |
| `KS_LOG_FILE` | Optional path to the backend log, used by the request-id correlation case |
| `KS_RUN_ID` | Optional run marker; defaults to a random four-character suffix |

Deployment-side variables (`POSTGRES_PASSWORD`, `RKB_DB_PASSWORD`, `RKB_SECRET_KEY`, `RKB_ADMIN_PASSWORD`,
`AUTH_MODE`, `WEB_PORT`, `KNOWLEDGE_BASE_PORT`, `EMBEDDING_MODEL`, `EMBEDDING_DIMENSION`, `RKB_STORAGE_BACKEND`)
are owned by the deployment, documented in `deploy/.env.example`, and must not be hardcoded in test code.

---

## 7. Entry and Exit Criteria

| Gate | Criteria | Source |
|------|------|------|
| TRR entry (into FIT) | P0/P1 pass rate = 100%, P2 ≥ 80%, the Compose deployment starts with both health probes returning `ok`, at least one model endpoint reachable | Framework §8.1 |
| FIT exit | Overall pass rate ≥ 95%, failed cases archived as issue + `skip-temporarily`, key-path latency not lower than the previous baseline, report reviewed by the Integration Testing WG | Framework §8.2 |
| SIT exit / release entry | SIT pass rate = 100% with no skips, no open P0 (P1 only with a documented workaround), install/restart/persistence and the base-edition DB upgrade sequence all passed | Framework §8.3 |

---

## 8. Defect Management

- Severity classification and SLA per Framework §9.1 (P0: 24 h response, fixed in the current release; P1:
  3 business days; P2: next release; P3: scheduled as needed)
- Failed cases are archived as issues with the request/response pair, the document/task state at failure,
  container logs, and the fixture that triggered them
- Defects caused by the external model provider are filed with the observation evidence but are not counted
  against the service's pass rate
- Fix PRs must add regression cases and rerun all FIT cases for the feature

---

## 9. Schedule and Responsibilities

| Milestone | Date | Owner | Deliverable |
|------|------|--------|--------|
| Test plan review approved | 2026-11-27 | sunyi | This plan merged into `docs/plans/26-winter/` |
| Case writing completed | 2026-12-04 | sunyi | Case CSV + automation code |
| TRR review | 2026-12-08 | Li Mengdi (Integration Testing WG) | TRR conclusion (Test Checklist Chapter 1) |
| FIT completed / report review | 2026-12-18 | sunyi | Test report `docs/reports/26-winter/` |

## 10. Risks and Mitigations

| Risk | Impact | Mitigation |
|------|---------|---------|
| External model endpoint instability causing case flakiness | Pass-rate fluctuation, false defects | Deterministic assertions; bounded retries; re-run after recovery |
| The environment may already hold data this suite did not create | Accidental data loss, polluted assertions | Name-prefix isolation, read-only treatment of pre-existing resources, delete only self-created resources |
| LLM answers are non-deterministic | Unstable assertions | Never assert generated text; assert schema, state, evidence presence, trace fields |
| Ingestion is asynchronous with long tails (large DOCX) | Flaky timeouts | Bounded polling with configurable `KS_POLL_TIMEOUT_S`; large-file cases carry `p1` and stay out of the smoke gate |
| README claims 3 input formats while the code implements 8 | Wrong test scope, missed coverage | Multi-format matrix is an explicit scenario (SCN-knowledge-service-007); the documentation gap is reported as a defect |
| Graph extraction depends on an operator runtime the image may not carry | No graph can be produced, so the graph domain cannot be accepted and the graph query/export cases skip | Assert the extraction contract in `graph-002`, record the operator failure as a defect, and keep `graph-003`/`graph-004` skipped with that reason until extraction works |
| OpenSearch memory settings missing on a fresh host | The deployment fails to start, FIT blocked | `vm.max_map_count` pre-check in the run script, documented in §6.1 |
| Model credential handling regressions | Secret leakage in logs or API responses | Security cases assert credentials are masked in list responses and unreadable at rest without `RKB_SECRET_KEY` |
| Draft/publish divergence in the flow editor | Chat silently uses stale configuration | Explicit re-publish cases (SCN-002) plus a trace assertion that the published version is the one executed |
| Requirement scope is tracked in one issue (`integration-test#21`) rather than one issue per scenario | A single link cannot show which scenario is short of coverage | Every case row links `#21` and carries its `SCN-knowledge-service-0NN` id in `Notes`, so coverage is counted per scenario and the issue stays the single entry point |

---

## 11. Deliverables and Archive

| Deliverable | Archive Path |
|--------|---------|
| Test plan (this document) | `docs/plans/26-winter/` |
| Case table CSV (35 FIT + 2 SIT rows) | `docs/plans/26-winter/testcases-knowledge-service.csv` |
| Test code (script-executable) | `e2e/knowledge-service/` (`run_smoke.sh`, `run_fit.sh`, `run_sit.sh`, `tests/`, `fixtures/`) |
| Test report | `docs/reports/26-winter/` (template: [test-report-template.md](test-report-template.md)) |

---

## Appendix

- Test Checklist: `../../docs/openan-test-checklist.md`
- Framework document: `../../docs/OpenAN Integration Testing Process and Framework.md`
