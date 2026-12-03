# OpenAN Demo FIT Test Plan

> Version v0.1 · 2026-12-01 · Integration Testing WG · Pending review
> Milestone `26-winter` · [Integration tracking #34](https://github.com/project-openan/integration-test/issues/34)

## 1. Overview

Validate the deployed mockagent scenario lifecycle on `openan-demo@90cf8ad`. A scenario should load its PSOP, start its declared instances, accept a real Task-T invocation with a predictable reply, and stop cleanly. The product-level energy-saving and complaint business outcomes are covered in the [SIT plan](system-integration-test-plan.md).

## 2. Objects Under Test

| Component | Purpose |
| --- | --- |
| openan-demo mockagent | Scenario API, runtime workflow copies, process lifecycle and Task-T endpoint |
| Registry Center | Discovery for seeded test-owned cards |
| Workflow Engine SDK (embedded in mockagent) | Execute the PSOP written to the host's runtime directory |

Use a unique data root, isolated process ports, a controlled mock response, and the deployment's normal card-registration path. Use the scenario supplied by the test harness. Include its three configuration files and the expected workflow ID, card IDs and response fields with the evidence.

## 3. Test Strategy

Run the lifecycle as a smoke test. Check process readiness using the status endpoint and compare PIDs across repeated initialization. Verify the host uses the loaded PSOP through its normal Task-T entry point. Assert structured fields from the deterministic reply. Capture evidence before cleanup, then stop the fixture processes and remove only test-owned data and cards.

## 4. Test Scenarios and Case Table

[testcases-openan-demo.csv](testcases-openan-demo.csv) contains the live Task-T scenario case and an exception case for unknown scenario IDs, plus three self-contained integration cases added after the first delivery: the recommended single-port gateway mode (scenario-lifecycle-003), orphaned scenario agent reclamation after a console restart (scenario-lifecycle-004) and the registry heartbeat reporting loop (registry-integration-001). The deployment cases map to `e2e/openan-demo/test_demo_scenario_lifecycle.py`; the self-contained cases map to the additional `test_scenario_lifecycle_00[34]_*.py` and `test_registry_integration_001_*.py` modules in the same directory. Scenario endpoints and response fields are defined in `mockagent/mockagent_engine/routers/scenarios_router.py`.

The three self-contained cases need no deployment: a throwaway copy of the mockagent engine (with the live-assurance agents, datasets and scenario assets) is materialized under the pytest tmp directory with dynamic ports, and both the console and the gateway run as child processes of the test session. The engine interpreter is auto-provisioned into a throwaway venv (set `OPENAN_DEMO_PYTHON` to reuse an existing one; `OPENAN_DEMO_REPO` overrides the checkout location). Run them with the orchestration-center repository venv, which already provides the test-side dependencies.

## 5. Entry, Exit and Evidence

Before entry, verify component versions, auth readiness, scenario assets, test ports and the fixed database state. The smoke gate passes when the Task-T result, loaded workflow identity, idempotent process start and clean stop all pass on the same deployment. Store the test PSOP ID, process-status snapshots, task result and cleanup result with the test report.
