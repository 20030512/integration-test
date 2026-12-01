"""The 26-winter workflow-generation FIT cases for orchestration-center.

Every function maps to one reviewed case in
docs/plans/26-winter/testcases-orchestration-center.csv. The chain under test
is the unified generation entry ``POST /rest/v1/orchestrate/generate-psop``
(the reviewed verification source at frontend_support_server.py#L925): every
supported source (JSON intent, JSON preflow, SPG PDF upload), the persisted
role-bound graph behind the public PSOP read, and the refusal paths that
must never persist a workflow.

Determinism comes from ``drivers/model_stub.py`` (see the case-001
precondition "seed the generator with a deterministic two-step fixture"):
the center under test runs ``LLM_CONFIG_FILE`` pointing at
``fixtures/models-stub.yaml`` and the same ``LLM_CHAT_API_KEY`` as the test
``.env``. Test intents name the planned capability through the
``capability:`` marker so the generated role workflow binds the skill the
committed instance registry serves, which makes the generated workflow
executable end to end. Deterministic assertions only; the final step of
every case is cleanup.
"""

import json
import shutil
import time
from pathlib import Path

import pytest

from utils.drivers import HostDriver, driver_env, free_port
from utils.psops import (
    ORGANIZATION,
    ROLE_ID,
    ROLE_SCOPE,
    ROLE_SKILL_ID,
    ROLE_SKILL_NAME,
    ROLE_VERSION,
    TECHNICAL_AGENT_A,
    host_card,
    unique_workflow_id,
)

pytestmark = [
    getattr(pytest.mark, "orchestration-center"),
    getattr(pytest.mark, "with-workload-cluster"),
    getattr(pytest.mark, "registry-center"),
    getattr(pytest.mark, "host-agent"),
]

DRIVER_EVIDENCE_DIR = Path(__file__).resolve().parent.parent / "evidence" / "orchestration-center" / "driver-runs"
INVALID_BINDING_MARKER = "invalid-skill-binding"
SPG_PACKAGE_DIR = Path("data") / "solution_packages"


def _delete_workflow_best_effort(oc, workflow_id):
    res = oc.delete_workflow(workflow_id)
    if res.status not in (200, 404):
        raise RuntimeError(f"DELETE workflow {workflow_id} -> HTTP {res.status}")


def _delete_solution_package_best_effort(oc, pdf_filename):
    res = oc.delete_solution_package(pdf_filename)
    if res.status not in (200, 404):
        raise RuntimeError(f"DELETE package {pdf_filename} -> HTTP {res.status}")


def _delete_workflow_records_best_effort(oc, workflow_id):
    res = oc.list_execution_records()
    if res.status != 200:
        raise RuntimeError(f"list execution records -> HTTP {res.status}")
    for record in (res.json or {}).get("data") or []:
        if record.get("psop_id") == workflow_id:
            gone = oc.delete_execution_record(record.get("execution_id"))
            if gone.status not in (200, 404):
                raise RuntimeError(
                    f"DELETE record {record.get('execution_id')} -> HTTP {gone.status}")


def _deregister_card_best_effort(registry, card):
    res = registry.delete_card(card["provider"]["organization"], card["name"])
    if res.status not in (200, 201, 204, 404):
        raise RuntimeError(f"DELETE {card['name']} -> HTTP {res.status}")


def _register_cards(registry, cleanup, *cards):
    for card in cards:
        registry.delete_card(card["provider"]["organization"], card["name"])
        res = registry.register_cards([card])
        assert res.status in (200, 201), \
            f"register {card['name']}: HTTP {res.status} {res.body[:300]}"
        cleanup.add(f"deregister {card['name']}", _deregister_card_best_effort, registry, card)


def _technical_card(pilot, city):
    """The live pilot instance card, tagged with the e2e organization.

    The observation projection matches instances and Registry Center cards by
    ``(agent_name, endpoint)``; the card is fetched from the running instance
    so the endpoint always matches the deployment's ``OC_TECHNICAL_PORT_*``.
    """
    card = pilot.card(city)
    card.setdefault("provider", {})["organization"] = ORGANIZATION
    return card


def _start_role_host_driver(oc_env, registry_url, host_name):
    """One pilot-mode Host driver: the role dispatch target for the run."""
    run_id = unique_workflow_id("run")
    base = DRIVER_EVIDENCE_DIR / f"generation-{host_name}-{run_id}"
    driver = HostDriver(
        oc_env.driver_python,
        host_name=host_name,
        port=free_port(),
        claims_path=base / "claims.json",
        records_path=base / "records.jsonl",
        state_path=base / "state.json",
        log_path=base / "driver.log",
        env=driver_env(oc_env, ORCH_ROLE_DISPATCH_KEY=oc_env.role_dispatch_key),
        center_url=oc_env.base_url,
        registry_url=registry_url,
        spool_dir=str(base / "spool"),
        role_execution_mode="pilot",
        deployment_environment="testing",
    )
    driver.wait_healthy()
    return driver


def _driver_shut_down_best_effort(driver):
    problems = driver.shutdown()
    if problems:
        raise RuntimeError(f"driver shutdown problems: {problems}")


def _poll_driver(driver, predicate, *, timeout=60.0, interval=0.5):
    deadline = time.monotonic() + timeout
    records = driver.records()
    while time.monotonic() < deadline:
        if predicate(records):
            return records
        time.sleep(interval)
        records = driver.records()
    return records


def _sse_events(res, label):
    """Decode the data events of one drained SSE response."""
    assert res.status == 200, f"{label}: HTTP {res.status}: {res.body[:400]}"
    events = []
    for line in res.body.splitlines():
        if line.startswith("data:"):
            try:
                events.append(json.loads(line[5:].strip()))
            except ValueError:
                pass
    assert events, f"{label}: the SSE stream carried no data events: {res.body[:300]}"
    return events


def _generation_calls(stub):
    return stub.counts().get("generation", 0)


def _assert_role_bindings(steps, label, *, expected_skill=ROLE_SKILL_ID):
    """Every task of a generated role workflow carries the resolved triple."""
    seen = []
    for step in steps:
        for task in step.get("subtasks", []):
            assert task.get("binding") == "role", \
                f"{label}: task binding is {task.get('binding')!r}: {task!r:.200}"
            assert task.get("role_version") == ROLE_VERSION, \
                f"{label}: role_version is {task.get('role_version')!r}"
            assert task.get("agent") == ROLE_ID, \
                f"{label}: agent is {task.get('agent')!r}"
            assert task.get("skill") == expected_skill, \
                f"{label}: skill is {task.get('skill')!r}"
            seen.append((task.get("agent"), task.get("skill")))
    assert seen, f"{label}: the workflow has no tasks"
    return seen


def _spg_pdf_copy(oc_env, run_id):
    """A uniquely named copy of the committed IG1526A SPG PDF.

    The copy keeps the bundled seed records untouched while the upload and
    its solution-package record stay uniquely test-owned.
    """
    packages = Path(oc_env.oc_repo_path) / SPG_PACKAGE_DIR
    sources = sorted(packages.glob("IG1526A_*.pdf"))
    assert sources, f"no IG1526A solution package PDF under {packages}"
    target = packages / f"e2e-wfg-{run_id}.pdf"
    shutil.copyfile(sources[0], target)
    return target


@getattr(pytest.mark, "FIT-orchestration-center-workflow-generation-001")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P0
@pytest.mark.smoke
def test_workflow_generation_001_sources_save_and_execute(
        oc_client, oc_env, model_stub, external_token, registry_client,
        driver_runtime, technical_pilot, cleanup):
    """FIT-orchestration-center-workflow-generation-001: generate from every source, then run one draft."""
    if not oc_env.role_dispatch_key:
        pytest.skip(
            "ORCH_ROLE_DISPATCH_KEY is not set (the center and the host driver "
            "must run the same value for the role dispatch chain)")
    if len(oc_env.role_dispatch_key.encode()) < 32:
        pytest.skip("ORCH_ROLE_DISPATCH_KEY must be at least 32 bytes")

    run_id = unique_workflow_id("wfg1")
    host_name = f"e2e-wfg-host-{run_id}"
    driver = _start_role_host_driver(oc_env, oc_env.registry_base_url, host_name)
    cleanup.add("shut down host driver", _driver_shut_down_best_effort, driver)

    _register_cards(
        registry_client, cleanup,
        host_card(host_name, driver.base_url + "/a2a"),
        _technical_card(technical_pilot, "a"),
        _technical_card(technical_pilot, "b"),
    )

    pdf_copy = _spg_pdf_copy(oc_env, run_id)
    cleanup.add("remove the PDF copy", _remove_file_best_effort, pdf_copy)
    pdf_name = pdf_copy.name
    cleanup.add("delete solution package", _delete_solution_package_best_effort,
                oc_client, pdf_name)

    intent = (f"e2e 26-winter generation run {run_id}: plan the RAN energy "
              f"exploration using capability:{ROLE_SKILL_NAME} and report.")
    preflow = {
        "name": f"e2e preflow source {run_id}",
        "description": "e2e preflow generation fixture",
        "steps_md": (f"1. Explore the energy intent with capability:{ROLE_SKILL_NAME}.\n"
                     "2. Report the exploration outcome.\n"),
    }

    # Step 1: every supported source answers with an id for its saved workflow.
    stub_calls_before = _generation_calls(model_stub)
    intent_res = oc_client.generate_psop_json(
        source="intent", input_data=intent, name=f"e2e intent source {run_id}",
        binding="role")
    assert intent_res.status == 200, \
        f"intent source: HTTP {intent_res.status}: {intent_res.body[:400]}"
    intent_id = ((intent_res.json or {}).get("data") or {}).get("id")
    assert intent_id, f"intent source returned no workflow id: {intent_res.body[:300]}"

    preflow_res = oc_client.generate_psop_json(
        source="preflow", input_data=preflow, binding="role")
    assert preflow_res.status == 200, \
        f"preflow source: HTTP {preflow_res.status}: {preflow_res.body[:400]}"
    preflow_id = ((preflow_res.json or {}).get("data") or {}).get("id")
    assert preflow_id, f"preflow source returned no workflow id: {preflow_res.body[:300]}"

    pdf_res = oc_client.generate_psop_pdf(
        str(pdf_copy), name=f"e2e pdf source {run_id}", binding="role")
    assert pdf_res.status == 200, \
        f"spg_pdf source: HTTP {pdf_res.status}: {pdf_res.body[:400]}"
    pdf_id = ((pdf_res.json or {}).get("data") or {}).get("id")
    assert pdf_id, f"spg_pdf source returned no workflow id: {pdf_res.body[:300]}"

    stub_calls_after = _generation_calls(model_stub)
    assert stub_calls_after >= stub_calls_before + 3, \
        (f"the model stub saw only {stub_calls_after - stub_calls_before} generation "
         f"calls for 3 sources; the center is not wired to fixtures/models-stub.yaml")
    assert model_stub.counts().get("auth_rejected", 0) == 0, \
        "the model stub rejected a center call: LLM_CHAT_API_KEY differs between .env and the center"

    for workflow_id in (intent_id, preflow_id, pdf_id):
        cleanup.add("delete workflow", _delete_workflow_best_effort, oc_client, workflow_id)
        cleanup.add("delete center-booked records for the workflow",
                    _delete_workflow_records_best_effort, oc_client, workflow_id)

    # The PDF import links the test package to its generated workflow.
    packages_res = oc_client.list_solution_packages()
    assert packages_res.status == 200, \
        f"list solution packages: HTTP {packages_res.status}: {packages_res.body[:300]}"
    linked = None
    for package in (packages_res.json or {}).get("data") or []:
        if package.get("filename") == pdf_name or package.get("name") == pdf_name:
            linked = package
            break
    assert linked is not None, \
        f"the uploaded SPG package {pdf_name} is not listed: {packages_res.body[:300]}"
    workflow_links = linked.get("workflows") or linked.get("linked_workflows") or []
    assert str(pdf_id) in [str(item.get("workflow_id") if isinstance(item, dict) else item)
                           for item in workflow_links], \
        f"the package record does not link workflow {pdf_id}: {linked!r:.300}"

    # Step 2: the public PSOP read exposes the revision and the resolved bindings.
    for label, workflow_id, exact_skill in (
            ("intent", intent_id, ROLE_SKILL_ID),
            ("preflow", preflow_id, ROLE_SKILL_ID),
            ("spg_pdf", pdf_id, None),
    ):
        res = oc_client.external_get_psop(workflow_id, token=external_token)
        assert res.status == 200, \
            f"public PSOP read ({label}): HTTP {res.status}: {res.body[:300]}"
        data = (res.json or {}).get("data") or {}
        revision = data.get("revision")
        assert isinstance(revision, str) and len(revision) == 64, \
            f"public PSOP read ({label}) has no 64-hex revision: {revision!r}"
        steps = data.get("steps") or []
        assert steps, f"public PSOP read ({label}) carries no graph"
        if exact_skill is not None:
            _assert_role_bindings(steps, f"generated workflow ({label})",
                                  expected_skill=exact_skill)
        else:
            # The PDF source plans the catalog's leading tokens; the exact
            # skill is catalog-order dependent, so the binding contract is
            # asserted structurally against the served role catalog.
            _assert_catalog_role_bindings(oc_client, steps, "generated workflow (spg_pdf)")

    # Step 3: execute the intent-generated workflow by id and drain the SSE.
    exec_res = oc_client.execute_workflow_sse(
        intent_id, user_intent=intent, target_agent=host_name, scope=ROLE_SCOPE,
        budget_seconds=180)
    events = _sse_events(exec_res, "generation execute")
    types = [event.get("type") for event in events]
    assert "complete" in types, f"no terminal complete event: {types}"

    records = _poll_driver(driver, lambda state: state.get("invocations"))
    assert len(records.get("invocations", [])) == 1, \
        f"the host executed {len(records.get('invocations', []))} times, expected exactly 1"
    verified = [entry["verified_execution_id"] for entry in records.get("dispatches", [])
                if entry.get("verified_execution_id")]
    assert len(verified) == 1, f"expected exactly one verified dispatch, got {verified}"
    execution_id = verified[0]

    record_res = oc_client.get_execution_record(execution_id)
    assert record_res.status == 200, \
        f"center record: HTTP {record_res.status}: {record_res.body[:300]}"
    record = (record_res.json or {}).get("data") or {}
    assert record.get("status") == "success", f"the booked record is not successful: {record}"
    assert record.get("psop_id") == intent_id, \
        f"the record's workflow id {record.get('psop_id')!r} does not match {intent_id}"
    result_text = json.dumps(record.get("result") or {}, ensure_ascii=False)
    assert TECHNICAL_AGENT_A in result_text or "technical-a" in result_text, \
        f"the terminal record carries no fixed technical result: {result_text[:400]}"
    cleanup.add("delete execution record", _delete_record_best_effort,
                oc_client, execution_id)

    # Step 4: every generated workflow, its records and the package are removed.
    for workflow_id in (intent_id, preflow_id, pdf_id):
        res = oc_client.delete_workflow(workflow_id)
        assert res.status == 200, \
            f"delete workflow {workflow_id}: HTTP {res.status}: {res.body[:300]}"
    res = oc_client.delete_execution_record(execution_id)
    assert res.status == 200, \
        f"delete execution record: HTTP {res.status}: {res.body[:300]}"
    res = oc_client.delete_solution_package(pdf_name)
    assert res.status == 200, \
        f"delete solution package {pdf_name}: HTTP {res.status}: {res.body[:300]}"
    assert oc_client.get_solution_package(pdf_name).status == 404, \
        "the test-owned solution package is still readable"
    pdf_copy.unlink(missing_ok=True)


def _delete_record_best_effort(oc, execution_id):
    res = oc.delete_execution_record(execution_id)
    if res.status not in (200, 404):
        raise RuntimeError(f"DELETE record {execution_id} -> HTTP {res.status}")


def _remove_file_best_effort(path):
    try:
        Path(path).unlink(missing_ok=True)
    except OSError as exc:
        raise RuntimeError(f"cannot remove {path}: {exc}")


def _assert_catalog_role_bindings(oc_client, steps, label):
    """Binding fields must resolve into the served approved catalog."""
    catalog_res = oc_client.get_role_catalog()
    assert catalog_res.status == 200, \
        f"role catalog read: HTTP {catalog_res.status}: {catalog_res.body[:300]}"
    catalog = (catalog_res.json or {}).get("data") or {}
    by_role = {
        role.get("role_id"): {
            skill.get("skill_id") for skill in role.get("skills") or []
            if skill.get("review_status") == "approved"
        }
        for role in catalog.get("roles") or [] if role.get("review_status") == "approved"
    }
    for step in steps:
        for task in step.get("subtasks", []):
            assert task.get("binding") == "role", \
                f"{label}: task binding is {task.get('binding')!r}"
            assert task.get("agent") in by_role, \
                f"{label}: agent {task.get('agent')!r} is not a catalog role"
            assert task.get("skill") in by_role.get(task.get("agent"), set()), \
                f"{label}: skill {task.get('skill')!r} is not approved for the role"
            assert task.get("role_version"), f"{label}: role_version is empty"


@getattr(pytest.mark, "FIT-orchestration-center-workflow-generation-002")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P1
@pytest.mark.full
def test_workflow_generation_002_refusals_persist_nothing(oc_client, oc_env,
                                                          model_stub, cleanup):
    """FIT-orchestration-center-workflow-generation-002: every refusal path stays read-only."""
    # Precondition: capture the store and the stub's call log before testing.
    before_ids = _workflow_ids(oc_client)
    before_records = _record_ids(oc_client)
    before_calls = _generation_calls(model_stub)

    # Step 1: an unknown generation source is refused with 422, no workflow id.
    res = oc_client.generate_psop_json(source="bogus", input_data="e2e unknown source",
                                       name="e2e must not persist")
    assert res.status == 422, \
        f"unknown source: HTTP {res.status}: {res.body[:300]}"
    assert not _workflow_id_in(res), \
        f"the refusal exposed a workflow id: {res.body[:300]}"

    # Step 2: role binding with an unavailable catalog version is refused.
    res = oc_client.generate_psop_json(
        source="intent", input_data="e2e catalog version refusal",
        name="e2e must not persist", binding="role",
        catalog_version="e2e-unavailable-9999")
    assert res.status == 422, \
        f"unavailable catalog version: HTTP {res.status}: {res.body[:300]}"
    detail = (res.json or {}).get("detail")
    assert isinstance(detail, dict) and detail.get("code") == "CATALOG_VERSION_UNAVAILABLE", \
        f"the refusal identifies no catalog version code: {res.body[:300]}"
    assert not _workflow_id_in(res), \
        f"the refusal exposed a workflow id: {res.body[:300]}"

    # Step 3: the approved catalog plus an invalid role-skill binding from the
    # generator fixture is refused after exactly one retry.
    invalid_intent = (f"e2e invalid binding run: {INVALID_BINDING_MARKER} "
                      "references a skill the catalog does not offer")
    calls_before = _generation_calls(model_stub)
    res = oc_client.generate_psop_json(
        source="intent", input_data=invalid_intent,
        name="e2e must not persist", binding="role")
    assert res.status == 422, \
        f"invalid role-skill binding: HTTP {res.status}: {res.body[:300]}"
    detail = (res.json or {}).get("detail")
    assert isinstance(detail, dict) and detail.get("code") == "INVALID_ROLE_SKILL", \
        f"the refusal identifies no invalid-skill code: {res.body[:300]}"
    assert not _workflow_id_in(res), \
        f"the refusal exposed a workflow id: {res.body[:300]}"
    retried = _generation_calls(model_stub) - calls_before
    assert retried == 2, \
        f"the generator called the model {retried} times for one request (expected 1 retry)"

    # Step 4: the store, the execution records and the host call count are unchanged.
    assert _workflow_ids(oc_client) == before_ids, \
        "a refusal persisted a workflow"
    assert _record_ids(oc_client) == before_records, \
        "a refusal booked an execution record"
    extra_calls = _generation_calls(model_stub) - before_calls
    assert extra_calls == 2, (
        f"the three refusals caused {extra_calls} model calls (expected 2: only the "
        "invalid-binding fixture reaches the model, retried exactly once; the unknown "
        "source and the catalog refusal are rejected before any model call)")
    assert model_stub.counts().get("auth_rejected", 0) == 0


def _workflow_ids(oc_client):
    res = oc_client.list_workflows(limit=1000)
    assert res.status == 200, f"list workflows: HTTP {res.status}: {res.body[:300]}"
    return {entry.get("workflow_id") for entry in (res.json or {}).get("data") or []}


def _record_ids(oc_client):
    res = oc_client.list_execution_records()
    assert res.status == 200, f"list execution records: HTTP {res.status}: {res.body[:300]}"
    return {record.get("execution_id") for record in (res.json or {}).get("data") or []}


def _workflow_id_in(res):
    data = (res.json or {}).get("data")
    if isinstance(data, dict):
        return bool(data.get("id"))
    return False
