"""The 26-winter sandbox-verify FIT cases for orchestration-center.

Every function maps to one reviewed case in
docs/plans/26-winter/testcases-orchestration-center.csv (all 15 Automatable=Yes).
The dry run under test is the stub-based sandbox verification against a real
orchestration-center + registry-center deployment, with domain agent
endpoints intentionally never started. Deterministic assertions only (status
codes, envelope fields, report fields, event type sequences); LLM-generated
text is never asserted and the final step of every case is cleanup.
"""

import json

import pytest

from utils.psops import (
    EMPTY_PROBE_NAME,
    EMPTY_PROBE_ORG,
    agent_scoped_template,
    boundary_templates,
    cyclic_psop,
    draft_snapshot,
    isolated_psop,
    linear_psop,
    make_card,
    missing_agent_psop,
    one_step_psop,
    parallel_merge_psop,
    snapshot_missing_name,
    specificity_ladder_templates,
    step_scoped_template,
    two_subtask_psop,
    workflow_id,
)

pytestmark = [
    getattr(pytest.mark, "orchestration-center"),
    getattr(pytest.mark, "with-workload-cluster"),
    getattr(pytest.mark, "registry-center"),
]

RISK_STATIC_FAILED = "Static validation failed; Stub execution was not started."
SUGGESTION_INSPECT_ERROR = "Inspect the first workflow error event and the affected downstream steps."
SUGGESTION_SUCCESS_SCOPE = (
    "Sandbox success validates structure and scheduling, not real Agent business output."
)
NEGOTIATION_EVENT_TYPES = ("agent_request", "negotiation_request", "negotiation_resolved", "agent_response")


# ---- shared flows ----------------------------------------------------------


def _payload(res, label):
    body = res.json
    assert isinstance(body, dict), f"{label}: expected a JSON object, got HTTP {res.status}: {res.body[:300]}"
    return body


def _assert_success(res, label, expected_status=200):
    assert res.status == expected_status, f"{label}: HTTP {res.status}: {res.body[:300]}"
    body = _payload(res, label)
    assert body.get("status") == "success", f"{label}: unexpected envelope: {res.body[:300]}"
    return body


def _assert_error_envelope(res, expected_status, label):
    assert res.status == expected_status, f"{label}: HTTP {res.status}: {res.body[:300]}"
    body = _payload(res, label)
    assert body.get("code") == expected_status, f"{label}: envelope code mismatch: {res.body[:300]}"
    assert body.get("status") == "error", f"{label}: unexpected envelope: {res.body[:300]}"
    assert body.get("data") is None, f"{label}: error envelope must carry data=null: {res.body[:300]}"
    return body


def _deregister_card_best_effort(registry, card):
    res = registry.delete_card(card["provider"]["organization"], card["name"])
    if res.status not in (200, 201, 204, 404):
        raise RuntimeError(f"DELETE {card['name']} -> HTTP {res.status}")


def _register_cards(registry, cleanup, *cards):
    """Register the case's cards; the failure-path plan deregisters them LIFO."""
    for card in cards:
        # Idempotent against a dirty previous run: drop a leftover first.
        registry.delete_card(card["provider"]["organization"], card["name"])
        res = registry.register_cards([card])
        assert res.status in (200, 201), (
            f"register {card['name']}: HTTP {res.status} {res.body[:300]}")
        cleanup.add(f"deregister {card['name']}", _deregister_card_best_effort, registry, card)


def _assert_card_deregistered(registry, card):
    res = registry.get_card(card["provider"]["organization"], card["name"])
    assert res.status == 200, f"card detail re-query: HTTP {res.status} {res.body[:300]}"
    body = res.json or {}
    assert body.get("agentCards") == [], f"card {card['name']} still registered: {res.body[:300]}"


def _delete_workflow_best_effort(oc, workflow_id):
    res = oc.delete_workflow(workflow_id)
    if res.status not in (200, 404):
        raise RuntimeError(f"DELETE workflow {workflow_id} -> HTTP {res.status}")


def _create_workflow(oc, cleanup, psop):
    res = oc.create_workflow(psop)
    body = _assert_success(res, "create workflow", expected_status=201)
    workflow_id = body["data"]["workflow_id"]
    assert workflow_id == psop["id"], f"workflow_id mismatch: {workflow_id} != {psop['id']}"
    cleanup.add(f"delete workflow {workflow_id}", _delete_workflow_best_effort, oc, workflow_id)
    return workflow_id


def _delete_workflow_and_verify(oc, workflow_id):
    _assert_success(oc.delete_workflow(workflow_id), f"delete workflow {workflow_id}")
    gone = oc.get_workflow(workflow_id)
    assert gone.status == 404, f"workflow {workflow_id} still queryable: HTTP {gone.status}"
    body = gone.json or {}
    assert body.get("code") == 404 and body.get("status") == "error"


def _delete_verification_best_effort(oc, verification_id):
    res = oc.delete_verification(verification_id)
    if res.status not in (200, 404):
        raise RuntimeError(f"DELETE verification {verification_id} -> HTTP {res.status}")


def _start_run(oc, cleanup, workflow_id, *, scenario, lang="en", templates=None, psop=None):
    res = oc.run_sandbox(workflow_id, scenario=scenario, lang=lang,
                         templates=templates, psop=psop)
    body = _assert_success(res, "start dry-run", expected_status=202)
    data = body["data"]
    assert data.get("status") == "queued", f"dry-run did not queue: {data}"
    verification_id = data.get("verification_id")
    assert verification_id, f"verification_id is empty: {data}"
    cleanup.add(f"delete verification {verification_id}",
                _delete_verification_best_effort, oc, verification_id)
    return verification_id


def _wait_for_report(oc, verification_id):
    data = oc.wait_for_report(verification_id)
    assert data.get("status") == "completed", (
        f"verification {verification_id} ended with status={data.get('status')!r}")
    report = data.get("report")
    assert isinstance(report, dict), f"completed verification carries no report: {data}"
    return report


def _delete_verification(oc, verification_id):
    body = _assert_success(oc.delete_verification(verification_id),
                           f"delete verification {verification_id}")
    assert body["data"].get("deleted") == verification_id, body
    gone = oc.get_verification(verification_id)
    assert gone.status == 404, f"verification {verification_id} still queryable: HTTP {gone.status}"


def _events(oc, verification_id):
    body = _assert_success(oc.get_verification_events(verification_id),
                           f"get events {verification_id}")
    events = body["data"]
    assert isinstance(events, list) and events, f"events list is empty: {events!r}"
    return events


def _static_check(report, check_id):
    for check in report.get("static_checks", []):
        if check.get("check_id") == check_id:
            return check
    raise AssertionError(f"static check {check_id!r} not found: {report.get('static_checks')!r:.300}")


def _cleanup_cards(registry, *cards):
    for card in cards:
        _deregister_card_best_effort(registry, card)
        _assert_card_deregistered(registry, card)


# ---- cases ------------------------------------------------------------------


@getattr(pytest.mark, "FIT-orchestration-center-sandbox-verify-001")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P0
@pytest.mark.smoke
def test_sandbox_verify_001_dry_run_valid_psop_with_generated_stubs(oc_client, registry_client, cleanup):
    """FIT-orchestration-center-sandbox-verify-001: Dry-run a valid PSOP with generated stub agents

    step_1 -> step_2 -> endNode with two registered Task-T cards whose A2A
    endpoints are never started: the dry run passes static validation, executes
    through generated stubs only, and cleanup removes all three fixtures.
    """
    card_a = make_card("agent-a", "skill-a")
    card_b = make_card("agent-b", "skill-b")
    _register_cards(registry_client, cleanup, card_a, card_b)
    wf_id = _create_workflow(oc_client, cleanup, linear_psop(workflow_id("001")))

    verification_id = _start_run(oc_client, cleanup, wf_id, scenario="success")
    report = _wait_for_report(oc_client, verification_id)

    assert report["verdict"] == "pass"
    assert report["mode"] == "sandbox"
    assert report["verification_scope"] == "structure_and_stub_execution"
    assert report["route_policy"] == "always_allow_stub"
    checks = report["static_checks"]
    assert all(check["status"] == "pass" for check in checks), checks
    assert {"structure.cycle", "structure.reachability", "agents.missing",
            "agents.task_t_extension"} <= {check["check_id"] for check in checks}
    assert report["execution_path"] == ["step_1", "step_2"]
    interactions = report["stub_interactions"]
    assert len(interactions) == 2
    for interaction in interactions:
        assert interaction["task_state"] == "TASK_STATE_COMPLETED"
        assert interaction["template_id"] == "generated-card-default"
    assert report["risks"] == []
    assert report["error"] is None

    event_types = {event.get("type") for event in _events(oc_client, verification_id)}
    assert {"step_start", "agent_request", "agent_response", "complete"} <= event_types

    # Cleanup (CSV step 5).
    _delete_verification(oc_client, verification_id)
    _delete_workflow_and_verify(oc_client, wf_id)
    _cleanup_cards(registry_client, card_a, card_b)


@getattr(pytest.mark, "FIT-orchestration-center-sandbox-verify-002")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P0
@pytest.mark.smoke
def test_sandbox_verify_002_context_passed_to_merge_step(oc_client, registry_client, cleanup):
    """FIT-orchestration-center-sandbox-verify-002: Dry-run verifies context passed to the merge step

    Two parallel diagnose steps both jump to a SelfLoop merge step with
    context_from=[diagnose_city1, diagnose_city2]: the merge entry of
    context_trace must carry exactly both upstream outputs, and the local
    SelfLoop step adds no stub interaction.
    """
    card = make_card("agent-a", "skill-a")
    _register_cards(registry_client, cleanup, card)
    wf_id = _create_workflow(oc_client, cleanup, parallel_merge_psop(workflow_id("002")))

    verification_id = _start_run(oc_client, cleanup, wf_id, scenario="success")
    report = _wait_for_report(oc_client, verification_id)

    assert report["verdict"] == "pass"
    path = report["execution_path"]
    assert len(path) == 3, path
    assert set(path[:2]) == {"diagnose_city1", "diagnose_city2"}, path
    assert path[-1] == "merge", path
    merge_traces = [trace for trace in report["context_trace"] if trace["step"] == "merge"]
    assert merge_traces, report["context_trace"]
    assert set(merge_traces[0]["upstream_steps"]) == {"diagnose_city1", "diagnose_city2"}
    assert merge_traces[0]["upstream_result_count"] == 2
    assert len(report["stub_interactions"]) == 2

    # Cleanup (CSV step 4).
    _delete_verification(oc_client, verification_id)
    _delete_workflow_and_verify(oc_client, wf_id)
    _cleanup_cards(registry_client, card)


@getattr(pytest.mark, "FIT-orchestration-center-sandbox-verify-003")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P1
@pytest.mark.full
def test_sandbox_verify_003_cycle_blocks_dry_run(oc_client, registry_client, cleanup):
    """FIT-orchestration-center-sandbox-verify-003: Block the dry-run when the PSOP has a cycle

    step_1 -> step_2 -> step_1 is accepted by the workflow API but must fail
    static validation (structure.cycle) before any stub execution starts.
    """
    card_a = make_card("agent-a", "skill-a")
    card_b = make_card("agent-b", "skill-b")
    _register_cards(registry_client, cleanup, card_a, card_b)
    wf_id = _create_workflow(oc_client, cleanup, cyclic_psop(workflow_id("003")))

    verification_id = _start_run(oc_client, cleanup, wf_id, scenario="success")
    report = _wait_for_report(oc_client, verification_id)

    assert report["verdict"] == "fail"
    assert report["error"] is None
    assert report["execution_path"] == []
    assert report["context_trace"] == []
    assert report["stub_interactions"] == []
    assert report["risks"] == [RISK_STATIC_FAILED]
    cycle = _static_check(report, "structure.cycle")
    assert cycle["status"] == "fail"
    assert cycle["affected"], cycle
    assert "Cycle detected" in cycle["detail"], cycle

    # Cleanup (CSV step 4).
    _delete_verification(oc_client, verification_id)
    _delete_workflow_and_verify(oc_client, wf_id)
    _cleanup_cards(registry_client, card_a, card_b)


@getattr(pytest.mark, "FIT-orchestration-center-sandbox-verify-004")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P1
@pytest.mark.full
def test_sandbox_verify_004_error_scenario_reports_failed_dry_run(oc_client, registry_client, cleanup):
    """FIT-orchestration-center-sandbox-verify-004: Report the stub error scenario as a failed dry-run

    scenario=error must produce a fail verdict whose first stub interaction
    carries TASK_STATE_FAILED/stub.task_failed and whose risks explain the
    intentional failure.
    """
    card_a = make_card("agent-a", "skill-a")
    card_b = make_card("agent-b", "skill-b")
    _register_cards(registry_client, cleanup, card_a, card_b)
    wf_id = _create_workflow(oc_client, cleanup, linear_psop(workflow_id("004")))

    verification_id = _start_run(oc_client, cleanup, wf_id, scenario="error")
    report = _wait_for_report(oc_client, verification_id)

    assert report["verdict"] == "fail"
    assert report["scenario"] == "error"
    assert report["execution_path"] == ["step_1"], report["execution_path"]
    interactions = report["stub_interactions"]
    assert interactions, report
    assert interactions[0]["scenario"] == "error"
    assert interactions[0]["task_state"] == "TASK_STATE_FAILED"
    assert interactions[0]["error_code"] == "stub.task_failed"
    assert any(risk == "An intentional Stub error scenario was selected; report failures are expected."
               for risk in report["risks"]), report["risks"]
    assert any(risk.startswith("Step step_1 failed:") for risk in report["risks"]), report["risks"]
    assert SUGGESTION_INSPECT_ERROR in report["suggestions"], report["suggestions"]

    # Cleanup (CSV step 4).
    _delete_verification(oc_client, verification_id)
    _delete_workflow_and_verify(oc_client, wf_id)
    _cleanup_cards(registry_client, card_a, card_b)


@getattr(pytest.mark, "FIT-orchestration-center-sandbox-verify-005")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P1
@pytest.mark.full
def test_sandbox_verify_005_unregistered_task_agent_fails_static(oc_client, registry_client, cleanup):
    """FIT-orchestration-center-sandbox-verify-005: Fail the dry-run when a task agent is unregistered

    Only step_1's card is registered; step_2 references missing-agent. Static
    validation fails with agents.missing and no stub interaction is simulated.
    """
    card_a = make_card("agent-a", "skill-a")
    _register_cards(registry_client, cleanup, card_a)
    wf_id = _create_workflow(oc_client, cleanup, missing_agent_psop(workflow_id("005")))

    verification_id = _start_run(oc_client, cleanup, wf_id, scenario="success")
    report = _wait_for_report(oc_client, verification_id)

    assert report["verdict"] == "fail"
    missing = _static_check(report, "agents.missing")
    assert missing["status"] == "fail"
    assert "step_2.subtasks[0].missing-agent" in missing["affected"], missing
    assert report["execution_path"] == []
    assert report["stub_interactions"] == []
    assert report["risks"] == [RISK_STATIC_FAILED]

    # Cleanup (CSV step 4).
    _delete_verification(oc_client, verification_id)
    _delete_workflow_and_verify(oc_client, wf_id)
    _cleanup_cards(registry_client, card_a)


@getattr(pytest.mark, "FIT-orchestration-center-sandbox-verify-006")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P1
@pytest.mark.full
def test_sandbox_verify_006_step_and_agent_scoped_templates(oc_client, registry_client, cleanup):
    """FIT-orchestration-center-sandbox-verify-006: Apply a step-scoped stub template to the dry-run

    Templates persist through PUT/GET and also apply from the run body: T1
    (step_1, subtask 0) renders whitelisted variables for step_1, T2
    (agent-scoped) answers step_2.
    """
    card_a = make_card("agent-a", "skill-a")
    card_b = make_card("agent-b", "skill-b")
    _register_cards(registry_client, cleanup, card_a, card_b)
    wf_id = _create_workflow(oc_client, cleanup, linear_psop(workflow_id("006")))
    t1 = step_scoped_template(wf_id)
    t2 = agent_scoped_template()

    body = _assert_success(oc_client.put_templates(wf_id, [t1, t2]),
                           "save templates")
    assert body["data"]["template_count"] == 2, body
    stored = _assert_success(oc_client.get_templates(wf_id), "read templates")["data"]
    assert len(stored) == 2, stored
    entries = {entry["template_id"]: entry for entry in stored}
    for saved in (t1, t2):
        entry = entries[saved["template_id"]]
        assert entry["workflow_id"] == saved.get("workflow_id")
        assert entry["step"] == saved.get("step")
        assert entry["agent"] == saved.get("agent")
        assert entry["response_text"] == saved["response_text"]

    verification_id = _start_run(oc_client, cleanup, wf_id,
                                  scenario="success", templates=[t1, t2])
    report = _wait_for_report(oc_client, verification_id)

    assert report["verdict"] == "pass"
    by_step = {interaction["step"]: interaction for interaction in report["stub_interactions"]}
    assert by_step["step_1"]["template_id"] == t1["template_id"], by_step["step_1"]
    assert by_step["step_1"]["response_text"] == "stub step_1/skill-a", by_step["step_1"]
    assert by_step["step_2"]["template_id"] == t2["template_id"], by_step["step_2"]
    assert by_step["step_2"]["response_text"] == "agent-b default", by_step["step_2"]

    # Cleanup (CSV step 5).
    _delete_verification(oc_client, verification_id)
    reset = _assert_success(oc_client.put_templates(wf_id, []), "reset templates")
    assert reset["data"]["template_count"] == 0, reset
    _delete_workflow_and_verify(oc_client, wf_id)
    _cleanup_cards(registry_client, card_a, card_b)


@getattr(pytest.mark, "FIT-orchestration-center-sandbox-verify-007")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P2
@pytest.mark.full
def test_sandbox_verify_007_invalid_template_payloads_rejected(oc_client, registry_client, cleanup):
    """FIT-orchestration-center-sandbox-verify-007: Reject invalid stub template payloads with 400

    Extra fields, an out-of-range delay_ms and 201 entries are rejected with
    400 and nothing is stored; the 200-entry boundary is accepted.
    """
    card_a = make_card("agent-a", "skill-a")
    _register_cards(registry_client, cleanup, card_a)
    wf_id = _create_workflow(oc_client, cleanup, one_step_psop(workflow_id("007")))

    _assert_error_envelope(
        oc_client.put_templates(wf_id, [{"response_text": "ok", "unknown_field": 1}]),
        400, "extra-field template")
    _assert_error_envelope(
        oc_client.put_templates(wf_id, [{"response_text": "ok", "delay_ms": 10001}]),
        400, "out-of-range delay_ms")
    _assert_error_envelope(
        oc_client.put_templates(wf_id, boundary_templates(201)),
        400, "201 template entries")
    stored = _assert_success(oc_client.get_templates(wf_id), "templates after rejects")["data"]
    assert stored == [], stored

    accepted = _assert_success(oc_client.put_templates(wf_id, boundary_templates(200)),
                               "200 template entries")
    assert accepted["data"]["template_count"] == 200, accepted
    stored = _assert_success(oc_client.get_templates(wf_id), "templates after accept")["data"]
    assert len(stored) == 200, len(stored)

    # Cleanup (CSV step 5).
    reset = _assert_success(oc_client.put_templates(wf_id, []), "reset templates")
    assert reset["data"]["template_count"] == 0, reset
    _delete_workflow_and_verify(oc_client, wf_id)
    _cleanup_cards(registry_client, card_a)


@getattr(pytest.mark, "FIT-orchestration-center-sandbox-verify-008")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P2
@pytest.mark.full
def test_sandbox_verify_008_unsaved_editor_snapshot(oc_client, registry_client, cleanup):
    """FIT-orchestration-center-sandbox-verify-008: Dry-run an unsaved editor PSOP snapshot

    body.psop allows verifying a never-persisted snapshot (draft-workflow-001);
    a snapshot missing the required name field is rejected with 400.
    """
    card_a = make_card("agent-a", "skill-a")
    _register_cards(registry_client, cleanup, card_a)
    snapshot = draft_snapshot()

    verification_id = _start_run(oc_client, cleanup, snapshot["id"],
                                  scenario="success", psop=snapshot)
    report = _wait_for_report(oc_client, verification_id)

    assert report["workflow_id"] == "draft-workflow-001", report["workflow_id"]
    assert report["execution_path"] == ["step_1"], report["execution_path"]

    rejected = oc_client.run_sandbox(snapshot["id"], scenario="success",
                                     psop=snapshot_missing_name())
    body = _assert_error_envelope(rejected, 400, "malformed snapshot")
    assert body["message"].startswith("Invalid workflow snapshot"), body

    # Cleanup (CSV step 4): no workflow was persisted, only the verification.
    _delete_verification(oc_client, verification_id)
    gone = oc_client.get_workflow(snapshot["id"])
    assert gone.status == 404, f"draft workflow was persisted: HTTP {gone.status}"
    _cleanup_cards(registry_client, card_a)


@getattr(pytest.mark, "FIT-orchestration-center-sandbox-verify-009")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P1
@pytest.mark.full
def test_sandbox_verify_009_empty_registry_lists_empty_collection(registry_client, empty_registry):
    """FIT-orchestration-center-sandbox-verify-009: List AgentCards from an empty Registry Center

    An empty agent store answers every read with 200 + agentCards=[] (never
    404), including the exact-match query and the missing-card detail route.
    """
    # Step 1: plain listing.
    listing = registry_client.list_cards()
    assert listing.status == 200, f"listing: HTTP {listing.status} {listing.body[:300]}"
    assert (listing.json or {}).get("agentCards") == [], listing.body[:300]

    # Step 2: exact-match query for the reserved probe identity.
    query = registry_client.list_cards(name=EMPTY_PROBE_NAME, organization=EMPTY_PROBE_ORG)
    assert query.status == 200, f"exact-match query: HTTP {query.status} {query.body[:300]}"
    assert (query.json or {}).get("agentCards") == [], query.body[:300]

    # Step 3: detail route for a card that was never registered.
    detail = registry_client.get_card(EMPTY_PROBE_ORG, EMPTY_PROBE_NAME)
    assert detail.status == 200, f"probe detail: HTTP {detail.status} {detail.body[:300]}"
    assert (detail.json or {}).get("agentCards") == [], detail.body[:300]

    # Cleanup (CSV step 4): the case created no state.
    listing_again = registry_client.list_cards()
    assert listing_again.status == 200
    assert (listing_again.json or {}).get("agentCards") == [], listing_again.body[:300]
    probe_again = registry_client.get_card(EMPTY_PROBE_ORG, EMPTY_PROBE_NAME)
    assert probe_again.status == 200
    assert (probe_again.json or {}).get("agentCards") == [], probe_again.body[:300]


@getattr(pytest.mark, "FIT-orchestration-center-sandbox-verify-010")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P1
@pytest.mark.full
def test_sandbox_verify_010_no_registered_cards_rejects_dry_run(oc_client, registry_client, empty_registry, cleanup):
    """FIT-orchestration-center-sandbox-verify-010: Reject a dry-run deterministically when no AgentCard is registered

    With an empty agent store the dry-run start must answer the error envelope
    (404 No available agents found, data=null) and leave no report behind.
    """
    listing = registry_client.list_cards()
    assert listing.status == 200
    assert (listing.json or {}).get("agentCards") == [], listing.body[:300]

    wf_id = _create_workflow(oc_client, cleanup, linear_psop(workflow_id("010")))
    baseline = _assert_success(oc_client.list_verifications(), "baseline report list")["data"]

    rejected = oc_client.run_sandbox(wf_id, scenario="success")
    body = _assert_error_envelope(rejected, 404, "dry-run with empty registry")
    assert body["message"] == "No available agents found", body

    after = _assert_success(oc_client.list_verifications(), "report list after rejection")["data"]
    assert len(after) == len(baseline), f"report list grew: {len(baseline)} -> {len(after)}"
    assert not any(record.get("workflow_id") == wf_id for record in after), after

    # Cleanup (CSV step 4).
    _delete_workflow_and_verify(oc_client, wf_id)
    final = _assert_success(oc_client.list_verifications(), "report list final")["data"]
    assert len(final) == len(baseline)
    assert not any(record.get("workflow_id") == wf_id for record in final), final
    still_empty = registry_client.list_cards()
    assert still_empty.status == 200
    assert (still_empty.json or {}).get("agentCards") == [], still_empty.body[:300]


@getattr(pytest.mark, "FIT-orchestration-center-sandbox-verify-011")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P1
@pytest.mark.full
def test_sandbox_verify_011_isolated_step_warns_but_still_runs(oc_client, registry_client, cleanup):
    """FIT-orchestration-center-sandbox-verify-011: Warn on an isolated PSOP step and still run the stub execution

    step_2 has no edges at all: reachability flags it as a warning (advisory,
    not blocking), the stub execution still covers both steps.
    """
    card_a = make_card("agent-a", "skill-a")
    card_b = make_card("agent-b", "skill-b")
    _register_cards(registry_client, cleanup, card_a, card_b)
    wf_id = _create_workflow(oc_client, cleanup, isolated_psop(workflow_id("011")))

    verification_id = _start_run(oc_client, cleanup, wf_id, scenario="success")
    report = _wait_for_report(oc_client, verification_id)

    assert report["verdict"] == "warning", report["verdict"]
    assert report["error"] is None
    reachability = _static_check(report, "structure.reachability")
    assert reachability["status"] == "warning"
    assert reachability["affected"] == ["step_2"], reachability
    assert reachability["evidence"] == ["isolated: step_2"], reachability
    assert reachability["detail"] == "Unreachable or isolated steps detected", reachability
    for check in report["static_checks"]:
        if check["check_id"] != "structure.reachability":
            assert check["status"] == "pass", check
    assert report["risks"] == ["structure.reachability: Unreachable or isolated steps detected"]
    assert report["suggestions"] == [
        "Connect unreachable or isolated steps, or remove them if they are unused",
        SUGGESTION_SUCCESS_SCOPE,
    ], report["suggestions"]

    # The warning is advisory: the stub execution still covers both steps.
    assert set(report["execution_path"]) == {"step_1", "step_2"}, report["execution_path"]
    interactions = report["stub_interactions"]
    assert len(interactions) == 2, interactions
    assert all(entry["task_state"] == "TASK_STATE_COMPLETED" for entry in interactions)
    event_types = {event.get("type") for event in _events(oc_client, verification_id)}
    assert {"step_start", "agent_request", "agent_response", "complete"} <= event_types

    # Cleanup (CSV step 5).
    _delete_verification(oc_client, verification_id)
    _delete_workflow_and_verify(oc_client, wf_id)
    _cleanup_cards(registry_client, card_a, card_b)


@getattr(pytest.mark, "FIT-orchestration-center-sandbox-verify-012")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P2
@pytest.mark.full
def test_sandbox_verify_012_delay_scenario_interaction_fields(oc_client, registry_client, cleanup):
    """FIT-orchestration-center-sandbox-verify-012: Dry-run the delay stub scenario and verify the interaction fields

    scenario=delay must end completed with normal interaction records; the
    injected delay is never compared with a wall-clock threshold.
    """
    card_a = make_card("agent-a", "skill-a")
    card_b = make_card("agent-b", "skill-b")
    _register_cards(registry_client, cleanup, card_a, card_b)
    wf_id = _create_workflow(oc_client, cleanup, linear_psop(workflow_id("012")))

    verification_id = _start_run(oc_client, cleanup, wf_id, scenario="delay")
    report = _wait_for_report(oc_client, verification_id)

    assert report["scenario"] == "delay"
    assert report["verdict"] == "pass"
    assert report["error"] is None
    assert report["execution_path"] == ["step_1", "step_2"], report["execution_path"]
    interactions = report["stub_interactions"]
    assert len(interactions) == 2, interactions
    for interaction in interactions:
        assert interaction["scenario"] == "delay"
        assert interaction["template_id"] == "generated-card-default"
        assert interaction["task_state"] == "TASK_STATE_COMPLETED"
        assert interaction["error_code"] is None
        assert interaction["negotiation_rounds"] == 0

    types = [event.get("type") for event in _events(oc_client, verification_id)]
    assert types.count("agent_request") == 2, types
    assert types.count("agent_response") == 2, types
    assert types.count("step_start") == 2, types
    assert types.count("step_complete") == 2, types
    assert "complete" in types

    # Cleanup (CSV step 5).
    _delete_verification(oc_client, verification_id)
    _delete_workflow_and_verify(oc_client, wf_id)
    _cleanup_cards(registry_client, card_a, card_b)


@getattr(pytest.mark, "FIT-orchestration-center-sandbox-verify-013")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P2
@pytest.mark.full
def test_sandbox_verify_013_negotiation_scenario_deterministic_evidence(oc_client, registry_client, cleanup):
    """FIT-orchestration-center-sandbox-verify-013: Dry-run the negotiation stub scenario and assert the deterministic negotiation evidence

    scenario=negotiation must record one resolved round per step with a
    deterministic agent_request -> negotiation_request -> negotiation_resolved
    -> agent_response event sequence.
    """
    card_a = make_card("agent-a", "skill-a")
    card_b = make_card("agent-b", "skill-b")
    _register_cards(registry_client, cleanup, card_a, card_b)
    wf_id = _create_workflow(oc_client, cleanup, linear_psop(workflow_id("013")))

    verification_id = _start_run(oc_client, cleanup, wf_id, scenario="negotiation")
    report = _wait_for_report(oc_client, verification_id)

    assert report["scenario"] == "negotiation"
    assert report["verdict"] == "pass"
    assert report["error"] is None
    interactions = report["stub_interactions"]
    assert len(interactions) == 2, interactions
    for interaction in interactions:
        assert interaction["scenario"] == "negotiation"
        assert interaction["task_state"] == "TASK_STATE_COMPLETED"
        assert interaction["negotiation_rounds"] == 1, interaction
        assert interaction["error_code"] is None
        text = interaction["response_text"]
        assert text.startswith("[Stub Response]"), text
        assert "scenario: negotiation" in text, text
        assert f"agent: {interaction['agent']}" in text, text
        assert f"skill: {interaction['skill']}" in text, text

    events = _events(oc_client, verification_id)
    filtered = [event for event in events if event.get("type") in NEGOTIATION_EVENT_TYPES]
    expected = ["agent_request", "negotiation_request", "negotiation_resolved", "agent_response"] * 2
    assert [event["type"] for event in filtered] == expected, [event["type"] for event in filtered]
    requests = [event for event in filtered if event["type"] == "negotiation_request"]
    resolved = [event for event in filtered if event["type"] == "negotiation_resolved"]
    assert [event["data"].get("agent") for event in requests] == ["agent-a", "agent-b"], requests
    assert all(event["data"].get("exchange") == 1 for event in requests), requests
    assert [event["data"].get("agent") for event in resolved] == ["agent-a", "agent-b"], resolved

    # Cleanup (CSV step 5).
    _delete_verification(oc_client, verification_id)
    _delete_workflow_and_verify(oc_client, wf_id)
    _cleanup_cards(registry_client, card_a, card_b)


@getattr(pytest.mark, "FIT-orchestration-center-sandbox-verify-014")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P2
@pytest.mark.full
def test_sandbox_verify_014_most_specific_template_wins(oc_client, registry_client, cleanup):
    """FIT-orchestration-center-sandbox-verify-014: Select the most specific stub template when several templates match the same subtask

    Five templates match subtask 0: step+subtask_index (specificity 7) must
    win it; subtask 1 must fall to agent+skill (6) because the step-scoped
    template does not match it.
    """
    card_a = make_card("agent-a", "skill-a")
    _register_cards(registry_client, cleanup, card_a)
    wf_id = _create_workflow(oc_client, cleanup, two_subtask_psop(workflow_id("014")))
    templates = specificity_ladder_templates()

    verification_id = _start_run(oc_client, cleanup, wf_id,
                                  scenario="success", templates=templates)
    report = _wait_for_report(oc_client, verification_id)

    assert report["verdict"] == "pass"
    interactions = report["stub_interactions"]
    assert len(interactions) == 2, interactions
    by_index = {interaction["subtask_index"]: interaction for interaction in interactions}
    assert set(by_index) == {0, 1}, interactions
    assert by_index[0]["template_id"] == "tpl-step", by_index[0]
    assert by_index[0]["response_text"] == "step response", by_index[0]
    assert by_index[1]["template_id"] == "tpl-agent-skill", by_index[1]
    assert by_index[1]["response_text"] == "agent+skill response", by_index[1]

    # Cleanup (CSV step 4).
    _delete_verification(oc_client, verification_id)
    _delete_workflow_and_verify(oc_client, wf_id)
    _cleanup_cards(registry_client, card_a)


@getattr(pytest.mark, "FIT-orchestration-center-sandbox-verify-015")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P1
@pytest.mark.full
def test_sandbox_verify_015_role_bound_psop_rejected(oc_client, registry_client, cleanup):
    """FIT-orchestration-center-sandbox-verify-015: Reject a role-bound PSOP in sandbox with 422

    step_1 binds its subtask to a catalog role (binding=role) instead of an
    agent instance: the dry run must be refused with 422
    ROLE_SANDBOX_NOT_SUPPORTED before a session is queued, before any stub is
    generated and before the registry is consulted.
    """
    from utils.psops import role_bound_psop

    role_id, role_skill, role_version = _catalog_role_fixture(oc_client)
    card_a = make_card("agent-a", "skill-a")
    _register_cards(registry_client, cleanup, card_a)
    baseline = _verification_baseline(oc_client)

    psop = role_bound_psop(workflow_id("015"), role=role_id, role_skill=role_skill,
                           role_version=role_version)
    wf_id = _create_workflow(oc_client, cleanup, psop)

    # Step 1: the run is refused deterministically before queueing.
    res = oc_client.run_sandbox(wf_id, scenario="success", lang="en")
    assert res.status == 422, f"role-bound dry-run: HTTP {res.status}: {res.body[:300]}"
    body = _payload(res, "role-bound dry-run")
    assert body.get("code") == 422 and body.get("status") == "error", \
        f"not the error envelope: {res.body[:300]}"
    assert body.get("data") is None, f"error envelope must carry data=null: {res.body[:300]}"
    message = body.get("message")
    assert isinstance(message, dict) and message.get("code") == "ROLE_SANDBOX_NOT_SUPPORTED", \
        f"message.code is not ROLE_SANDBOX_NOT_SUPPORTED: {res.body[:300]}"
    data = body.get("data")
    assert data is None and "verification_id" not in json.dumps(body), \
        f"the rejection must not carry a verification_id: {res.body[:300]}"

    # Step 2: no verification or report was persisted for the rejected run.
    after = _verification_baseline(oc_client)
    assert after == baseline, \
        "the verification list changed: the rejected attempt persisted a verification"
    assert not [entry for entry in after if entry.get("workflow_id") == wf_id], \
        "a report for the role-bound workflow was persisted"

    # Step 3: cleanup — the workflow DELETE succeeds, nothing else was left.
    _delete_workflow_and_verify(oc_client, wf_id)
    _cleanup_cards(registry_client, card_a)
    final = _verification_baseline(oc_client)
    assert final == baseline, "the verification list changed during the case"


def _catalog_role_fixture(oc_client):
    """A real (role_id, skill_id, role_version) triple from the loaded catalog."""
    res = oc_client.get_role_catalog()
    if res.status == 200:
        roles = ((res.json or {}).get("data") or {}).get("roles") or []
        if roles:
            role = roles[0]
            skills = role.get("skills") or [{}]
            return role.get("role_id", "ig1501-cross-domain-fault-management"), \
                skills[0].get("skill_id", "e2e-fallback-skill"), \
                role.get("role_version", "1.0.0")
    return "ig1501-cross-domain-fault-management", "e2e-fallback-skill", "1.0.0"


def _verification_baseline(oc_client):
    body = _assert_success(oc_client.list_verifications(), "list verifications")
    data = body["data"]
    assert isinstance(data, list), f"verifications data is not a list: {data!r:.200}"
    return data
