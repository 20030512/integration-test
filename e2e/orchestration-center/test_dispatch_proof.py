"""The 26-winter dispatch-proof FIT cases for orchestration-center.

Every function maps to one reviewed case in
docs/plans/26-winter/testcases-orchestration-center.csv. The chain under test
is the signed center dispatch: the center embeds an HMAC proof over the
execution id into the A2A Task-T message (``__orch_center_dispatch__``) for
the PSOP-declared ``workflow_host``; a standalone Host Agent driver (a real
``HostAgentExecutor`` behind ``create_agent_app``) verifies, claims and
executes it exactly once, and rejects replays and credential-less snapshots.
Deterministic assertions only; the final step of every case is cleanup.
"""

import copy
import json
import time
from pathlib import Path
from uuid import uuid4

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
HOST_A = "e2e-host-a"
HOST_B = "e2e-host-b"
PROOF_KEY_METADATA = "__orch_center_dispatch__"
SNAPSHOT_METADATA = "__orch_psop__"
ALREADY_RECEIVED = "Center execution dispatch was already received"
SNAPSHOT_REJECTED = "PSOP snapshots require an authenticated center dispatch"


def _delete_workflow_best_effort(oc, workflow_id):
    res = oc.delete_workflow(workflow_id)
    if res.status not in (200, 404):
        raise RuntimeError(f"DELETE workflow {workflow_id} -> HTTP {res.status}")


def _delete_record_best_effort(oc, execution_id):
    res = oc.delete_execution_record(execution_id)
    if res.status not in (200, 404):
        raise RuntimeError(f"DELETE record {execution_id} -> HTTP {res.status}")


def _delete_workflow_records_best_effort(oc, workflow_id):
    """Sweep every center-booked record for one workflow (failure path).

    The center books a record for every dispatch it streams -- even when the
    SSE run ends in an error event before the case learns the execution id.
    Listing by ``psop_id`` finds those records so an interrupted case cannot
    leak them.
    """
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


def _create_workflow(oc, cleanup, psop):
    res = oc.create_workflow(psop)
    assert res.status == 201, f"create workflow: HTTP {res.status}: {res.body[:300]}"
    cleanup.add("delete workflow", _delete_workflow_best_effort, oc, psop["id"])
    return psop["id"]


def _start_host_driver(oc_env, registry_url, host_name):
    """Start one driver Host Agent; the caller shuts it down in cleanup."""
    run_id = unique_workflow_id("run")
    base = DRIVER_EVIDENCE_DIR / f"dispatch-{host_name}-{run_id}"
    driver = HostDriver(
        oc_env.driver_python,
        host_name=host_name,
        port=free_port(),
        claims_path=base / "claims.json",
        records_path=base / "records.jsonl",
        state_path=base / "state.json",
        log_path=base / "driver.log",
        env=driver_env(oc_env, OPENAN_CENTER_DISPATCH_KEY=oc_env.dispatch_key),
        center_url=oc_env.base_url,
        registry_url=registry_url,
        spool_dir=str(base / "spool"),
    )
    driver.wait_healthy()
    return driver


def _run_sse(oc_client, psop_id, label, budget_seconds=120):
    """GET /rest/v1/orchestrate/execute?psop_id= and decode the SSE events."""
    res = oc_client.execute_workflow_sse(psop_id, budget_seconds=budget_seconds)
    assert res.status == 200, f"{label}: HTTP {res.status}: {res.body[:400]}"
    events = []
    for line in res.body.splitlines():
        if line.startswith("data:"):
            try:
                events.append(json.loads(line[5:].strip()))
            except ValueError:
                pass
    assert events, f"{label}: the SSE stream carried no data events: {res.body[:300]}"
    types = [event.get("type") for event in events]
    assert "complete" in types, f"{label}: no terminal complete event: {types}"
    return events, types


def _poll_driver(driver, predicate, *, timeout=45.0, interval=0.5):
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


def _verified_execution_id(records):
    verified = [entry["verified_execution_id"] for entry in records.get("dispatches", [])
                if entry.get("verified_execution_id")]
    assert len(verified) == 1, f"expected exactly one verified dispatch, got {verified}"
    return verified[0]


@getattr(pytest.mark, "FIT-orchestration-center-dispatch-proof-001")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P1
@pytest.mark.full
def test_dispatch_proof_001_signed_dispatch_and_replay_rejected(
        oc_client, oc_env, registry_client, driver_runtime, cleanup):
    """FIT-orchestration-center-dispatch-proof-001: The host claims a signed dispatch once and rejects replays."""
    if not oc_env.dispatch_key:
        pytest.skip(
            "OPENAN_CENTER_DISPATCH_KEY is not set (the center under test must "
            "run the same value for the signed dispatch chain)")
    if len(oc_env.dispatch_key.encode()) < 32:
        pytest.skip("OPENAN_CENTER_DISPATCH_KEY must be at least 32 bytes")

    driver = _start_host_driver(oc_env, oc_env.registry_base_url, HOST_A)
    cleanup.add("shut down host driver", _driver_shut_down_best_effort, driver)

    card = host_card(HOST_A, driver.base_url + "/a2a")
    _register_cards(registry_client, cleanup, card)

    psop_id = unique_workflow_id("e2e-dp1")
    _create_workflow(oc_client, cleanup, host_owned_selfloop_psop(psop_id, host=HOST_A))
    cleanup.add("delete center-booked records for the workflow",
                _delete_workflow_records_best_effort, oc_client, psop_id)

    # Step 1: start the fixture once; the center dispatches a signed message.
    events, types = _run_sse(oc_client, psop_id, "dispatch run")
    starts = [event for event in events if event.get("type") == "start"]
    assert any(event.get("data", {}).get("workflow_id") == psop_id for event in starts), \
        f"the start event carries no expected workflow id: {starts}"
    assert any(event.get("data", {}).get("target_agent") == HOST_A for event in starts), \
        f"the start event names no target host: {starts}"

    # Step 2: the host executed once; the center booked the record.
    records = _poll_driver(driver, lambda state: state.get("invocations"))
    assert len(records.get("requests", [])) == 1, \
        f"expected exactly one A2A dispatch request, got {len(records.get('requests', []))}"
    captured = records["requests"][0]
    body = captured.get("body")
    assert isinstance(body, dict), f"the captured request is not JSON: {captured!r:.200}"
    execution_id = _verified_execution_id(records)
    claims = records.get("claims", [])
    assert claims and claims[0]["outcome"] == "claimed", f"no claimed dispatch: {claims}"
    assert len(records.get("invocations", [])) == 1, \
        f"the host executed {len(records.get('invocations', []))} times, expected exactly 1"

    res = oc_client.get_execution_record(execution_id)
    assert res.status == 200, f"center record: HTTP {res.status}: {res.body[:300]}"
    record = (res.json or {}).get("data") or {}
    assert record.get("status") == "success", f"the booked record is not successful: {record}"
    res = oc_client.get_execution_events(execution_id)
    assert res.status == 404, \
        f"the independent observation events route must 404 for a center-booked id: HTTP {res.status}"
    cleanup.add("delete execution record", _delete_record_best_effort, oc_client, execution_id)

    # Step 3: replay the captured signed message under a fresh envelope.
    replay = copy.deepcopy(body)
    replay["id"] = 424242
    _fresh_message_identity(replay)
    res = driver.post_jsonrpc(replay)
    assert res.status == 200, f"replay POST: HTTP {res.status}: {res.body[:300]}"
    records = _poll_driver(
        driver, lambda state: len(state.get("claims", [])) >= 2
        and any(u.get("error") for u in state.get("task_updates", [])))
    claims = records.get("claims", [])
    assert claims[-1]["outcome"] == "rejected" and ALREADY_RECEIVED in claims[-1].get("error", ""), \
        f"the replay was not rejected as already received: {claims}"
    updates = [u for u in records.get("task_updates", []) if u.get("event_type") == "error"]
    assert updates and ALREADY_RECEIVED in (updates[-1].get("error") or updates[-1].get("text") or ""), \
        f"no failed task status for the replay: {records.get('task_updates')!r:.400}"
    assert len(records.get("invocations", [])) == 1, "the replay created a second execution"

    # Step 4: the same snapshot with the dispatch proof removed is rejected.
    unsigned = copy.deepcopy(body)
    _fresh_message_identity(unsigned)
    metadata = unsigned.get("params", {}).get("message", {}).get("metadata", {})
    assert PROOF_KEY_METADATA in metadata, \
        f"the captured message carries no dispatch proof: {sorted(metadata)}"
    metadata.pop(PROOF_KEY_METADATA)
    assert SNAPSHOT_METADATA in metadata, "the captured message carries no PSOP snapshot"
    res = driver.post_jsonrpc(unsigned)
    assert res.status == 200, f"unsigned snapshot POST: HTTP {res.status}: {res.body[:300]}"
    records = _poll_driver(
        driver, lambda state: sum(1 for u in state.get("task_updates", [])
                                  if SNAPSHOT_REJECTED in (u.get("error") or u.get("text") or "")) >= 1)
    rejected = [u for u in records.get("task_updates", [])
                if SNAPSHOT_REJECTED in (u.get("error") or u.get("text") or "")]
    assert rejected, "the credential-less snapshot was not rejected"
    assert len(records.get("invocations", [])) == 1, "the snapshot created a workflow execution"

    # Step 5: remove the test-owned record, workflow and host card.
    res = oc_client.delete_execution_record(execution_id)
    assert res.status == 200, f"delete record: HTTP {res.status}: {res.body[:300]}"
    assert oc_client.get_execution_record(execution_id).status == 404, "record still queryable"
    res = oc_client.delete_workflow(psop_id)
    assert res.status == 200, f"delete workflow: HTTP {res.status}: {res.body[:300]}"
    assert oc_client.get_workflow(psop_id).status == 404, "workflow still queryable"
    _deregister_card_best_effort(registry_client, card)
    assert not [c for c in registry_client.cards() if c.get("name") == HOST_A], \
        "the host card is still registered"
    # The driver is the case's own subprocess: a passing case stops it here
    # (the failure sweeper's shutdown entry would otherwise never run).
    problems = driver.shutdown()
    assert not problems, f"host driver shutdown problems: {problems}"


def _fresh_message_identity(body: dict) -> None:
    """Re-key the A2A envelope so the replay is a new message, not a byte-duplicate.

    ``taskId`` is deliberately left untouched: the captured dispatch message
    starts a new task (empty taskId), and injecting a random taskId would make
    the a2a layer fail with task-not-found before the host executor -- and the
    claim guard it must trip -- ever run.
    """
    message = body.get("params", {}).get("message", {})
    if message.get("messageId"):
        message["messageId"] = str(uuid4())
    if message.get("contextId"):
        message["contextId"] = str(uuid4())


@getattr(pytest.mark, "FIT-orchestration-center-dispatch-proof-002")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P1
@pytest.mark.full
def test_dispatch_proof_002_workflow_host_routing(
        oc_client, oc_env, registry_client, driver_runtime, cleanup):
    """FIT-orchestration-center-dispatch-proof-002: Only the PSOP-declared host accepts the dispatch."""
    if not oc_env.dispatch_key:
        pytest.skip(
            "OPENAN_CENTER_DISPATCH_KEY is not set (the center under test must "
            "run the same value for the signed dispatch chain)")
    if len(oc_env.dispatch_key.encode()) < 32:
        pytest.skip("OPENAN_CENTER_DISPATCH_KEY must be at least 32 bytes")

    driver_a = _start_host_driver(oc_env, oc_env.registry_base_url, HOST_A)
    cleanup.add("shut down host driver a", _driver_shut_down_best_effort, driver_a)
    driver_b = _start_host_driver(oc_env, oc_env.registry_base_url, HOST_B)
    cleanup.add("shut down host driver b", _driver_shut_down_best_effort, driver_b)

    card_a = host_card(HOST_A, driver_a.base_url + "/a2a")
    card_b = host_card(HOST_B, driver_b.base_url + "/a2a")
    _register_cards(registry_client, cleanup, card_a, card_b)

    psop_b = unique_workflow_id("e2e-dp2b")
    _create_workflow(oc_client, cleanup, host_owned_selfloop_psop(psop_b, host=HOST_B))
    cleanup.add("delete center-booked records for the workflow",
                _delete_workflow_records_best_effort, oc_client, psop_b)
    psop_a = unique_workflow_id("e2e-dp2a")
    _create_workflow(oc_client, cleanup, host_owned_selfloop_psop(psop_a, host=HOST_A))
    cleanup.add("delete center-booked records for the workflow",
                _delete_workflow_records_best_effort, oc_client, psop_a)

    # Step 1: the host-b PSOP dispatches; the start carries the workflow id.
    events, _ = _run_sse(oc_client, psop_b, "host-b run")
    starts = [event for event in events if event.get("type") == "start"]
    assert any(event.get("data", {}).get("workflow_id") == psop_b for event in starts), starts

    # Step 2: only host-b accepted an invocation for that execution id.
    records_b = _poll_driver(driver_b, lambda state: state.get("invocations"))
    execution_b = _verified_execution_id(records_b)
    assert len(records_b.get("invocations", [])) == 1, \
        f"host-b executed {len(records_b.get('invocations', []))} times, expected 1"
    records_a = driver_a.records()
    assert not records_a.get("invocations"), \
        f"host-a must not execute the host-b dispatch: {records_a.get('invocations')}"
    assert not [d for d in records_a.get("dispatches", []) if d.get("verified_execution_id")], \
        f"host-a verified a dispatch it must not receive: {records_a.get('dispatches')}"
    res = oc_client.get_execution_record(execution_b)
    assert res.status == 200 and (res.json or {}).get("data", {}).get("status") == "success", \
        f"host-b run's record: HTTP {res.status}: {res.body[:200]}"
    cleanup.add("delete execution record b", _delete_record_best_effort, oc_client, execution_b)

    # Step 3: the host-a PSOP has a distinct execution; only host-a accepts it.
    events, _ = _run_sse(oc_client, psop_a, "host-a run")
    records_a = _poll_driver(driver_a, lambda state: state.get("invocations"))
    execution_a = _verified_execution_id(records_a)
    assert execution_a != execution_b, "the two runs share an execution id"
    assert len(records_a.get("invocations", [])) == 1, \
        f"host-a executed {len(records_a.get('invocations', []))} times, expected 1"
    records_b_after = driver_b.records()
    assert len(records_b_after.get("invocations", [])) == 1, \
        f"host-b executed again for the host-a dispatch: {records_b_after.get('invocations')}"
    res = oc_client.get_execution_record(execution_a)
    assert res.status == 200 and (res.json or {}).get("data", {}).get("status") == "success", \
        f"host-a run's record: HTTP {res.status}: {res.body[:200]}"
    cleanup.add("delete execution record a", _delete_record_best_effort, oc_client, execution_a)

    # Step 4: both records and workflows are removed and re-queries return 404.
    for execution_id in (execution_a, execution_b):
        res = oc_client.delete_execution_record(execution_id)
        assert res.status == 200, f"delete record {execution_id}: HTTP {res.status}: {res.body[:300]}"
        assert oc_client.get_execution_record(execution_id).status == 404, \
            f"record {execution_id} still queryable"
    for workflow_id in (psop_a, psop_b):
        res = oc_client.delete_workflow(workflow_id)
        assert res.status == 200, f"delete workflow {workflow_id}: HTTP {res.status}: {res.body[:300]}"
        assert oc_client.get_workflow(workflow_id).status == 404, \
            f"workflow {workflow_id} still queryable"
    for card in (card_a, card_b):
        _deregister_card_best_effort(registry_client, card)
    names = {c.get("name") for c in registry_client.cards()}
    assert not (names & {HOST_A, HOST_B}), "a host card is still registered"
    # Both drivers are the case's own subprocesses: a passing case stops them
    # here (the failure sweeper's shutdown entries would otherwise never run).
    for host_driver in (driver_a, driver_b):
        problems = host_driver.shutdown()
        assert not problems, f"host driver shutdown problems: {problems}"
