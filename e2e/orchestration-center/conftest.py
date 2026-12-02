from __future__ import annotations

import logging
import sys
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent

# Test modules import a top-level `utils` package; put this package's root on
# sys.path and refuse to run when another feature package's utils is imported.
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import utils.env as _utils_env

if Path(_utils_env.__file__).resolve().parent != HERE / "utils":
    raise ImportError(
        "another feature package's `utils` is already imported; "
        "run one feature directory per pytest invocation"
    )

from utils.env import OcConfigError, load_env, oc_config
from utils.http import HttpError
from utils.oc import OcClient, OcLoginError
from utils.psops import unique_suffix
from utils.registry import RegistryClient, RegistryError

LOG_DIR = HERE.parent / "evidence" / "orchestration-center"
LOG_FILE = LOG_DIR / "test-run.log"

CASE_IDS = (
    "FIT-orchestration-center-sandbox-verify-001",
    "FIT-orchestration-center-sandbox-verify-002",
    "FIT-orchestration-center-sandbox-verify-003",
    "FIT-orchestration-center-sandbox-verify-004",
    "FIT-orchestration-center-sandbox-verify-005",
    "FIT-orchestration-center-sandbox-verify-006",
    "FIT-orchestration-center-sandbox-verify-007",
    "FIT-orchestration-center-sandbox-verify-008",
    "FIT-orchestration-center-sandbox-verify-009",
    "FIT-orchestration-center-sandbox-verify-010",
    "FIT-orchestration-center-sandbox-verify-011",
    "FIT-orchestration-center-sandbox-verify-012",
    "FIT-orchestration-center-sandbox-verify-013",
    "FIT-orchestration-center-sandbox-verify-014",
    "FIT-orchestration-center-sandbox-verify-015",
    "FIT-orchestration-center-execution-observation-001",
    "FIT-orchestration-center-execution-observation-002",
    "FIT-orchestration-center-execution-observation-003",
    "FIT-orchestration-center-execution-observation-004",
    "FIT-orchestration-center-psop-revision-001",
    "FIT-orchestration-center-dispatch-proof-001",
    "FIT-orchestration-center-dispatch-proof-002",
    "FIT-orchestration-center-bpmn-export-001",
    "FIT-orchestration-center-solution-package-001",
    "FIT-orchestration-center-role-catalog-001",
    "FIT-orchestration-center-workflow-query-001",
    "FIT-orchestration-center-workflow-query-002",
    "FIT-orchestration-center-workflow-generation-001",
    "FIT-orchestration-center-workflow-generation-002",
    "FIT-orchestration-center-workflow-template-001",
    "FIT-orchestration-center-api-channel-001",
    "FIT-orchestration-center-api-channel-002",
    "FIT-orchestration-center-role-execution-001",
)

MARKER_NAMES = [
    "orchestration-center",
    "26-winter",
    "with-workload-cluster",
    "registry-center",
    "host-agent",
    "P0",
    "P1",
    "P2",
    "smoke",
    "full",
    *CASE_IDS,
]


def _setup_logging():
    """File + console logging so a detached run still leaves a readable trace."""
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("openan-e2e-oc")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s", datefmt="%H:%M:%S")
    fh = logging.FileHandler(LOG_FILE, mode="a", encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler(sys.stderr)
    sh.setFormatter(fmt)
    logger.addHandler(fh)
    logger.addHandler(sh)
    return logger


log = _setup_logging()


def pytest_configure(config):
    for name in MARKER_NAMES:
        config.addinivalue_line("markers", f"{name}: orchestration-center test package label")


# ---- progress + detailed log into test-run.log ---------------------------

_session_start = None
_collected_items = []
_total_items = 0
_outcomes = {"passed": 0, "failed": 0, "errored": 0, "skipped": 0}
_dirty_cleanups = []


def pytest_sessionstart(session):
    global _session_start
    _session_start = time.time()
    log.info("=" * 60)
    log.info("TEST SESSION START (orchestration-center)")
    _collected_items.clear()


def pytest_collection_finish(session):
    global _total_items
    _total_items = len(session.items)
    _collected_items.extend(session.items)
    log.info("collected %d items", _total_items)


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item):
    idx = _collected_items.index(item) + 1 if item in _collected_items else 0
    pct = (idx / _total_items * 100) if _total_items else 0
    log.info("[%3d%%] START %s", pct, item.nodeid)


@pytest.hookimpl(trylast=True)
def pytest_runtest_teardown(item):
    log.info("END   %s", item.nodeid)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    setattr(item, f"rep_{report.when}", report)


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_logreport(report):
    if report.when == "call":
        outcome = "passed" if report.passed else "failed" if report.failed else "skipped"
        log.info("%s %s (%.1fs)", outcome.upper(), report.nodeid, report.duration)
        if report.skipped and hasattr(report, "longreprtext"):
            reason = report.longreprtext.splitlines()[-1] if report.longreprtext else ""
            log.info("        skip reason: %s", reason[:160])
    elif report.when == "setup" and report.skipped:
        outcome = "skipped"
        reason = report.longreprtext.splitlines()[-1] if hasattr(report, "longreprtext") else ""
        log.info("SKIPPED %s: %s", report.nodeid, reason[:120])
    elif report.when == "setup" and report.failed:
        outcome = "errored"
        log.info("ERROR %s at setup", report.nodeid)
    elif report.when == "teardown" and report.failed:
        log.error("ERROR %s at teardown", report.nodeid)
        return
    else:
        return
    _outcomes[outcome] += 1


def pytest_sessionfinish(session):
    elapsed = time.time() - _session_start if _session_start else 0
    log.info(
        "TEST SESSION END  elapsed=%.1fs  collected=%d  passed=%d failed=%d errored=%d skipped=%d",
        elapsed, _total_items,
        _outcomes["passed"], _outcomes["failed"], _outcomes["errored"], _outcomes["skipped"],
    )
    if _dirty_cleanups:
        log.error("ENVIRONMENT LEFT DIRTY BY FAILED CLEANUP: %s", "; ".join(_dirty_cleanups))


# ---- fixtures ---------------------------------------------------------------


@pytest.fixture(scope="session", autouse=True)
def oc_env():
    """Load e2e/.env and expose the typed config; skip when not configured."""
    load_env()
    try:
        cfg = oc_config()
    except OcConfigError as exc:
        pytest.skip(f"{exc} (copy e2e/.env.template to e2e/.env and fill it in)")
    log.info("oc=%s registry=%s verify_tls=%s",
             cfg.base_url, cfg.registry_base_url, cfg.registry_verify_tls)
    return cfg


@pytest.fixture(scope="session")
def oc_client(oc_env):
    """A logged-in orchestration-center client (read-only; never mutates state)."""
    if not oc_env.access_password:
        pytest.skip("ORCH_ACCESS_PASSWORD is not set (admin login needs it)")
    client = OcClient(oc_env.base_url)
    try:
        summary = client.login("admin", oc_env.access_password)
    except (OcLoginError, HttpError) as exc:
        pytest.skip(f"orchestration-center login unavailable: {exc}")
    log.info("oc login ok (auth_required=%s changed=%s)", summary["auth_required"], summary["changed"])
    return client


@pytest.fixture(scope="session")
def registry_client(oc_env):
    """A Registry Center client; card-registering cases need the token."""
    if not oc_env.registry_token:
        pytest.skip("REGISTRY_ACCESS_TOKEN is not set")
    return RegistryClient(
        oc_env.registry_base_url, oc_env.registry_token,
        verify_tls=oc_env.registry_verify_tls, ca_cert=oc_env.registry_ca_cert,
    )


@pytest.fixture(scope="session")
def external_token(oc_client, oc_env):
    """The external-API credential: static bearer token or a minted account token.

    Read-only: minting one account token per session mirrors what a real
    external caller holds. Cases that need it skip when unavailable.
    """
    from utils.observation import external_psop_token

    try:
        token = external_psop_token(oc_client, oc_env)
    except RuntimeError as exc:
        pytest.skip(f"external token unavailable: {exc}")
    if not token:
        pytest.skip("no external credential: OPENAN_PSOP_ACCESS_TOKEN is not set "
                    "and ORCH_ACCESS_PASSWORD is needed to mint an account token")
    log.info("external token ready (mode=%s)",
             "static" if oc_env.psop_access_token else "account")
    return token


@pytest.fixture(scope="session")
def driver_runtime(oc_env):
    """The subprocess runtime contract for the host-side driver cases.

    Driver cases need ``OC_DRIVER_PYTHON`` (an interpreter with the
    orchestration-center dependency set and workflow_engine >= 0.1.2) and
    ``OC_REPO_PATH`` (a checkout to import ``host_agent`` from). The
    interpreter is probed once so a stale runtime skips with the exact
    missing import instead of failing mid-case.
    """
    import subprocess as _subprocess

    if not oc_env.driver_python or not oc_env.oc_repo_path:
        pytest.skip(
            "OC_DRIVER_PYTHON / OC_REPO_PATH are not set (a local "
            "orchestration-center checkout and its interpreter are needed "
            "to run the host driver subprocess)")
    probe = _subprocess.run(
        [oc_env.driver_python, "-c",
         "import workflow_engine, a2a, fastapi, uvicorn, loguru; "
         "from workflow_engine.observation import ExecutionReporter"],
        capture_output=True, text=True, timeout=60,
        creationflags=0x08000000 if sys.platform == "win32" else 0,
    )
    if probe.returncode != 0:
        pytest.skip(
            f"OC_DRIVER_PYTHON runtime lacks the driver dependencies "
            f"(workflow_engine >= 0.1.2 with observation, a2a, fastapi, uvicorn): "
            f"{(probe.stderr or probe.stdout or '').strip()[-300:]}")
    repo = Path(oc_env.oc_repo_path)
    if not (repo / "host_agent" / "runtime.py").is_file():
        pytest.skip(f"OC_REPO_PATH does not point at an orchestration-center checkout: {repo}")
    return oc_env


@pytest.fixture(scope="session")
def model_stub(oc_env):
    """The deterministic chat model the generation/retrieval cases pin.

    The center under test must run with ``LLM_CONFIG_FILE`` pointing at
    ``fixtures/models-stub.yaml`` (which targets ``OC_MODEL_STUB_PORT``) and
    the same ``LLM_CHAT_API_KEY`` value, so every center-side LLM call lands
    on this stub with the Bearer credential the ``api_key_env`` contract
    promises. The stub runs under the pytest interpreter (stdlib only).
    """
    from utils.drivers import ModelStubDriver

    if not oc_env.llm_chat_api_key:
        pytest.skip(
            "LLM_CHAT_API_KEY is not set (the deterministic generation cases "
            "need the center wired to the model stub through "
            "fixtures/models-stub.yaml with the same key)")
    evidence = LOG_DIR / f"model-stub-{unique_suffix()}"
    stub = ModelStubDriver(
        sys.executable,
        port=oc_env.model_stub_port,
        records_path=evidence / "records.json",
        log_path=evidence / "stub.log",
        api_key=oc_env.llm_chat_api_key,
    )
    try:
        stub.wait_healthy()
    except Exception as exc:  # noqa: BLE001 - a dead stub must fail the setup
        stub.shutdown()
        pytest.fail(f"model stub did not become healthy: {exc}")
    log.info("model stub ready on port %d (key provenance: LLM_CHAT_API_KEY)",
             oc_env.model_stub_port)
    yield stub
    problems = stub.shutdown()
    if problems:
        _dirty_cleanups.extend(f"model_stub: {item}" for item in problems)
        log.error("model stub shutdown problems: %s", problems)


@pytest.fixture(scope="session")
def technical_pilot(driver_runtime, oc_env):
    """The product's deterministic role-pilot instance pair (session-scoped).

    ``python -m samples.role_pilot.technical_server`` serves the two A2A
    workers the committed ``fixtures/role-registry-e2e.json`` names; the
    center's ``role_registry_path`` must point at that fixture for resolution
    to see them. Ports come from ``OC_TECHNICAL_PORT_A/B`` and must match the
    registry fixture's endpoints (18991/18992 on the standard deployment).
    """
    from utils.drivers import TechnicalPilotDriver

    evidence = LOG_DIR / f"technical-pilot-{unique_suffix()}"
    pilot = TechnicalPilotDriver(
        oc_env.driver_python,
        repo_path=oc_env.oc_repo_path,
        port_a=oc_env.technical_port_a,
        port_b=oc_env.technical_port_b,
        log_path=evidence / "pilot.log",
    )
    try:
        pilot.wait_healthy()
    except Exception as exc:  # noqa: BLE001 - dead instances fail the setup
        pilot.shutdown()
        pytest.fail(f"technical pilot did not become healthy: {exc}")
    log.info("technical pilot ready on ports %d/%d",
             oc_env.technical_port_a, oc_env.technical_port_b)
    yield pilot
    problems = pilot.shutdown()
    if problems:
        _dirty_cleanups.extend(f"technical_pilot: {item}" for item in problems)
        log.error("technical pilot shutdown problems: %s", problems)


@pytest.fixture(scope="session")
def observation_dual_sources(oc_env):
    """The A/B source credentials for the scoping observation case.

    The center must run ``OPENAN_EXECUTION_HOSTS`` with one pinned entry per
    source (token_env names ``OPENAN_EXECUTION_TOKEN_A``/``_B``); the source
    URNs must match the entries the operator configured. Empty values skip
    the case instead of failing an unprovisioned center.
    """
    missing = [name for name, value in (
        ("OPENAN_EXECUTION_TOKEN_A", oc_env.execution_token_a),
        ("OPENAN_EXECUTION_SOURCE_A", oc_env.execution_source_a),
        ("OPENAN_EXECUTION_TOKEN_B", oc_env.execution_token_b),
        ("OPENAN_EXECUTION_SOURCE_B", oc_env.execution_source_b),
    ) if not value]
    if missing:
        pytest.skip(
            f"the dual-source observation credential is incomplete ({', '.join(missing)}); "
            "the center must run OPENAN_EXECUTION_HOSTS with one pinned entry per source")
    for label, token in (("A", oc_env.execution_token_a), ("B", oc_env.execution_token_b)):
        if len(token.encode()) < 32:
            pytest.skip(f"OPENAN_EXECUTION_TOKEN_{label} must be at least 32 bytes")
    from utils.observation import IngestCredential

    return (
        IngestCredential(oc_env.execution_token_a, oc_env.execution_source_a, "host-token-a"),
        IngestCredential(oc_env.execution_token_b, oc_env.execution_source_b, "host-token-b"),
    )


@pytest.fixture
def empty_registry(registry_client):
    """Establish the documented empty-agent-store precondition (009/010).

    Saves the currently registered cards, deletes every one of them, and
    restores the exact saved set in teardown even when the case fails, so the
    shared FIT environment (including a registered Host Agent) survives.
    """
    saved = registry_client.cards()
    for card in saved:
        organization, name = registry_client.card_identity(card)
        res = registry_client.delete_card(organization, name)
        if res.status not in (200, 201, 204):
            pytest.fail(f"cannot empty the agent store: DELETE {organization}/{name} -> HTTP {res.status}")
    remaining = registry_client.cards()
    assert remaining == [], f"agent store is not empty after cleanup: {remaining!r:.200}"
    log.info("empty_registry: removed %d cards for the case", len(saved))
    yield registry_client
    dirty = []
    try:
        if saved:
            res = registry_client.register_cards(saved)
            if res.status not in (200, 201):
                dirty.append(f"restore {len(saved)} cards (HTTP {res.status})")
        restored = registry_client.cards()
        if {card.get("name") for card in restored} < {card.get("name") for card in saved}:
            missing = {card.get("name") for card in saved} - {card.get("name") for card in restored}
            dirty.append(f"cards not restored: {sorted(missing)}")
    except (RegistryError, HttpError) as exc:
        dirty.append(f"restore failed: {exc}")
    if dirty:
        _dirty_cleanups.extend(f"{Path(__file__).stem}: {item}" for item in dirty)
        log.error("empty_registry teardown left the store dirty: %s", dirty)
    else:
        log.info("empty_registry: restored %d cards", len(saved))


class CleanupPlan:
    """LIFO best-effort steps for the failure path of one case."""

    def __init__(self) -> None:
        self._steps = []

    def add(self, label, step, *args, **kwargs) -> None:
        self._steps.append((label, lambda: step(*args, **kwargs)))

    def run(self) -> list[str]:
        dirty = []
        for label, step in reversed(self._steps):
            try:
                step()
            except Exception as exc:  # noqa: BLE001 - keep cleaning the rest
                dirty.append(f"{label} ({type(exc).__name__}: {exc})")
        return dirty


@pytest.fixture
def cleanup(request):
    """Failure-path sweeper: a passing case has asserted its own cleanup step.

    A skipped case is swept too: a mid-case skip (e.g. an unavailable
    credential) happens *after* fixtures were created, and those mutations
    must not outlive the case just because the skip is not a failure.
    """
    plan = CleanupPlan()
    yield plan
    failed = any(
        report is not None and (report.failed or report.skipped)
        for report in (getattr(request.node, "rep_setup", None), getattr(request.node, "rep_call", None))
    )
    if not failed:
        return
    dirty = plan.run()
    log.error("failure cleanup for %s: %s", request.node.name, dirty or "ok")
    _dirty_cleanups.extend(f"{request.node.name}: {label}" for label in dirty)
