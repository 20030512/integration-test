"""The 26-winter execution-observation FIT cases for orchestration-center.

Every function maps to one reviewed case in
docs/plans/26-winter/testcases-orchestration-center.csv. The chain under test
is the host-reported execution observation: the ingest route
``POST /api/v1/execution-events`` (CloudEvents batches, problem+json
rejections), the raw/timeline read APIs, cursor paging and SSE replay, and —
for the P0 smoke case — a real host-side SDK driver subprocess that loads the
published PSOP and runs it once with a deterministic recording stub agent.
Deterministic assertions only; the final step of every case is cleanup.
"""

import json
from pathlib import Path
from uuid import uuid4

import pytest

from utils.drivers import driver_env, run_sdk_driver
from utils.observation import (
    complete_run_batch,
    post_batch,
    resolve_ingest_credential,
)
from utils.psops import linear_psop, make_card, remote_selfloop_psop, unique_workflow_id

pytestmark = [
    getattr(pytest.mark, "orchestration-center"),
    getattr(pytest.mark, "with-workload-cluster"),
    getattr(pytest.mark, "registry-center"),
    getattr(pytest.mark, "host-agent"),
]

FIXED_REPLY_PREFIX = "e2e fixed reply from"
DRIVER_EVIDENCE_DIR = Path(__file__).resolve().parent.parent / "evidence" / "orchestration-center" / "driver-runs"


def _delete_workflow_best_effort(oc, workflow_id):
    res = oc.delete_workflow(workflow_id)
    if res.status not in (200, 404):
        raise RuntimeError(f"DELETE workflow {workflow_id} -> HTTP {res.status}")


def _delete_record_best_effort(oc, execution_id):
    res = oc.delete_execution_record(execution_id)
    if res.status not in (200, 404):
        raise RuntimeError(f"DELETE record {execution_id} -> HTTP {res.status}")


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


def _published_revision(oc, token, psop_id):
    res = oc.external_get_psop(psop_id, token=token)
    assert res.status == 200, f"external PSOP read: HTTP {res.status}: {res.body[:300]}"
    data = (res.json or {}).get("data") or {}
    return data.get("revision"), data.get("execution_reporting_source")


def _read_all_events(oc, execution_id, *, limit=100, view="raw"):
    """Follow next_cursor until the empty page; return (ordered rows, next_cursors)."""
    rows, next_cursors, after = [], [], 0
    while True:
        res = oc.get_execution_events(execution_id, after_cursor=after, limit=limit, view=view)
        assert res.status == 200, f"events {view}: HTTP {res.status}: {res.body[:300]}"
        body = res.json or {}
        page = body.get("events") or []
        for row in page:
            # cursors are JSON numbers; coerce defensively so paging and SSE
            # comparisons stay numeric
            if isinstance(row.get("cursor"), str):
                row["cursor"] = int(row["cursor"])
        rows.extend(page)
        next_cursor = int(body.get("next_cursor", after))
        next_cursors.append(next_cursor)
        if not page:
            assert next_cursor == after, \
                f"the empty page must preserve the last next_cursor: {next_cursor} != {after}"
            return rows, next_cursors
        after = next_cursor


def _assert_problem(res, expected_status, expected_code, label):
    assert res.status == expected_status, f"{label}: HTTP {res.status}: {res.body[:300]}"
    body = res.json or {}
    assert body.get("status") == expected_status, f"{label}: problem status: {res.body[:300]}"
    assert body.get("code") == expected_code, f"{label}: problem code: {res.body[:300]}"
    assert body.get("event_index") == 0, f"{label}: event_index: {res.body[:300]}"
    content_type = res.header("content-type") or ""
    assert "application/problem+json" in content_type, \
        f"{label}: content-type is {content_type!r}"


def _start(execution_id, psop_id, revision, source):
    """One execution.started CloudEvent fixture for the ingest negatives."""
    return {
        "specversion": "1.0",
        "id": str(uuid4()),
        "source": source,
        "type": "dev.openan.workflow.execution.started.v1",
        "subject": execution_id,
        "time": _now_iso(),
        "datacontenttype": "application/json",
        "seq": "1",
        "data": {"psop_id": psop_id, "psop_revision": revision},
    }


def _now_iso():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc).isoformat()


# ---- case 001 (P0 smoke) -------------------------------------------------------


@getattr(pytest.mark, "FIT-orchestration-center-execution-observation-001")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P0
@pytest.mark.smoke
def test_execution_observation_001_host_reported_run(
        oc_client, oc_env, external_token, registry_client, driver_runtime, cleanup):
    """FIT-orchestration-center-execution-observation-001: Host-reported run appears in records and timeline."""
    card_a = make_card("agent-a", "skill-a")
    _register_cards(registry_client, cleanup, card_a)

    psop_id = unique_workflow_id("e2e-obs")
    workflow_id = _create_workflow(oc_client, cleanup, remote_selfloop_psop(psop_id))

    revision, _ = _published_revision(oc_client, external_token, psop_id)
    if not revision:
        pytest.skip(
            "the center publishes no PSOP revision (execution observation is "
            "disabled); the host-reported chain needs external auth user/custom "
            "mode or OPENAN_EXECUTION_HOSTS")

    # Step 1 + 2: one host-side SDK driver run (load -> bind reporter -> run once).
    run_dir = DRIVER_EVIDENCE_DIR / f"obs-001-{unique_workflow_id('run')}"
    outcome = run_sdk_driver(
        oc_env.driver_python,
        args=["--center-url", oc_env.base_url,
              "--psop-id", psop_id,
              "--access-token", external_token,
              "--spool", str(run_dir / "spool"),
              "--output", str(run_dir / "outcome.json")],
        log_path=run_dir / "driver.log",
        output_path=run_dir / "outcome.json",
        env=driver_env(oc_env),
    )
    assert outcome.get("ok") is True, f"driver failed: {outcome}"
    assert outcome["revision"] == revision, \
        f"the loaded revision {outcome['revision']!r} != published {revision!r}"
    assert outcome["reporting_source"], "the driver bound no reporting source"
    assert outcome["delivered"] is True, "report delivery did not complete within the deadline"
    assert outcome["complete"] is True and outcome["error"] is None, \
        f"the host run did not succeed: {outcome['error']}"
    invocations = outcome["stub_invocations"]
    assert len(invocations) == 1, \
        f"the stub must record exactly one logical remote task, got {invocations}"
    assert invocations[0]["agent"] == "agent-a", f"unexpected stub agent: {invocations}"
    execution_id = outcome["execution_id"]
    cleanup.add("delete execution record", _delete_record_best_effort, oc_client, execution_id)

    # Step 3: the raw stream belongs to this run; the lifecycle events are exact.
    rows, _ = _read_all_events(oc_client, execution_id)
    events = [row["event"] for row in rows]
    cursors = [row["cursor"] for row in rows]
    assert len(cursors) == len(set(cursors)), "a raw cursor appears twice"
    assert all(event.get("subject") == execution_id for event in events), \
        "the raw stream mixes another execution"
    assert all(event.get("source") == outcome["reporting_source"] for event in events), \
        "the raw stream carries a different reporting source"
    starts = [event for event in events if event["type"].endswith("execution.started.v1")]
    assert len(starts) == 1, f"expected one execution.started, got {len(starts)}"
    assert starts[0]["data"]["psop_id"] == psop_id, starts[0]["data"]
    assert starts[0]["data"]["psop_revision"] == revision, starts[0]["data"]
    finishes = [event for event in events if event["type"].endswith("execution.finished.v1")]
    assert len(finishes) == 1 and finishes[0]["data"]["outcome"] == "succeeded", \
        f"expected one successful execution.finished: {finishes}"
    task_finishes = [event for event in events if event["type"].endswith("task.finished.v1")]
    assert len(task_finishes) == 2, \
        f"each executed task needs one task.finished, got {len(task_finishes)}"
    remote_finish = next(
        event for event in task_finishes if event["data"]["task_ref"] == "s0/t0")
    assert FIXED_REPLY_PREFIX in remote_finish["data"]["result"]["summary"], \
        f"the fixed reply did not reach the remote task's result.summary: {remote_finish['data']}"

    # Step 4: the timeline projection, the detail and the merged record list.
    timeline_rows, _ = _read_all_events(oc_client, execution_id, view="timeline")
    timeline = [row["event"] for row in timeline_rows if row.get("event")]
    types = [entry["type"] for entry in timeline]
    for step_name in ("remote_step", "merge"):
        assert any(entry["type"] == "step_start" and entry["data"].get("step") == step_name
                   for entry in timeline), f"no step_start for {step_name}"
        assert any(entry["type"] == "step_complete" and entry["data"].get("step") == step_name
                   for entry in timeline), f"no step_complete for {step_name}"
    assert "agent_request" in types and "agent_response" in types, \
        f"the remote task's interaction pair is missing: {types}"
    agent_pair = [entry for entry in timeline if entry["type"] in ("agent_request", "agent_response")]
    assert len(agent_pair) == 2, f"expected one agent_request/agent_response pair: {agent_pair}"
    assert types.count("complete") == 1, f"exactly one complete event, got {types.count('complete')}"
    remote_response = next(
        entry for entry in timeline
        if entry["type"] == "task_response" and entry["data"].get("task_ref") == "s0/t0")
    assert FIXED_REPLY_PREFIX in (remote_response["data"].get("result") or {}).get("summary", ""), \
        f"the timeline task_response lost the fixed reply: {remote_response['data']}"

    res = oc_client.get_execution_record(execution_id)
    assert res.status == 200, f"record detail: HTTP {res.status}: {res.body[:300]}"
    detail = (res.json or {}).get("data") or {}
    assert detail.get("execution_id") == execution_id, detail
    assert detail.get("psop_revision") == revision, detail

    res = oc_client.list_execution_records()
    assert res.status == 200, f"record list: HTTP {res.status}: {res.body[:300]}"
    listed = (res.json or {}).get("data") or []
    mine = [record for record in listed if record.get("execution_id") == execution_id]
    assert len(mine) == 1, f"expected exactly one merged record for the run, got {len(mine)}"
    assert mine[0].get("status") == "success", mine[0]

    # Step 5: delete the record and the workflow; both re-queries return 404.
    res = oc_client.delete_execution_record(execution_id)
    assert res.status == 200, f"delete record: HTTP {res.status}: {res.body[:300]}"
    gone = oc_client.get_execution_record(execution_id)
    assert gone.status == 404, f"record still queryable: HTTP {gone.status}"
    res = oc_client.delete_workflow(workflow_id)
    assert res.status == 200, f"delete workflow: HTTP {res.status}: {res.body[:300]}"
    gone = oc_client.get_workflow(workflow_id)
    assert gone.status == 404, f"workflow still queryable: HTTP {gone.status}"
    _deregister_card_best_effort(registry_client, card_a)


# ---- case 002 -----------------------------------------------------------------


@getattr(pytest.mark, "FIT-orchestration-center-execution-observation-002")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P1
@pytest.mark.full
def test_execution_observation_002_reject_unpublished_revision(oc_client, oc_env, external_token, cleanup):
    """FIT-orchestration-center-execution-observation-002: Reject a start with an unpublished PSOP revision."""
    psop_id = unique_workflow_id("e2e-obs-neg")
    _create_workflow(oc_client, cleanup,
                     remote_selfloop_psop(psop_id))
    revision, _ = _published_revision(oc_client, external_token, psop_id)
    if not revision:
        pytest.skip(
            "the center publishes no PSOP revision (execution observation is "
            "disabled); the ingest contract needs external auth user/custom mode "
            "or OPENAN_EXECUTION_HOSTS")
    try:
        credential = resolve_ingest_credential(oc_client, oc_env, psop_id,
                                               token=external_token)
    except RuntimeError as exc:
        pytest.skip(str(exc))

    # Step 1: a valid but unpublished 64-hex revision -> REVISION_NOT_FOUND.
    execution_one = str(uuid4())
    batch_one = [_start(execution_one, psop_id, "e" * 64, credential.source)]
    res = post_batch(oc_env.base_url, credential.token, batch_one)
    _assert_problem(res, 422, "REVISION_NOT_FOUND", "unpublished revision")

    # Step 2: a malformed (UUID) revision -> INVALID_EXECUTION_START.
    execution_two = str(uuid4())
    batch_two = [_start(execution_two, psop_id, str(uuid4()), credential.source)]
    res = post_batch(oc_env.base_url, credential.token, batch_two)
    _assert_problem(res, 422, "INVALID_EXECUTION_START", "malformed revision")

    # Step 3: neither rejected execution becomes queryable.
    for execution_id in (execution_one, execution_two):
        detail = oc_client.get_execution_record(execution_id)
        assert detail.status == 404, \
            f"detail for {execution_id}: HTTP {detail.status}: {detail.body[:200]}"
        events = oc_client.get_execution_events(execution_id)
        assert events.status == 404, \
            f"events for {execution_id}: HTTP {events.status}: {events.body[:200]}"

    # Step 4: the workflow DELETE succeeds and the re-query returns 404.
    res = oc_client.delete_workflow(psop_id)
    assert res.status == 200, f"delete workflow: HTTP {res.status}: {res.body[:300]}"
    gone = oc_client.get_workflow(psop_id)
    assert gone.status == 404, f"workflow still queryable: HTTP {gone.status}"


# ---- case 003 -----------------------------------------------------------------


@getattr(pytest.mark, "FIT-orchestration-center-execution-observation-003")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P2
@pytest.mark.full
def test_execution_observation_003_cursor_replay_and_completion(oc_client, oc_env, external_token, cleanup):
    """FIT-orchestration-center-execution-observation-003: Resume replay from a cursor and detect completion."""
    psop_id = unique_workflow_id("e2e-obs-sse")
    _create_workflow(oc_client, cleanup, remote_selfloop_psop(psop_id))
    revision, _ = _published_revision(oc_client, external_token, psop_id)
    if not revision:
        pytest.skip(
            "the center publishes no PSOP revision (execution observation is "
            "disabled); the replay contract needs external auth user/custom mode "
            "or OPENAN_EXECUTION_HOSTS")
    try:
        credential = resolve_ingest_credential(oc_client, oc_env, psop_id,
                                               token=external_token)
    except RuntimeError as exc:
        pytest.skip(str(exc))

    execution_id = str(uuid4())
    batch = complete_run_batch(execution_id, psop_id, revision,
                               source=credential.source, reply_text="e2e replay reply")
    assert len(batch) > 2, "the fixture needs more than two raw events"
    res = post_batch(oc_env.base_url, credential.token, batch)
    assert res.status == 200, f"ingest: HTTP {res.status}: {res.body[:300]}"
    accepted = res.json or {}
    assert accepted.get("execution_id") == execution_id, accepted
    assert accepted.get("accepted") == len(batch), accepted
    assert accepted.get("duplicates") == 0 and accepted.get("missing_ranges") in ([], None), accepted
    cleanup.add("delete execution record", _delete_record_best_effort, oc_client, execution_id)

    # Step 1: page raw events with limit=2 until the empty page.
    rows, next_cursors = _read_all_events(oc_client, execution_id, limit=2)
    assert len(rows) == len(batch), \
        f"the paged traversal lost events: {len(rows)} rows for {len(batch)} fixtures"
    keys = [(event["type"], event["seq"], event["id"]) for row in rows for event in [row["event"]]]
    fixture_keys = [(event["type"], event["seq"], event["id"]) for event in batch]
    assert keys == fixture_keys, "the ordered raw stream does not match the fixture"
    assert len({key for key in keys}) == len(keys), "a raw event appears twice"
    first_page_next = next_cursors[0]

    # Step 2: resume the SSE stream from the first page's next_cursor.
    res = oc_client.get_execution_stream(execution_id, last_event_id=str(first_page_next))
    assert res.status == 200, f"SSE resume: HTTP {res.status}: {res.body[:300]}"
    assert (res.header("content-type") or "").startswith("text/event-stream"), \
        f"SSE content-type: {res.header('content-type')!r}"
    sse_ids, sse_events = _parse_sse(res.body)
    remaining_rows = [row for row in rows if row["cursor"] > first_page_next]
    remaining = [(row["event"]["type"], row["event"]["seq"], row["event"]["id"])
                 for row in remaining_rows]
    assert sse_ids == [row["cursor"] for row in remaining_rows], \
        "SSE ids do not match the remaining REST entries in cursor order"
    sse_keys = [(event["type"], event["seq"], event["id"]) for event in sse_events]
    assert sse_keys == remaining, "the SSE data does not match the remaining REST entries"

    # Step 3: re-open with the final raw cursor -> 204 + complete + cursor.
    final_cursor = rows[-1]["cursor"] if rows else 0
    res = oc_client.get_execution_stream(execution_id, last_event_id=str(final_cursor))
    assert res.status == 204, f"terminal re-open: HTTP {res.status}: {res.body[:300]}"
    assert res.body.strip() == "", f"the terminal re-open must have an empty body: {res.body[:200]}"
    assert res.header("x-execution-stream-state") == "complete", \
        f"X-Execution-Stream-State: {res.header('x-execution-stream-state')!r}"
    assert res.header("x-execution-cursor") == str(final_cursor), \
        f"X-Execution-Cursor: {res.header('x-execution-cursor')!r} != {final_cursor}"

    # Step 4: delete the execution and the workflow; re-queries return 404.
    res = oc_client.delete_execution_record(execution_id)
    assert res.status == 200, f"delete record: HTTP {res.status}: {res.body[:300]}"
    assert oc_client.get_execution_record(execution_id).status == 404, "record still queryable"
    res = oc_client.delete_workflow(psop_id)
    assert res.status == 200, f"delete workflow: HTTP {res.status}: {res.body[:300]}"
    assert oc_client.get_workflow(psop_id).status == 404, "workflow still queryable"


# ---- case 004 (dual-source scoping) ---------------------------------------------

# The fixed PSOP ids the center's OPENAN_EXECUTION_HOSTS pins for the two
# sources (see e2e/.env.template): the test publishes exactly these ids so
# the pinned authorization and the fixtures always agree.
OBS004_PSOP_A = "e2e-obs004-a"
OBS004_PSOP_B = "e2e-obs004-b"
OBS004_REPLY_A = "e2e obs 004 source A result"
OBS004_REPLY_B = "e2e obs 004 source B result"


def _record_snapshot(oc_client, execution_id):
    res = oc_client.get_execution_record(execution_id)
    assert res.status == 200, f"record detail {execution_id}: HTTP {res.status}: {res.body[:300]}"
    return res.json


@getattr(pytest.mark, "FIT-orchestration-center-execution-observation-004")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P1
@pytest.mark.full
def test_execution_observation_004_dual_source_scoping(
        oc_client, oc_env, external_token, observation_dual_sources, cleanup):
    """FIT-orchestration-center-execution-observation-004: one source one PSOP, cross-source refusal, idempotent replay."""
    credential_a, credential_b = observation_dual_sources

    # Precondition: publish the two fixed-id PSOPs (delete-then-create keeps
    # re-runs of a crashed session safe) and pin their revisions.
    for psop_id in (OBS004_PSOP_A, OBS004_PSOP_B):
        gone = oc_client.delete_workflow(psop_id)
        assert gone.status in (200, 404), \
            f"stale workflow {psop_id}: HTTP {gone.status}: {gone.body[:200]}"
    _create_workflow(oc_client, cleanup, linear_psop(OBS004_PSOP_A))
    _create_workflow(oc_client, cleanup, linear_psop(OBS004_PSOP_B))
    revision_a, _ = _published_revision(oc_client, external_token, OBS004_PSOP_A)
    revision_b, _ = _published_revision(oc_client, external_token, OBS004_PSOP_B)
    if not revision_a or not revision_b:
        pytest.skip(
            "the center publishes no PSOP revision (execution observation is "
            "disabled); the dual-source contract needs the observation store")

    # Step 1: each source posts its own batch and both runs become queryable
    # with their own execution id and revision.
    execution_a, execution_b = str(uuid4()), str(uuid4())
    batch_a = complete_run_batch(execution_a, OBS004_PSOP_A, revision_a,
                                 source=credential_a.source, reply_text=OBS004_REPLY_A)
    batch_b = complete_run_batch(execution_b, OBS004_PSOP_B, revision_b,
                                 source=credential_b.source, reply_text=OBS004_REPLY_B)
    for label, token, batch in (("source A", credential_a.token, batch_a),
                                ("source B", credential_b.token, batch_b)):
        res = post_batch(oc_env.base_url, token, batch)
        assert res.status == 200, f"ingest ({label}): HTTP {res.status}: {res.body[:300]}"
        body = res.json or {}
        assert body.get("accepted") == len(batch) and body.get("duplicates") == 0, \
            f"the {label} batch was not fully accepted: {body}"
    for execution_id in (execution_a, execution_b):
        cleanup.add("delete execution record", _delete_record_best_effort, oc_client, execution_id)

    detail_a = _record_snapshot(oc_client, execution_a)
    detail_b = _record_snapshot(oc_client, execution_b)
    assert (detail_a or {}).get("data", {}).get("psop_revision") == revision_a, detail_a
    assert (detail_b or {}).get("data", {}).get("psop_revision") == revision_b, detail_b
    timeline_a = _run_result_texts(oc_client, execution_a)
    timeline_b = _run_result_texts(oc_client, execution_b)
    assert OBS004_REPLY_A in timeline_a and OBS004_REPLY_B not in timeline_a, \
        f"record A does not show only its fixture result: {timeline_a}"
    assert OBS004_REPLY_B in timeline_b and OBS004_REPLY_A not in timeline_b, \
        f"record B does not show only its fixture result: {timeline_b}"

    # Step 2: source B's well-formed start for PSOP A under a fresh id is
    # refused with 403 PSOP_FORBIDDEN and books nothing.
    execution_c = str(uuid4())
    cross_batch = [_start(execution_c, OBS004_PSOP_A, revision_a, credential_b.source)]
    res = post_batch(oc_env.base_url, credential_b.token, cross_batch)
    _assert_problem(res, 403, "PSOP_FORBIDDEN", "cross-source start")
    assert oc_client.get_execution_record(execution_c).status == 404, \
        f"the refused fresh execution must have no record: HTTP {oc_client.get_execution_record(execution_c).status}"
    assert oc_client.get_execution_events(execution_c).status == 404, \
        "the refused fresh execution must have no events"

    # Step 3: replaying each owner's original batch reports only duplicates
    # and leaves both records identical to their pre-replay values.
    for label, token, batch in (("source A", credential_a.token, batch_a),
                                ("source B", credential_b.token, batch_b)):
        res = post_batch(oc_env.base_url, token, batch)
        assert res.status == 200, f"replay ({label}): HTTP {res.status}: {res.body[:300]}"
        body = res.json or {}
        assert body.get("accepted") == 0 and body.get("duplicates") == len(batch), \
            f"the {label} replay did not report only duplicates: {body}"
    assert _record_snapshot(oc_client, execution_a) == detail_a, \
        "the replay changed record A"
    assert _record_snapshot(oc_client, execution_b) == detail_b, \
        "the replay changed record B"

    # Step 4: both records and both workflows are removed with the admin session.
    for execution_id in (execution_a, execution_b):
        res = oc_client.delete_execution_record(execution_id)
        assert res.status == 200, \
            f"delete record {execution_id}: HTTP {res.status}: {res.body[:300]}"
        assert oc_client.get_execution_record(execution_id).status == 404, \
            f"record {execution_id} still queryable"
    for psop_id in (OBS004_PSOP_A, OBS004_PSOP_B):
        res = oc_client.delete_workflow(psop_id)
        assert res.status == 200, \
            f"delete workflow {psop_id}: HTTP {res.status}: {res.body[:300]}"
        assert oc_client.get_workflow(psop_id).status == 404, \
            f"workflow {psop_id} still queryable"


def _run_result_texts(oc_client, execution_id):
    """Every result summary the run's timeline exposes."""
    rows, _ = _read_all_events(oc_client, execution_id, view="timeline")
    texts = []
    for row in rows:
        event = row.get("event") or {}
        data = event.get("data") or {}
        if isinstance(data.get("result"), dict):
            texts.append(str(data["result"].get("summary") or ""))
        elif isinstance(data.get("result"), str):
            texts.append(data["result"])
    return "\n".join(texts)


def _parse_sse(body: str):
    """Parse ``id:``/``data:`` pairs from an SSE stream body."""
    ids, events = [], []
    current_id, data_lines = None, []
    for line in body.splitlines():
        if line.startswith("id:"):
            current_id = int(line[3:].strip())
        elif line.startswith("data:"):
            data_lines.append(line[5:].strip())
        elif not line.strip() and current_id is not None:
            ids.append(current_id)
            events.append(json.loads("\n".join(data_lines)))
            current_id, data_lines = None, []
    if current_id is not None and data_lines:
        ids.append(current_id)
        events.append(json.loads("\n".join(data_lines)))
    return ids, events
