# integration-test

The OpenAN integration-test repository serves as the central hub for end-to-end integration testing, housing test plans, execution cases, evaluation reports, and domain-specific testing skills. The governing baseline is the OpenAN Integration Testing Process and Framework (see `docs/OpenAN Integration Testing Process and Framework.md`).

> New here? Start with the **[OpenAN Test Guide — Getting Started](docs/getting-started.md)** to walk through the test workflow step by step.

## Directory Structure

```
integration-test/
├── e2e/                              # Backend integration tests (pytest)
│   ├── framework/                    # Shared capabilities: K8s client, env loading, utilities
│   ├── <feature>/                    # One directory per feature (e.g., registry-center, orchestration-center)
│   │   ├── test_<feature>_api.py
│   │   ├── test_<topic>.py
│   │   ├── system-integration/       # System-level integration cases for this feature
│   │   │   └── test_<scenario>.py
│   │   └── utils/  static/
│   └── .env.template                 # Environment variable contract template (only the template is kept in the repo; committing .env is prohibited)
├── e2e-frontend/                     # Frontend UI automation (Playwright, optional)
├── docs/
│   ├── templates/                    # Test plan / case table / test report templates
│   ├── plans/<version>/              # Test plan archive
│   └── reports/<version>/            # Test report archive
└── README.md
```

## Case Naming and Labels

- Case ID: `FIT-<feature>-<topic>-<number>` (e.g., `FIT-orchestration-workflow-001`); SIT cases: `SIT-<scenario>-<number>`
- Test files: `test_<topic>.py`; test functions: `test_<action>_<expected_result>`; Playwright: `test-<scenario>.spec.ts`
- Label dimensions (pytest markers, required on every case):

| Dimension | Examples | Description |
|------|------|------|
| feature | `registry-center`, `orchestration-center` | Feature identifier |
| environment | `with-workload-cluster`, `online`, `offline` | CI environment filtering |
| components | `registry-center`, `openan-portal` | Required components |
| priority | `P0`, `P1`, `P2` | Case priority |
| execution | `smoke`, `full`, `slow` | PR CI runs `smoke`; Daily runs `full` |
| skip | `skip-temporarily` | Temporary skip; must reference an issue link |

## How to Run

```bash
cp e2e/.env.template e2e/.env   # Fill in real environment values
cd e2e && pytest <feature>/ -m "not slow"
```

CI trigger strategy: PR runs `smoke` for affected feature directories; Daily runs the full `full` set + SIT smoke; RC triggers full FIT+SIT and starts the long-duration stability test; pre-release reruns all P0/P1 and SIT on the RC.

Each suite uses the deployment inputs in its runbook. The CSV's `Automated Test`
column points to implemented cases.

| Suite | Runbook |
| --- | --- |
| Registry Center | [e2e/registry-center](e2e/registry-center/README.md) |
| Orchestration Center | [e2e/orchestration-center](e2e/orchestration-center/README.md) |
| Workflow Engine SDK Python | [e2e/workflow-engine-sdk-python](e2e/workflow-engine-sdk-python/README.md) |
| Workflow Engine SDK Java | [e2e/workflow-engine-sdk-java](e2e/workflow-engine-sdk-java/README.md) |
| OpenAN Portal | [e2e/openan-portal](e2e/openan-portal/README.md) |
| OpenAN Demo | [e2e/openan-demo](e2e/openan-demo/README.md) |

Run `python -m pytest e2e --collect-only` from the repository root to discover
the Python suites. The Java suite runs with Maven.

The 26-winter tables map 184 FIT cases and three SDK compatibility cases for
these suites to executable test functions or JUnit methods. Use the suite
runbooks for storage, authentication, browser and service profiles.

## Security Red Lines

- Set OPENAN_EXECUTION_INSTANCE to a stable, distinct name per SDK host process when testing separate queues under OPENAN_EXECUTION_SPOOL. Keep the instance name across restarts to replay pending events.
- The repository keeps only `.env.template`; **committing `.env`, real credentials, IPs, or tokens is strictly prohibited**
- If Code Review finds hardcoded secrets or intranet addresses, the merge is rejected
