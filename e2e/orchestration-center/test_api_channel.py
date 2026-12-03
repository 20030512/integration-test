"""The 26-winter api-channel FIT cases for orchestration-center.

Every function maps to one reviewed case in
docs/plans/26-winter/testcases-orchestration-center.csv. The chains under
test are the external authoring API (``POST /api/v1/orchestrate/sop`` in its
JSON and multipart forms, ``/intent``) against the deterministic model stub,
the dual internal/public reads of the stored definitions, the internal
``parse-pdf`` import, and the retrieval/dispatch channel (``retrieve-by-intent``,
``retrieve-topn-by-intent``, public ``search``/``execute``, internal
``dispatch``) where a real driver Host Agent executes the selected PSOP.

Determinism for authoring and retrieval comes from ``drivers/model_stub.py``
(the center runs ``LLM_CONFIG_FILE=fixtures/models-stub.yaml``); intents and
SOP texts name the planned capability through the ``capability:`` marker, and
retrieval queries name the fixture workflow names. Deterministic assertions
only; the final step of every case is cleanup.
"""

import json
import shutil
import time
from pathlib import Path

import pytest

from oc_support.drivers import HostDriver, driver_env, free_port
from oc_support.psops import host_card, host_owned_selfloop_psop, unique_workflow_id

pytestmark = [
    getattr(pytest.mark, "orchestration-center"),
    getattr(pytest.mark, "with-workload-cluster"),
    getattr(pytest.mark, "registry-center"),
    getattr(pytest.mark, "host-agent"),
]

DRIVER_EVIDENCE_DIR = Path(__file__).resolve().parent.parent / "evidence" / "orchestration-center" / "driver-runs"
SPG_PACKAGE_DIR = Path("data") / "solution_packages"
CAPABILITY = "capability:"
TASK_T_METADATA_SNAPSHOT = "__orch_psop__"


def _delete_workflow_best_effort(oc, workflow_id):
    res = oc.delete_workflow(workflow_id)
    if res.status not in (200, 404):
        raise RuntimeError(f"DELETE workflow {workflow_id} -> HTTP {res.status}")


def _delete_record_best_effort(oc, execution_id):
    res = oc.delete_execution_record(execution_id)
    if res.status not in (200, 404):
        raise RuntimeError(f"DELETE record {execution_id} -> HTTP {res.status}")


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


def _delete_solution_package_best_effort(oc, pdf_filename):
    res = oc.delete_solution_package(pdf_filename)
    if res.status not in (200, 404):
        raise RuntimeError(f"DELETE package {pdf_filename} -> HTTP {res.status}")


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


def _record_ids(oc_client):
    res = oc_client.list_execution_records()
    assert res.status == 200, f"list execution records: HTTP {res.status}: {res.body[:300]}"
    return {record.get("execution_id") for record in (res.json or {}).get("data") or []}


def _delete_new_records_best_effort(oc, records_before):
    """Remove every execution record booked after the snapshot was taken.

    A refusal stream (e.g. the unmatched execute's PSOP_NOT_FOUND) books a
    FAILED record under the dispatch fallback name, which no PSOP-id-keyed
    cleanup entry can see; the record-id delta catches it on both the
    success and the failure path.
    """
    res = oc.list_execution_records()
    if res.status != 200:
        raise RuntimeError(f"list execution records -> HTTP {res.status}")
    current = {record.get("execution_id") for record in (res.json or {}).get("data") or []}
    for record_id in sorted(current - set(records_before)):
        gone = oc.delete_execution_record(record_id)
        if gone.status not in (200, 404):
            raise RuntimeError(f"DELETE record {record_id} -> HTTP {gone.status}")


def _workflow_ids(oc_client):
    # The listing endpoint caps limit at 100; the local store stays far below.
    res = oc_client.list_workflows(limit=100)
    assert res.status == 200, f"list workflows: HTTP {res.status}: {res.body[:300]}"
    return {entry.get("workflow_id") for entry in (res.json or {}).get("data") or []}


def _generated_id(res, label):
    assert res.status == 201, f"{label}: HTTP {res.status}: {res.body[:400]}"
    data = (res.json or {}).get("data") or {}
    workflow_id = data.get("id")
    assert workflow_id, f"{label}: the response carries no workflow id: {res.body[:300]}"
    return workflow_id


def _assert_deterministic_graph(data, label, *, agent, skill):
    steps = data.get("steps") or []
    assert [step.get("name") for step in steps] == ["e2e_step_one", "e2e_step_two"], \
        f"{label}: the deterministic two-step graph is not returned: {[s.get('name') for s in steps]}"
    for step in steps:
        for task in step.get("subtasks", []):
            assert task.get("agent") == agent, f"{label}: task agent is {task.get('agent')!r}"
            assert task.get("skill") == skill, f"{label}: task skill is {task.get('skill')!r}"
            assert task.get("binding") == "instance", \
                f"{label}: task binding is {task.get('binding')!r}"


def _spg_pdf_copy(oc_env, run_id):
    """A uniquely named copy of the committed IG1526A SPG PDF (test-owned)."""
    packages = Path(oc_env.oc_repo_path) / SPG_PACKAGE_DIR
    sources = sorted(packages.glob("IG1526A_*.pdf"))
    assert sources, f"no IG1526A solution package PDF under {packages}"
    target = packages / f"e2e-apic-{run_id}.pdf"
    shutil.copyfile(sources[0], target)
    return target


@getattr(pytest.mark, "FIT-orchestration-center-api-channel-001")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P1
@pytest.mark.full
def test_api_channel_001_authoring_readback_and_pdf_import(
        oc_client, oc_env, model_stub, external_token, registry_client, cleanup,
        tmp_path):
    """FIT-orchestration-center-api-channel-001: external authoring forms, dual reads, internal PDF import."""
    run_id = unique_workflow_id("apic1")
    agent_name = f"e2e-apic-agent-{run_id}"
    agent_skill = f"e2e-apic-skill-{run_id}"

    # Precondition: the fixture agent card is registered; the active id set
    # is captured for the final comparison.
    from oc_support.psops import make_card
    card = make_card(agent_name, agent_skill)
    _register_cards(registry_client, cleanup, card)
    ids_before = _workflow_ids(oc_client)

    sop_text = (f"e2e 26-winter authoring SOP {run_id}:\n"
                f"1. Perform {CAPABILITY}{agent_skill} for the first step.\n"
                f"2. Perform {CAPABILITY}{agent_skill} for the second step.\n")

    # Step 1: JSON sop_content and a small multipart SOP text file both
    # author a PSOP with the deterministic graph.
    sop_res = oc_client.external_sop_json(sop_text, name=f"e2e sop json {run_id}",
                                          token=external_token)
    sop_id = _generated_id(sop_res, "sop json")
    cleanup.add("delete workflow", _delete_workflow_best_effort, oc_client, sop_id)

    sop_file = tmp_path / f"e2e-apic-sop-{run_id}.txt"
    sop_file.write_text(sop_text, encoding="utf-8")
    file_res = oc_client.external_sop_file(str(sop_file), name=f"e2e sop file {run_id}",
                                           token=external_token)
    file_id = _generated_id(file_res, "sop file")
    cleanup.add("delete workflow", _delete_workflow_best_effort, oc_client, file_id)

    for label, workflow_id in (("sop json", sop_id), ("sop file", file_id)):
        res = oc_client.external_get_psop(workflow_id, token=external_token)
        assert res.status == 200, f"read ({label}): HTTP {res.status}: {res.body[:300]}"
        _assert_deterministic_graph((res.json or {}).get("data") or {},
                                    f"generated graph ({label})",
                                    agent=agent_name, skill=agent_skill)

    # Step 2: the intent request authors the requested definition; the
    # unauthorized and malformed calls are rejected without storing.
    intent = (f"e2e 26-winter intent authoring {run_id}: plan the work with "
              f"{CAPABILITY}{agent_skill} and report the outcome.")
    intent_res = oc_client.external_intent(
        intent, name=f"e2e intent {run_id}", token=external_token)
    intent_id = _generated_id(intent_res, "intent")
    cleanup.add("delete workflow", _delete_workflow_best_effort, oc_client, intent_id)
    res = oc_client.external_get_psop(intent_id, token=external_token)
    assert res.status == 200, f"read (intent): HTTP {res.status}: {res.body[:300]}"
    _assert_deterministic_graph((res.json or {}).get("data") or {},
                                "generated graph (intent)",
                                agent=agent_name, skill=agent_skill)

    unauthorized = oc_client.external_intent(
        intent, name=f"e2e must not persist {run_id}", token=None)
    assert unauthorized.status == 401, \
        f"an authoring request without a public credential must 401: HTTP {unauthorized.status}"
    malformed = oc_client.external_sop_json("", name=f"e2e malformed {run_id}",
                                            token=external_token)
    # The authoring route validates the payload inside the handler, so the
    # empty body is refused with 500 (FastAPI's route-level 422 never runs).
    # Either way it is a refusal: nothing may be stored.
    assert malformed.status >= 400, \
        f"a malformed authoring request was accepted: HTTP {malformed.status}: {malformed.body[:300]}"

    # Step 3: the public and internal reads refer to the same stored
    # definitions; the public read carries a revision. The internal PDF
    # parsing returns PreFlow content and creates a readable package.
    for workflow_id in (sop_id, intent_id):
        public = oc_client.external_get_psop(workflow_id, token=external_token)
        assert public.status == 200, f"public read: HTTP {public.status}"
        public_data = (public.json or {}).get("data") or {}
        internal = oc_client.get_workflow(workflow_id)
        assert internal.status == 200, f"internal read: HTTP {internal.status}"
        internal_data = (internal.json or {}).get("data") or {}
        assert internal_data.get("id") == public_data.get("id") == workflow_id, \
            "the public and internal reads disagree on the definition id"
        assert internal_data.get("name") == public_data.get("name"), \
            "the public and internal reads disagree on the name"
        assert isinstance(public_data.get("revision"), str) and public_data["revision"], \
            f"the public response carries no revision: {public_data.get('revision')!r}"

    pdf_copy = _spg_pdf_copy(oc_env, run_id)
    cleanup.add("remove the PDF copy", _remove_file_best_effort, pdf_copy)
    parse_res = oc_client.parse_pdf(str(pdf_copy))
    assert parse_res.status == 200, \
        f"parse-pdf: HTTP {parse_res.status}: {parse_res.body[:400]}"
    preflow = (parse_res.json or {}).get("data") or {}
    assert preflow.get("steps_md"), "parse-pdf returned no PreFlow steps content"
    assert pdf_copy.name in str(preflow.get("name") or ""), \
        f"the PreFlow does not carry the uploaded name: {preflow.get('name')!r}"
    package_res = oc_client.get_solution_package(pdf_copy.name)
    assert package_res.status == 200, \
        f"solution package read: HTTP {package_res.status}: {package_res.body[:300]}"
    cleanup.add("delete solution package", _delete_solution_package_best_effort,
                oc_client, pdf_copy.name)

    # Step 4: the test workflows and the PDF package are removed; the active
    # id set matches the initial one.
    for workflow_id in (sop_id, file_id, intent_id):
        res = oc_client.delete_workflow(workflow_id)
        assert res.status == 200, \
            f"delete workflow {workflow_id}: HTTP {res.status}: {res.body[:300]}"
    res = oc_client.delete_solution_package(pdf_copy.name)
    assert res.status == 200, \
        f"delete solution package: HTTP {res.status}: {res.body[:300]}"
    assert oc_client.get_solution_package(pdf_copy.name).status == 404, \
        "the test-owned solution package is still readable"
    pdf_copy.unlink(missing_ok=True)
    assert _workflow_ids(oc_client) == ids_before, \
        "the active workflow set changed beyond the removed test definitions"

    # Step 5: the fixture card leaves the agent store. A passing case owns
    # its cleanup; the failure sweeper would otherwise never run, and a
    # leaked card poisons every later host transport that loads the store.
    _deregister_card_best_effort(registry_client, card)
    assert not [c for c in registry_client.cards() if c.get("name") == agent_name], \
        "the fixture agent card is still registered"


def _remove_file_best_effort(path):
    try:
        Path(path).unlink(missing_ok=True)
    except OSError as exc:
        raise RuntimeError(f"cannot remove {path}: {exc}")


def _start_host_driver(oc_env, host_name, external_token):
    """The Task-T host driver that both capture-and-execute steps share."""
    run_id = unique_workflow_id("run")
    base = DRIVER_EVIDENCE_DIR / f"apic2-{host_name}-{run_id}"
    driver = HostDriver(
        oc_env.driver_python,
        host_name=host_name,
        port=free_port(),
        claims_path=base / "claims.json",
        records_path=base / "records.jsonl",
        state_path=base / "state.json",
        log_path=base / "driver.log",
        env=driver_env(oc_env,
                       OPENAN_CENTER_DISPATCH_KEY=oc_env.dispatch_key,
                       OPENAN_PSOP_ACCESS_TOKEN=external_token),
        center_url=oc_env.base_url,
        registry_url=oc_env.registry_base_url,
        spool_dir=str(base / "spool"),
    )
    driver.wait_healthy()
    return driver


def _poll_driver(driver, predicate, *, timeout=60.0, interval=0.5):
    deadline = time.monotonic() + timeout
    records = driver.records()
    while time.monotonic() < deadline:
        if predicate(records):
            return records
        time.sleep(interval)
        records = driver.records()
    return records


def _driver_shut_down_best_effort(driver):
    problems = driver.shutdown()
    if problems:
        raise RuntimeError(f"driver shutdown problems: {problems}")


def _sse_events(res, label):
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


@getattr(pytest.mark, "FIT-orchestration-center-api-channel-002")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P1
@pytest.mark.full
def test_api_channel_002_retrieval_select_execute_and_host_dispatch(
        oc_client, oc_env, model_stub, external_token, registry_client,
        driver_runtime, cleanup):
    """FIT-orchestration-center-api-channel-002: retrieval entries, select-and-execute, intent-only dispatch."""
    if not oc_env.dispatch_key:
        pytest.skip(
            "OPENAN_CENTER_DISPATCH_KEY is not set (the center under test must "
            "run the same value for the snapshot dispatch chain)")

    run_id = unique_workflow_id("apic2")
    host_name = f"e2e-apic-host-{run_id}"
    psop = host_owned_selfloop_psop(f"e2e-apic2-{run_id}", host=host_name)
    psop_name = psop["name"]

    res = oc_client.create_workflow(psop)
    assert res.status == 201, f"create workflow: HTTP {res.status}: {res.body[:300]}"
    psop_id = psop["id"]
    cleanup.add("delete workflow", _delete_workflow_best_effort, oc_client, psop_id)
    cleanup.add("delete center-booked records for the workflow",
                _delete_workflow_records_best_effort, oc_client, psop_id)
    records_before = _record_ids(oc_client)
    cleanup.add("delete records booked during the case",
                _delete_new_records_best_effort, oc_client, records_before)

    driver = _start_host_driver(oc_env, host_name, external_token)
    cleanup.add("shut down host driver", _driver_shut_down_best_effort, driver)
    card = host_card(host_name, driver.base_url + "/a2a")
    _register_cards(registry_client, cleanup, card)

    matched_query = f"e2e 26-winter channel query {run_id}: run {psop_name} for the fixture."
    unmatched_query = f"e2e 26-winter unmatched channel query {run_id}: nothing matches"

    # Step 1: the retrieval entries agree on the fixture for the matched
    # query and answer empty/null for the unmatched one.
    res = oc_client.retrieve_by_intent(matched_query)
    assert res.status == 200, f"retrieve-by-intent: HTTP {res.status}: {res.body[:300]}"
    data = (res.json or {}).get("data")
    assert isinstance(data, dict) and data.get("id") == psop_id, \
        f"the single-result entry did not return the fixture graph: {res.body[:300]}"
    assert data.get("steps"), "the single-result entry returned no full graph"

    res = oc_client.retrieve_topn_by_intent(matched_query, top_n=3)
    assert res.status == 200, f"retrieve-topn: HTTP {res.status}: {res.body[:300]}"
    entries = (res.json or {}).get("data") or []
    assert [entry.get("workflow_id") for entry in entries] == [psop_id], \
        f"the Top-N route did not select the fixture id: {res.body[:300]}"

    res = oc_client.external_search(matched_query, top_n=3, token=external_token)
    assert res.status == 200, f"external search: HTTP {res.status}: {res.body[:300]}"
    public_entries = (res.json or {}).get("data") or []
    assert [entry.get("workflow_id") for entry in public_entries] == [psop_id], \
        f"the public search did not select the fixture id: {res.body[:300]}"

    res = oc_client.retrieve_by_intent(unmatched_query)
    assert res.status == 200, \
        f"retrieve-by-intent (no match): HTTP {res.status}: {res.body[:300]}"
    assert (res.json or {}).get("data") is None, \
        f"the no-match single-result entry must return null: {res.body[:200]}"
    res = oc_client.retrieve_topn_by_intent(unmatched_query, top_n=3)
    assert res.status == 200, \
        f"retrieve-topn (no match): HTTP {res.status}: {res.body[:300]}"
    assert (res.json or {}).get("data") == [], \
        f"the no-match Top-N route must return an empty list: {res.body[:200]}"
    res = oc_client.external_search(unmatched_query, top_n=3, token=external_token)
    assert res.status == 200, \
        f"external search (no match): HTTP {res.status}: {res.body[:300]}"
    assert (res.json or {}).get("data") == [], \
        f"the no-match public search must return an empty list: {res.body[:200]}"

    # Step 2: the matched task executes the existing PSOP once; the
    # unmatched task emits PSOP_NOT_FOUND with zero dispatch and no creation.
    res = oc_client.external_execute(matched_query, token=external_token,
                                     timeout=180)
    events = _sse_events(res, "matched execute")
    types = [event.get("type") for event in events]
    assert "complete" in types, f"no terminal complete event: {types}"
    records = _poll_driver(driver, lambda state: state.get("invocations"))
    assert len(records.get("invocations", [])) == 1, \
        f"the host executed {len(records.get('invocations', []))} times after the matched task, expected 1"
    captured = records["requests"][-1].get("body") or {}
    metadata = (captured.get("params", {}).get("message", {}) or {}).get("metadata", {})
    assert TASK_T_METADATA_SNAPSHOT in metadata, \
        f"the matched dispatch carries no PSOP snapshot: {sorted(metadata)}"
    execution_id = _driver_execution_id(records)
    record_res = oc_client.get_execution_record(execution_id)
    assert record_res.status == 200, \
        f"center record: HTTP {record_res.status}: {record_res.body[:300]}"
    assert (record_res.json or {}).get("data", {}).get("psop_id") == psop_id, \
        "the booked record names a different workflow"
    cleanup.add("delete execution record", _delete_record_best_effort, oc_client, execution_id)

    ids_after_match = _workflow_ids(oc_client)
    res = oc_client.external_execute(unmatched_query, token=external_token,
                                     timeout=120)
    assert res.status == 200, \
        f"unmatched execute: HTTP {res.status}: {res.body[:400]}"
    assert "PSOP_NOT_FOUND" in res.body, \
        f"the unmatched task emitted no PSOP_NOT_FOUND: {res.body[:300]}"
    records = driver.records()
    assert len(records.get("invocations", [])) == 1, \
        "the unmatched task dispatched a host execution"
    assert _workflow_ids(oc_client) == ids_after_match, \
        "the unmatched task created a PSOP"

    # Step 3: the intent-only dispatch sends no PSOP; the host loads its own
    # and delivers the terminal result.
    res = oc_client.dispatch_intent(matched_query, host_name, budget_seconds=180)
    events = _sse_events(res, "intent dispatch")
    types = [event.get("type") for event in events]
    assert "complete" in types, f"no terminal complete event: {types}"
    records = _poll_driver(
        driver, lambda state: len(state.get("invocations", [])) >= 2)
    assert len(records.get("invocations", [])) == 2, \
        f"the host executed {len(records.get('invocations', []))} times total, expected 2"
    captured = records["requests"][-1].get("body") or {}
    metadata = (captured.get("params", {}).get("message", {}) or {}).get("metadata", {})
    assert TASK_T_METADATA_SNAPSHOT not in metadata, \
        "the intent-only dispatch attached a PSOP snapshot"
    dispatch_execution_id = _driver_execution_id(records, index=1)
    record_res = oc_client.get_execution_record(dispatch_execution_id)
    assert record_res.status == 200, \
        f"center record (dispatch): HTTP {record_res.status}: {record_res.body[:300]}"
    record = (record_res.json or {}).get("data") or {}
    assert record.get("status") == "success", \
        f"the host-loaded execution did not succeed: {record}"
    # The intent-only dispatch attaches no PSOP center-side: the record is
    # booked under the dispatch fallback name, and the Host resolved the
    # workflow itself. The matched intent selects the fixture, whose
    # self-loop task names this host as its agent.
    assert str(record.get("psop_id") or "").startswith("dispatch-"), \
        f"the intent-only dispatch booked a named workflow: {record.get('psop_id')!r}"
    task_requests = [event.get("data") or {} for event in events
                     if event.get("type") == "task_request"]
    assert any(data.get("agent") == host_name for data in task_requests), \
        f"the host ran no self task for the fixture: {task_requests!r:.300}"
    cleanup.add("delete dispatch execution record", _delete_record_best_effort,
                oc_client, dispatch_execution_id)

    # Step 4: the test definitions and records are removed.
    for execution_id in (execution_id, dispatch_execution_id):
        res = oc_client.delete_execution_record(execution_id)
        assert res.status == 200, \
            f"delete record {execution_id}: HTTP {res.status}: {res.body[:300]}"
    res = oc_client.delete_workflow(psop_id)
    assert res.status == 200, \
        f"delete workflow: HTTP {res.status}: {res.body[:300]}"
    assert oc_client.get_workflow(psop_id).status == 404, "the fixture PSOP is still readable"

    # Step 5: the driver stops and the host card leaves the agent store (a
    # passing case owns its cleanup; the failure sweeper never runs), and no
    # record booked during the case survives -- including the unmatched
    # execute's refusal record under the dispatch fallback name.
    problems = driver.shutdown()
    assert not problems, f"host driver shutdown problems: {problems}"
    _deregister_card_best_effort(registry_client, card)
    assert not [c for c in registry_client.cards() if c.get("name") == host_name], \
        "the host card is still registered"
    booked = _record_ids(oc_client) - records_before
    for record_id in sorted(booked):
        res = oc_client.delete_execution_record(record_id)
        assert res.status == 200, \
            f"delete record {record_id}: HTTP {res.status}: {res.body[:300]}"
    assert _record_ids(oc_client) == records_before, \
        "a record booked during the case survived the cleanup"


def _driver_execution_id(records, index=0):
    verified = [entry["verified_execution_id"] for entry in records.get("dispatches", [])
                if entry.get("verified_execution_id")]
    assert len(verified) > index, \
        f"expected at least {index + 1} verified dispatch(es), got {verified}"
    return verified[index]
