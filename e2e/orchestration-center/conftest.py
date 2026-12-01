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
)

MARKER_NAMES = [
    "orchestration-center",
    "26-winter",
    "with-workload-cluster",
    "registry-center",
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
    """Failure-path sweeper: a passing case has asserted its own cleanup step."""
    plan = CleanupPlan()
    yield plan
    failed = any(
        report is not None and report.failed
        for report in (getattr(request.node, "rep_setup", None), getattr(request.node, "rep_call", None))
    )
    if not failed:
        return
    dirty = plan.run()
    log.error("failure cleanup for %s: %s", request.node.name, dirty or "ok")
    _dirty_cleanups.extend(f"{request.node.name}: {label}" for label in dirty)
