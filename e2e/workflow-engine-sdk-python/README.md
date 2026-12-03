# Workflow Engine SDK Python E2E

The source table is `docs/plans/26-winter/testcases-workflow-engine-sdk.csv`. The `Automated Test` column lists implemented cases by node ID.

Install the 26-winter SDK source baseline and its A2A-T dependencies in the test interpreter. Use a separate pytest invocation for this suite.

```powershell
python -m pytest -c e2e/workflow-engine-sdk-python/pytest.ini e2e/workflow-engine-sdk-python -m "smoke or full"
```

The DAG, client binding, dispatch failure and callbacks run locally. They use the SDK executor and bounded fixture stubs for cases about engine behavior. Tests that assert early failures use live HTTP/TCP sentinels where the case requires proof that no network dispatch occurred. The reporting case uses a real center in account mode, with `ORCHESTRATION_CENTER_URL` and `ORCH_ACCESS_PASSWORD` set. It loads one published PSOP, overlaps two host runs using an in-process synchronization barrier, waits for both reports, compares REST and SSE, and verifies duplicate ingestion. It removes the fixture workflow, records and local spool at teardown.

Optional settings are `OC_TEST_USERNAME`, `OC_CA_CERT` and `E2E_TMP_ROOT`. Missing deployment settings skip the reporting case. Use isolated deployments for tests that write data.


The two real-wire dispatch cases load `MOCKAGENT_SEED_CARDS` from the deployed mockagent fixture. Publish each card with a reachable HTTP+JSON interface. These cases record the actual outgoing endpoint and Task-T extension header.
