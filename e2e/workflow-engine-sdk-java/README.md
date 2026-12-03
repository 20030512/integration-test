# Workflow Engine SDK Java E2E

The JUnit test runs the public Java SDK with a real orchestration center, registry and Task-T agent. The PSOP is created for the test and loaded using the same account credential that reports the run. The suite checks the remote result in the replay stream and removes its workflow and execution record.

Install the SDK and its samples from the selected source revision into the Maven local repository with `mvn -pl samples -am install -DskipTests`. The default version is `0.1.0-SNAPSHOT`. Set `-Dworkflow.sdk.version` when the tested artifacts use another version.

```powershell
mvn -f e2e/workflow-engine-sdk-java/pom.xml test
```

Set the Maven process environment using the variable names in `e2e/.env.template`. Supply `ORCHESTRATION_CENTER_URL`, `E2E_JAVA_OC_TOKEN` (a center account token with access to the PSOP and record APIs), `REGISTRY_CENTER_URL` and `REGISTRY_ACCESS_TOKEN`. Set `E2E_JAVA_AGENT_NAME`, `E2E_JAVA_AGENT_ORG`, `E2E_JAVA_AGENT_SKILL` and `E2E_JAVA_AGENT_REPLY` to the published deterministic Task-T fixture. The JVM trust store must trust the service certificates. The test does not change the registry fixture.

The suite covers three FIT cases. Case 001 loads the published PSOP through the
SDK and invokes the discovered Task-T agent. Case 002 uses a loopback delivery
proxy to return a transient 503, then confirms recovered and cancelled runs
in the real Center. Case 003 runs two concurrent executions through a two-node
parallel step and verifies the results and a single join in each replay. The
Maven JUnit reports identify each case by its FIT ID. Missing deployment inputs
are reported as skipped cases.

For the three DFX compatibility cases, set `E2E_DFX_PYTHON` to an interpreter
with the Python workflow SDK. The reporting case exercises both SDKs against
the same Center account and PSOP. The raw contract case runs the two SDKs on
the same fixtures and attaches their field mapping and invalid-DAG errors to
the JUnit report. Set `E2E_DFX_WORKBENCH=1` on a dedicated Center whose ranking
fixture returns the following names and order for the corresponding intents.

| Intent | Ranked workflow names |
| --- | --- |
| `FIT workbench rank selection` | `FIT Workbench Foreign`, `FIT Workbench Generic`, `FIT Workbench Local` |
| `FIT workbench foreign candidate` | `FIT Workbench Foreign` |

The Workbench test publishes those PSOPs and clears them after use.
