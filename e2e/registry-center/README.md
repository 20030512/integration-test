# Registry Center E2E

```powershell
python -m pytest e2e/registry-center
```

The suite exercises mounted HTTP routes on the real registry. Configure `REGISTRY_CENTER_URL` and an administrative `REGISTRY_ACCESS_TOKEN`. Use a dedicated registry with approval enabled and cards that the fixture admin can remove. Set the trust settings in `e2e/.env.template`.

Cross-listener cases use `REGISTRY_INTEGRATION_URL`, the integration CA when necessary, two independent fixture vendor tokens, and a partner-service reader token. The semantic tests additionally require a deterministic search fixture configured on the registry and use `E2E_REGISTRY_SEMANTIC_FIXTURE` to opt in. Configure the fixture model to recognize the unique query text embedded in each case's card descriptions and return the matching fixture card names. The suite checks full results and removes only cards created by that test.


For heartbeat cases select `E2E_REGISTRY_HEARTBEAT_PROFILE=enabled` with a 5-second interval, `expiry` with a 3-second interval, 1-second sweep and hidden offline cards, or `disabled` with `heartbeat.enabled=false`. In the enabled and expiry profiles set failure threshold to 2 and grace period to zero. Put numeric thresholds in `server.properties` or use the documented environment overrides.

For the storage matrix, set `E2E_REGISTRY_REPO_PATH` and `E2E_REGISTRY_REVISION`.
The harness exports that revision and starts test-owned Registry processes.
Provide the `E2E_SQL_*` connection settings for each SQL engine. Use a test-only
account that can create and drop databases. Use UTF-8 database encoding. For the
vector profile, supply a disposable Milvus database via `E2E_REGISTRY_MILVUS_URL`.
The suite creates and removes the fixture collection. For the graph profile,
set `E2E_REGISTRY_GRAPH_PROFILE` and the `E2E_REGISTRY_NEO4J_*` inputs to match
the deployed Registry. The enabled profile requires APOC and an authorized graph
writer. Run the enabled and disabled profiles in separate invocations.

For the browser cases install Playwright Chromium and set `REGISTRY_WEB_URL`.
Use the built standalone frontend for the gateway settings case and set
`REGISTRY_WEB_GATEWAY` to its working gateway base. Use the expiry profile for
the history case and the enabled profile with a 1-second sweep for the detection
threshold case.

Internal tag management starts a Registry in each of the File and SQLite
profiles, then uses the daemon's local Unix socket on Linux or its TCP listener
on Windows. The Windows harness assigns an isolated test port.
