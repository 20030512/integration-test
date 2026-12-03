"""The 26-winter psop-revision FIT case for orchestration-center.

Every function maps to one reviewed case in
docs/plans/26-winter/testcases-orchestration-center.csv. The chain under test
is the frozen-revision archive behind the external PSOP API: every save of a
stored PSOP publishes an immutable revision (while execution observation is
enabled), and ``GET /api/v1/orchestrate/psop/{id}?revision=`` reads a frozen
definition. Deterministic assertions only; the final step of the case is
cleanup.
"""

import re

import pytest

from oc_support.psops import unique_workflow_id

pytestmark = [
    getattr(pytest.mark, "orchestration-center"),
    getattr(pytest.mark, "with-workload-cluster"),
    getattr(pytest.mark, "registry-center"),
]

REVISION_HEX = re.compile(r"^[0-9a-f]{64}$")


def _psop_v1(psop_id: str) -> dict:
    """R1: step_1 -> step_2 -> endNode."""
    return {
        "id": psop_id,
        "name": "e2e psop revision fixture",
        "description": "e2e psop revision fixture",
        "steps": [
            {"name": "step_1",
             "subtasks": [{"description": "first step", "agent": "agent-a", "skill": "skill-a"}],
             "next": [{"step": "step_2", "condition": ""}]},
            {"name": "step_2",
             "subtasks": [{"description": "second step", "agent": "agent-b", "skill": "skill-b"}],
             "next": [{"step": "endNode", "condition": ""}]},
        ],
    }


def _psop_v2(psop_id: str) -> dict:
    """R2: step_1 renamed to step_first and retargeted through a middle step."""
    return {
        "id": psop_id,
        "name": "e2e psop revision fixture",
        "description": "e2e psop revision fixture",
        "steps": [
            {"name": "step_first",
             "subtasks": [{"description": "renamed first step", "agent": "agent-a", "skill": "skill-a"}],
             "next": [{"step": "middle_step", "condition": ""}]},
            {"name": "middle_step",
             "subtasks": [{"description": "inserted middle step", "agent": "agent-b", "skill": "skill-b"}],
             "next": [{"step": "step_2", "condition": ""}]},
            {"name": "step_2",
             "subtasks": [{"description": "second step", "agent": "agent-b", "skill": "skill-b"}],
             "next": [{"step": "endNode", "condition": ""}]},
        ],
    }


def _envelope_ok(res, label):
    assert res.status == 200, f"{label}: HTTP {res.status}: {res.body[:300]}"
    body = res.json or {}
    assert body.get("status") == "success", f"{label}: unexpected envelope: {res.body[:300]}"
    data = body.get("data")
    assert isinstance(data, dict), f"{label}: data is not an object: {res.body[:300]}"
    return data


def _read_revision(oc_client, token, psop_id) -> str | None:
    return _envelope_ok(
        oc_client.external_get_psop(psop_id, token=token), "read current revision").get("revision")


def _absent_revision(published: list[str]) -> str:
    """A well-formed 64-hex value that this PSOP's archive never published."""
    candidate = "e" * 64
    while candidate in published:
        candidate = "f" + candidate[1:-1] + "e"
    return candidate


def _delete_workflow_best_effort(oc, workflow_id):
    res = oc.delete_workflow(workflow_id)
    if res.status not in (200, 404):
        raise RuntimeError(f"DELETE workflow {workflow_id} -> HTTP {res.status}")


@getattr(pytest.mark, "FIT-orchestration-center-psop-revision-001")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P1
@pytest.mark.full
def test_psop_revision_001_frozen_and_current_revisions(oc_client, external_token, cleanup):
    """FIT-orchestration-center-psop-revision-001: Frozen and current PSOP revisions after resave."""
    psop_id = unique_workflow_id("e2e-rev")

    # Precondition: publish R1, record it through the external route.
    res = oc_client.create_workflow(_psop_v1(psop_id))
    assert res.status == 201, f"create workflow: HTTP {res.status}: {res.body[:300]}"
    cleanup.add("delete workflow", _delete_workflow_best_effort, oc_client, psop_id)
    r1 = _read_revision(oc_client, external_token, psop_id)
    if not r1:
        pytest.skip(
            "the center publishes no PSOP revision (execution observation is "
            "disabled); the archive contract needs external auth user/custom "
            "mode or OPENAN_EXECUTION_HOSTS")
    assert REVISION_HEX.fullmatch(r1), f"R1 is not a 64-hex digest: {r1!r}"

    # Precondition: edit (rename + retarget) and resave under the same id -> R2.
    res = oc_client.create_workflow(_psop_v2(psop_id))
    assert res.status == 201, f"resave workflow: HTTP {res.status}: {res.body[:300]}"
    r2 = _read_revision(oc_client, external_token, psop_id)
    assert r2 and REVISION_HEX.fullmatch(r2), f"R2 is not a 64-hex digest: {r2!r}"
    assert r2 != r1, f"resave did not publish a new revision: {r2!r}"
    r3 = _absent_revision([r1, r2])

    # Step 1: the frozen R1 definition (original step name and next target).
    data = _envelope_ok(
        oc_client.external_get_psop(psop_id, revision=r1, token=external_token),
        "read R1")
    assert data.get("revision") == r1, f"R1 read reports {data.get('revision')!r}"
    steps = data.get("steps") or []
    assert [step.get("name") for step in steps] == ["step_1", "step_2"], \
        f"R1 steps changed: {[step.get('name') for step in steps]}"
    assert steps[0]["next"][0]["step"] == "step_2", f"R1 next target changed: {steps[0]['next']}"

    # Step 2: the frozen R2 definition (renamed step and new target).
    data = _envelope_ok(
        oc_client.external_get_psop(psop_id, revision=r2, token=external_token),
        "read R2")
    assert data.get("revision") == r2, f"R2 read reports {data.get('revision')!r}"
    steps = data.get("steps") or []
    assert [step.get("name") for step in steps] == ["step_first", "middle_step", "step_2"], \
        f"R2 steps are not the edited definition: {[step.get('name') for step in steps]}"
    assert steps[0]["next"][0]["step"] == "middle_step", f"R2 next target wrong: {steps[0]['next']}"

    # Step 3: the unqualified read returns the current revision R2.
    data = _envelope_ok(
        oc_client.external_get_psop(psop_id, token=external_token),
        "read current")
    assert data.get("revision") == r2, f"current read reports {data.get('revision')!r}"
    assert [step.get("name") for step in (data.get("steps") or [])][0] == "step_first", \
        "current read is not the edited definition"

    # Step 4: a valid but absent revision answers 404; a malformed one 422.
    res = oc_client.external_get_psop(psop_id, revision=r3, token=external_token)
    assert res.status == 404, f"absent revision: HTTP {res.status}: {res.body[:300]}"
    body = res.json or {}
    assert body.get("status") == "error" and body.get("data") is None, \
        f"absent revision is not an error envelope: {res.body[:300]}"
    res = oc_client.external_get_psop(psop_id, revision="not-a-revision", token=external_token)
    assert res.status == 422, f"malformed revision: HTTP {res.status}: {res.body[:300]}"

    # Step 5: delete the workflow; the unqualified lookup becomes 404.
    res = oc_client.delete_workflow(psop_id)
    assert res.status == 200, f"delete workflow: HTTP {res.status}: {res.body[:300]}"
    res = oc_client.external_get_psop(psop_id, token=external_token)
    assert res.status == 404, f"unqualified read after delete: HTTP {res.status}: {res.body[:300]}"
