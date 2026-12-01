"""The 26-winter workflow-template FIT case for orchestration-center.

The function maps to one reviewed case in
docs/plans/26-winter/testcases-orchestration-center.csv. The chain under test
is the built-in template library: the listing
``GET /rest/v1/orchestrate/templates``, the twice-importable draft copies of
``template_spn_cross_city_diagnosis`` (``POST /templates/{id}/import``) that
stay unpersisted until an explicit editor save, the revision-pinned public
reads of the saved copy, and the immutability of the source template.
Deterministic assertions only; the final step of the case is cleanup.
"""

import pytest

pytestmark = [
    getattr(pytest.mark, "orchestration-center"),
    getattr(pytest.mark, "with-workload-cluster"),
]

TEMPLATE_ID = "template_spn_cross_city_diagnosis"
TEMPLATE_STEP_COUNT = 3
TEMPLATE_AGENT_COUNT = 3
TEMPLATE_STEP_NAMES = ("diagnosis_city1", "diagnosis_city2", "merge_analysis")
EDITED_TASK_TEXT = "e2e edited task text"


def _template_summary(oc_client):
    res = oc_client.list_workflow_templates()
    assert res.status == 200, f"list templates: HTTP {res.status}: {res.body[:300]}"
    entries = (res.json or {}).get("data") or []
    assert isinstance(entries, list), f"template list is not a list: {res.body[:200]}"
    for entry in entries:
        if entry.get("id") == TEMPLATE_ID:
            return entry
    return None


def _import_template(oc_client, label, template_name):
    res = oc_client.import_workflow_template(TEMPLATE_ID)
    assert res.status == 201, f"import ({label}): HTTP {res.status}: {res.body[:300]}"
    data = (res.json or {}).get("data") or {}
    psop_id = data.get("id")
    assert psop_id and psop_id != TEMPLATE_ID, \
        f"import ({label}) returned no fresh id: {res.body[:300]}"
    steps = data.get("steps") or []
    assert len(steps) == TEMPLATE_STEP_COUNT, \
        f"import ({label}) carries {len(steps)} steps, expected {TEMPLATE_STEP_COUNT}"
    agents = {task.get("agent") for step in steps for task in step.get("subtasks", [])}
    assert len(agents) == TEMPLATE_AGENT_COUNT, \
        f"import ({label}) names {len(agents)} agents, expected {TEMPLATE_AGENT_COUNT}"
    assert data.get("name") == template_name, \
        f"import ({label}) name {data.get('name')!r} does not match the template listing"
    return data


def _delete_workflow_best_effort(oc, workflow_id):
    res = oc.delete_workflow(workflow_id)
    if res.status not in (200, 404):
        raise RuntimeError(f"DELETE workflow {workflow_id} -> HTTP {res.status}")


@getattr(pytest.mark, "FIT-orchestration-center-workflow-template-001")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P1
@pytest.mark.full
def test_workflow_template_001_import_edit_save_and_immutable_source(
        oc_client, external_token, cleanup):
    """FIT-orchestration-center-workflow-template-001: import twice, edit+save one copy, keep the template."""
    # Step 1: the listing carries the bundled template with its graph counts;
    # two imports return distinct fresh ids with the expected graph.
    summary = _template_summary(oc_client)
    assert summary is not None, \
        f"the template list carries no {TEMPLATE_ID}: {(oc_client.list_workflow_templates().body or '')[:300]}"
    assert summary.get("step_count") == TEMPLATE_STEP_COUNT, \
        f"the template step_count is {summary.get('step_count')!r}, expected 3"
    assert summary.get("agent_count") == TEMPLATE_AGENT_COUNT, \
        f"the template agent_count is {summary.get('agent_count')!r}, expected 3"
    template_name = summary.get("name")

    draft_a = _import_template(oc_client, "first import", template_name)
    draft_b = _import_template(oc_client, "second import", template_name)
    assert draft_a["id"] != draft_b["id"], \
        "the two imports returned the same draft id"
    for draft in (draft_a, draft_b):
        assert [step.get("name") for step in draft["steps"]] == list(TEMPLATE_STEP_NAMES), \
            f"the imported graph does not match the template steps: {draft['steps']!r:.200}"
    cleanup.add("delete saved copy", _delete_workflow_best_effort, oc_client, draft_a["id"])

    # Step 2: both drafts are unpersisted (404 on the public read); the edited
    # first copy saves with HTTP 201 under its own id.
    for draft in (draft_a, draft_b):
        res = oc_client.external_get_psop(draft["id"], token=external_token)
        assert res.status == 404, \
            f"unsaved draft {draft['id']} must 404 before save: HTTP {res.status}"

    edited_name = f"{template_name} e2e edited"
    edited = dict(draft_a)
    edited["name"] = edited_name
    edited["steps"] = [dict(step) for step in draft_a["steps"]]
    first_task = dict(edited["steps"][0]["subtasks"][0])
    first_task["description"] = EDITED_TASK_TEXT
    edited["steps"][0]["subtasks"] = [first_task] + edited["steps"][0]["subtasks"][1:]

    res = oc_client.create_workflow(edited)
    assert res.status == 201, f"save the edited draft: HTTP {res.status}: {res.body[:300]}"
    saved_id = ((res.json or {}).get("data") or {}).get("workflow_id")
    assert saved_id == draft_a["id"], \
        f"the save returned {saved_id!r} instead of the edited draft's id {draft_a['id']!r}"

    # Step 3: the saved copy reads with a 64-hex revision; current and
    # revision-pinned reads show the edits with the DAG preserved; the second
    # draft still 404s; a fresh import preserves the original template data.
    res = oc_client.external_get_psop(saved_id, token=external_token)
    assert res.status == 200, f"saved copy read: HTTP {res.status}: {res.body[:300]}"
    current = (res.json or {}).get("data") or {}
    revision = current.get("revision")
    assert isinstance(revision, str) and len(revision) == 64 and \
        all(char in "0123456789abcdef" for char in revision), \
        f"the saved copy has no 64-hex revision: {revision!r}"
    _assert_edited_view(current, "current read", edited_name)

    res = oc_client.external_get_psop(saved_id, revision=revision, token=external_token)
    assert res.status == 200, \
        f"revision-pinned read: HTTP {res.status}: {res.body[:300]}"
    _assert_edited_view((res.json or {}).get("data") or {}, "revision-pinned read", edited_name)

    assert oc_client.external_get_psop(draft_b["id"], token=external_token).status == 404, \
        "the second draft became persisted by the first copy's save"

    fresh = _import_template(oc_client, "fresh import", template_name)
    assert fresh["id"] not in (draft_a["id"], draft_b["id"]), \
        "the fresh import reused a previous draft id"
    assert fresh.get("name") == template_name, \
        f"a previous edit leaked into the template: {fresh.get('name')!r}"
    assert [step.get("name") for step in fresh["steps"]] == list(TEMPLATE_STEP_NAMES), \
        "the fresh import does not preserve the template DAG"
    assert all(
        task.get("description") != EDITED_TASK_TEXT
        for step in fresh["steps"] for task in step.get("subtasks", [])), \
        "the fresh import carries the edited task text"

    # Step 4: the saved copy leaves the current listing and detail; the
    # source template remains available.
    res = oc_client.delete_workflow(saved_id)
    assert res.status == 200, \
        f"delete the saved copy: HTTP {res.status}: {res.body[:300]}"
    assert oc_client.external_get_psop(saved_id, token=external_token).status == 404, \
        "the deleted saved copy is still readable in detail"
    listing = oc_client.list_workflows(limit=1000)
    assert listing.status == 200, f"list workflows: HTTP {listing.status}"
    listed_ids = {entry.get("workflow_id") for entry in (listing.json or {}).get("data") or []}
    assert saved_id not in listed_ids, "the deleted saved copy is still listed"
    assert _template_summary(oc_client) is not None, \
        "the source template disappeared from the listing"


def _assert_edited_view(data, label, edited_name):
    assert data.get("name") == edited_name, \
        f"{label}: the new name is not shown: {data.get('name')!r}"
    tasks = [task for step in data.get("steps") or [] for task in step.get("subtasks", [])]
    assert any(task.get("description") == EDITED_TASK_TEXT for task in tasks), \
        f"{label}: the changed task text is not shown"
    assert [step.get("name") for step in data.get("steps") or []] == list(TEMPLATE_STEP_NAMES), \
        f"{label}: the DAG was not preserved"
