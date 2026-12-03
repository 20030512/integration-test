# OpenAN Demo E2E

Use a disposable mockagent instance and Registry Center. The scenario must start with all of its processes stopped, and its fixture AgentCards must not already be registered.

```powershell
python -m pytest e2e/openan-demo
```

Set `E2E_DEMO_MANAGEMENT_URL` to the mockagent management server that serves `/api/v1/scenarios`. Set the registry connection variables and `E2E_DEMO_DISPOSABLE=1`. Set the fixture scenario ID, admin account, unique card organization, and a JSON array of the scenario AgentCards. Set the Task-T template URI, request text and expected workflow artifact text using the `E2E_DEMO_*` settings in `e2e/.env.template`. Install the workflow-engine SDK under test and its A2A-T dependency in the test interpreter.

The harness must be able to read the mockagent runtime directory as `E2E_DEMO_RUNTIME_ROOT`. Set `E2E_DEMO_RUNTIME_FILES` to a two-element JSON array of the absolute global PSOP and host work-directory paths that the API reports on initialization. Both files must be within that dedicated directory and absent before the run. The case checks the written graph, verifies stable PIDs across repeated init, uses the registered host card for real Task-T, then stops the processes and removes the fixture cards and workflow copies.

The baseline `90cf8ad` failed this test because the standalone host could resolve only its own card. The repair in `fix/mockagent-scenario-dispatch` loads peer definitions for the scenario and advertises their Task-T extensions. The same request then returns the expected workflow artifact.

The unknown-scenario case uses the same management account and deployment to
verify that absent IDs return 404 on detail, status, start and stop without
changing the declared scenario or Registry discovery list.
