# OpenAN Portal E2E

Install Python Playwright and its Chromium runtime alongside pytest and httpx. Set `OPENAN_PORTAL_URL` to the served Portal deployment.

```powershell
python -m playwright install chromium
python -m pytest e2e/openan-portal
```

The browser loads the real Portal and Execution Center plugin. Set `ORCH_ACCESS_PASSWORD` when the deployed center requires login. The statistics cases serve deterministic record fixtures at the browser boundary and check totals, rankings and trends in UTC. Each test owns its browser session and fixture responses.

The shell login case uses the deployed portal gateway and orchestration-center authentication. Enable authentication on the center for this case.

Replay defaults to `fixtures/execution_records.json`, which contains three synthetic execution detail responses captured from a disposable Orchestration Center at `d78337da`. The two observation records came from CloudEvents ingestion. The empty record uses the legacy record store.

To replay fixtures from another revision, set `E2E_PORTAL_REPLAY_RECORDS` to a JSON file containing detail response `data` objects under `complete`, `partial`, and `empty`. Use distinct execution IDs, workflow names and first-step names. The complete record must have two tasks under one step with the same agent, different terminal summaries, and reverse completion order. At least one task must have no progress summary. Supply a record with a sequence gap or truncated events for `partial`, and a complete record with an empty events array for `empty`.

Build the Registry plugin from the Registry revision under test with
`npm run build:plugin`. Install that artifact into the Portal checkout with
`npm run plugins:install -- registry-center=<path-to-dist-plugin>`, then run
`npm run build:release` before the served-asset hash check. For the Nginx
recovery test, set `E2E_PORTAL_SOURCE`, `E2E_PORTAL_DIST` and, if Nginx is
outside PATH, `E2E_PORTAL_NGINX_EXECUTABLE`. The Registry and Center upstreams
must be disposable HTTP services on loopback. The test starts its own Nginx
listener. For observation task rendering, use the deployment's configured task
data, or supply `E2E_PORTAL_OBSERVATION_DATA_URL` for an accessible JSON fixture
containing at least one task with its label and ID.

The live replay case uses `ORCHESTRATION_CENTER_URL`, `ORCH_ACCESS_PASSWORD`
and `REGISTRY_CENTER_URL` with `REGISTRY_ACCESS_TOKEN`. Point the Portal gateway
at these same disposable services. The test uses the installed Python SDK and
starts a loopback Task-T peer. It republishes the PSOP before opening History
to verify that the browser replays the frozen revision and real node results.
