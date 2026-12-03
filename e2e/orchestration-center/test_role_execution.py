"""The 26-winter role-execution FIT case for orchestration-center.

The function maps to one reviewed case in
docs/plans/26-winter/testcases-orchestration-center.csv. The chain under test
is the confirmed role-execution flow (REQ74): the read-only preview
``POST /rest/v1/orchestrate/role-execution/preview`` (candidates, issues and
a resolution fingerprint), the confirmed execution
``POST /rest/v1/orchestrate/role-execution/execute`` that refuses a stale
fingerprint with ``RESOLUTION_MISMATCH`` before any transport is built (one
FAILED record keeps the submitted digest), and the fresh-fingerprint run
that dispatches through a real pilot-mode Host driver to the product's
deterministic technical instance.

The role PSOP binds the (role, version, skill) triple the committed
``fixtures/role-registry-e2e.json`` serves, and the execution scope selects
exactly one instance, so selection is deterministic while the controlled
PSOP edit still changes the resolution fingerprint. Deterministic
assertions only; the final step of the case is cleanup.
"""

import json
import time
from pathlib import Path

import pytest

from oc_support.drivers import HostDriver, driver_env, free_port
from oc_support.psops import (
    ORGANIZATION,
    ROLE_SCOPE,
    TECHNICAL_AGENT_A,
    TECHNICAL_INSTANCE_A,
    host_card,
    role_psop,
    unique_workflow_id,
)

pytestmark = [
    getattr(pytest.mark, "orchestration-center"),
    getattr(pytest.mark, "with-workload-cluster"),
    getattr(pytest.mark, "registry-center"),
    getattr(pytest.mark, "host-agent"),
]

DRIVER_EVIDENCE_DIR = Path(__file__).resolve().parent.parent / "evidence" / "orchestration-center" / "driver-runs"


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
    """The live pilot instance card, tagged with the e2e organization."""
    card = pilot.card(city)
    card.setdefault("provider", {})["organization"] = ORGANIZATION
    return card


def _start_role_host_driver(oc_env, registry_url, host_name):
    """One pilot-mode Host driver: the role dispatch target for the case."""
    run_id = unique_workflow_id("run")
    base = DRIVER_EVIDENCE_DIR / f"role-exec-{host_name}-{run_id}"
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


def _poll_driver(driver, predicate, *, timeout=90.0, interval=0.5):
    deadline = time.monotonic() + timeout
    records = driver.records()
    while time.monotonic() < deadline:
        if predicate(records):
            return records
        time.sleep(interval)
        records = driver.records()
    return records


def _record_ids_for(oc, psop_id):
    res = oc.list_execution_records()
    assert res.status == 200, f"list execution records: HTTP {res.status}"
    return {record.get("execution_id") for record in (res.json or {}).get("data") or []
            if record.get("psop_id") == psop_id}


@getattr(pytest.mark, "FIT-orchestration-center-role-execution-001")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P0
@pytest.mark.smoke
def test_role_execution_001_preview_mismatch_then_confirmed_run(
        oc_client, oc_env, registry_client, driver_runtime, technical_pilot,
        cleanup):
    """FIT-orchestration-center-role-execution-001: preview, stale-fingerprint refusal, confirmed dispatch."""
    if not oc_env.role_dispatch_key:
        pytest.skip(
            "ORCH_ROLE_DISPATCH_KEY is not set (the center and the host driver "
            "must run the same value for the role dispatch chain)")
    if len(oc_env.role_dispatch_key.encode()) < 32:
        pytest.skip("ORCH_ROLE_DISPATCH_KEY must be at least 32 bytes")

    run_id = unique_workflow_id("role1")
    host_name = f"e2e-role-host-{run_id}"
    psop_id = f"e2e-role1-{run_id}"

    driver = _start_role_host_driver(oc_env, oc_env.registry_base_url, host_name)
    cleanup.add("shut down host driver", _driver_shut_down_best_effort, driver)
    card_host = host_card(host_name, driver.base_url + "/a2a")
    card_tech_a = _technical_card(technical_pilot, "a")
    card_tech_b = _technical_card(technical_pilot, "b")
    _register_cards(registry_client, cleanup, card_host, card_tech_a, card_tech_b)

    res = oc_client.create_workflow(role_psop(psop_id, f"e2e role pilot {run_id}"))
    assert res.status == 201, f"create workflow: HTTP {res.status}: {res.body[:300]}"
    cleanup.add("delete workflow", _delete_workflow_best_effort, oc_client, psop_id)
    cleanup.add("delete center-booked records for the workflow",
                _delete_workflow_records_best_effort, oc_client, psop_id)
    records_before = _record_ids_for(oc_client, psop_id)
    assert records_before == set(), \
        f"a fresh role workflow already carries records: {records_before}"

    # Step 1: the preview resolves the scope's single instance and exposes a
    # fingerprint; no host task and no execution record exist.
    res = oc_client.role_execution_preview(psop_id, scope=ROLE_SCOPE)
    assert res.status == 200, f"role preview: HTTP {res.status}: {res.body[:400]}"
    preview = (res.json or {}).get("data") or {}
    digest = preview.get("resolution_fingerprint")
    assert isinstance(digest, str) and len(digest) >= 64, \
        f"the preview exposes no resolution fingerprint: {digest!r}"
    units = preview.get("units") or []
    assert units, "the preview carries no selection unit"
    candidates = {candidate.get("instance_id"): candidate.get("agent_name")
                  for unit in units for candidate in unit.get("candidates", [])}
    assert candidates == {TECHNICAL_INSTANCE_A: TECHNICAL_AGENT_A}, \
        f"the preview candidates are not the scope's instance: {candidates}"
    selection = [unit.get("current_selection") for unit in units]
    assert all(item and item.get("instance_id") == TECHNICAL_INSTANCE_A for item in selection), \
        f"the preview does not select the scope's instance: {selection}"
    assert preview.get("can_execute") is True, \
        f"the preview must allow execution: {preview.get('execution_admission')}"
    assert preview.get("issues") == [], f"the preview reports blocking issues: {preview.get('issues')}"
    assert driver.records().get("requests", []) == [], \
        "the read-only preview dispatched a host task"
    assert _record_ids_for(oc_client, psop_id) == set(), \
        "the read-only preview booked an execution record"

    # Step 2: the controlled change (an edited task description in a new
    # revision) invalidates the fingerprint; the confirmed execute refuses
    # with RESOLUTION_MISMATCH, no dispatch, one FAILED record that keeps
    # the submitted digest.
    changed = role_psop(psop_id, f"e2e role pilot {run_id}",
                        description="e2e role pilot step after the controlled change")
    res = oc_client.create_workflow(changed)
    assert res.status == 201, f"save the controlled change: HTTP {res.status}: {res.body[:300]}"

    res = oc_client.role_execution_execute(
        psop_id, digest, scope=ROLE_SCOPE, target_agent=host_name,
        user_intent=f"e2e role execution mismatch {run_id}", budget_seconds=120)
    assert res.status == 200, \
        f"stale-fingerprint execute: HTTP {res.status}: {res.body[:400]}"
    assert "RESOLUTION_MISMATCH" in res.body, \
        f"the stale fingerprint was not refused with RESOLUTION_MISMATCH: {res.body[:300]}"
    assert driver.records().get("requests", []) == [], \
        "the refused execution dispatched a host task"
    mismatch_records = _record_ids_for(oc_client, psop_id)
    assert len(mismatch_records) == 1, \
        f"the refused execution must book exactly one record: {mismatch_records}"
    mismatch_id = mismatch_records.pop()
    cleanup.add("delete mismatch record", _delete_record_best_effort, oc_client, mismatch_id)
    res = oc_client.get_execution_record(mismatch_id)
    assert res.status == 200, f"mismatch record: HTTP {res.status}: {res.body[:300]}"
    record = (res.json or {}).get("data") or {}
    assert record.get("status") == "failed", \
        f"the mismatch record is not failed: {record.get('status')!r}"
    assert record.get("confirm_fingerprint") == digest, \
        f"the mismatch record does not preserve the submitted fingerprint: {record.get('confirm_fingerprint')!r}"

    # Step 3: a fresh preview yields a different fingerprint; the confirmed
    # execute reaches the host once and the record keeps the confirmed
    # snapshot and the successful fixed result.
    res = oc_client.role_execution_preview(psop_id, scope=ROLE_SCOPE)
    assert res.status == 200, f"fresh role preview: HTTP {res.status}: {res.body[:400]}"
    fresh_preview = (res.json or {}).get("data") or {}
    fresh_digest = fresh_preview.get("resolution_fingerprint")
    assert isinstance(fresh_digest, str) and fresh_digest != digest, \
        "the controlled change did not change the resolution fingerprint"

    res = oc_client.role_execution_execute(
        psop_id, fresh_digest, scope=ROLE_SCOPE, target_agent=host_name,
        user_intent=f"e2e role execution confirmed {run_id}", budget_seconds=180)
    assert res.status == 200, \
        f"confirmed execute: HTTP {res.status}: {res.body[:400]}"
    events = []
    for line in res.body.splitlines():
        if line.startswith("data:"):
            try:
                events.append(json.loads(line[5:].strip()))
            except ValueError:
                pass
    assert events, f"the confirmed run streamed no data events: {res.body[:300]}"
    assert any(event.get("type") == "complete" for event in events), \
        f"the confirmed run reached no terminal complete event: {[e.get('type') for e in events]}"

    records = _poll_driver(driver, lambda state: state.get("invocations"))
    assert len(records.get("invocations", [])) == 1, \
        f"the host executed {len(records.get('invocations', []))} times, expected exactly 1"
    assert len(records.get("requests", [])) == 1, \
        f"the host received {len(records.get('requests', []))} dispatches, expected exactly 1"
    verified = [entry["verified_execution_id"] for entry in records.get("dispatches", [])
                if entry.get("verified_execution_id")]
    assert len(verified) == 1, f"expected exactly one verified dispatch, got {verified}"
    # A role run books its record under the frozen resolution id, while the
    # center dispatch proof names the SSE stream's own record id; the
    # resolution event in the confirmed stream is the authoritative link.
    resolution_ids = [event.get("data", {}).get("execution_id")
                      for event in events if event.get("type") == "resolution"]
    assert len(resolution_ids) == 1 and resolution_ids[0], \
        f"the confirmed run streamed no resolution event: {[e.get('type') for e in events]}"
    execution_id = resolution_ids[0]

    res = oc_client.get_execution_record(execution_id)
    assert res.status == 200, \
        f"confirmed record: HTTP {res.status}: {res.body[:300]}"
    record = (res.json or {}).get("data") or {}
    assert record.get("status") == "success", \
        f"the confirmed run is not successful: {record.get('status')!r}"
    assert record.get("confirm_fingerprint") == fresh_digest, \
        "the confirmed record does not preserve the confirmed fingerprint"
    assert record.get("psop_id") == psop_id, \
        f"the confirmed record names another workflow: {record.get('psop_id')!r}"
    # The center books a role run without a host-reported result field; the
    # fixed technical answer survives in the recorded stream events (the
    # technical instance's artifact update carries its JSON evidence).
    events_text = json.dumps(record.get("events") or [], ensure_ascii=False)
    assert TECHNICAL_AGENT_A in events_text or TECHNICAL_INSTANCE_A in events_text, \
        f"the terminal record carries no fixed technical result: {events_text[:400]}"

    # Step 4: the workflow, the cards and both attempt records are removed.
    for record_id in (mismatch_id, execution_id):
        res = oc_client.delete_execution_record(record_id)
        assert res.status == 200, \
            f"delete record {record_id}: HTTP {res.status}: {res.body[:300]}"
    res = oc_client.delete_workflow(psop_id)
    assert res.status == 200, \
        f"delete workflow: HTTP {res.status}: {res.body[:300]}"
    assert oc_client.get_workflow(psop_id).status == 404, "the role workflow is still readable"
    assert _record_ids_for(oc_client, psop_id) == set(), \
        "a role-attempt record survived the cleanup"

    # Step 5: the driver stops and the case-owned cards leave the agent
    # store (a passing case owns its cleanup; the failure sweeper never
    # runs). The technical instance cards are best-effort: the session's
    # instance pair owns their lifecycle.
    problems = driver.shutdown()
    assert not problems, f"host driver shutdown problems: {problems}"
    _deregister_card_best_effort(registry_client, card_host)
    _deregister_card_best_effort(registry_client, card_tech_a)
    _deregister_card_best_effort(registry_client, card_tech_b)
    assert not [c for c in registry_client.cards() if c.get("name") == host_name], \
        "the role host card is still registered"
