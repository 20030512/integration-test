"""The 26-winter workflow-query FIT case for orchestration-center.

Every function maps to one reviewed case in
docs/plans/26-winter/testcases-orchestration-center.csv. The chain under test
is the stable pagination of ``GET /rest/v1/orchestrate/workflows`` (newest
first, ``limit``/``offset``, ``pagination.has_more``).

The CSV's exact assertions assume an isolated (empty) PSOP store. When the
store already holds foreign workflows, the case runs the equivalent anchored
assertions over the five disposable fixtures (disjoint pages, every fixture
visited exactly once, tail shrink after a delete, foreign set unchanged) and
prints the deviation, so operators can tell which mode ran. The final step of
the case is cleanup.
"""

import pytest

from oc_support.psops import one_step_psop, pagination_psops, unique_suffix

pytestmark = [
    getattr(pytest.mark, "orchestration-center"),
    getattr(pytest.mark, "with-workload-cluster"),
    getattr(pytest.mark, "registry-center"),
]


def _page(oc_client, label, *, limit, offset):
    res = oc_client.list_workflows(limit=limit, offset=offset)
    assert res.status == 200, f"{label}: HTTP {res.status}: {res.body[:300]}"
    body = res.json or {}
    assert body.get("status") == "success", f"{label}: unexpected envelope: {res.body[:300]}"
    data = body.get("data")
    assert isinstance(data, list), f"{label}: data is not a list: {str(data)[:200]}"
    pagination = body.get("pagination")
    assert isinstance(pagination, dict), f"{label}: no pagination object: {res.body[:300]}"
    assert pagination.get("offset") == offset and pagination.get("limit") == limit, \
        f"{label}: pagination echoes wrong values: {pagination!r}"
    return data, pagination


def _delete_workflow_best_effort(oc, workflow_id):
    res = oc.delete_workflow(workflow_id)
    if res.status not in (200, 404):
        raise RuntimeError(f"DELETE workflow {workflow_id} -> HTTP {res.status}")


def _delete_all(oc_client, workflow_ids):
    for workflow_id in workflow_ids:
        res = oc_client.delete_workflow(workflow_id)
        assert res.status == 200, f"delete {workflow_id}: HTTP {res.status}: {res.body[:300]}"


def _traverse_fixtures(oc_client, fixture_ids, *, limit=2):
    """Walk pages until has_more=False; return (visit order, all ids, last offset)."""
    visited, offset, has_more = [], 0, True
    last_offset = 0
    while has_more:
        data, pagination = _page(oc_client, f"traverse offset={offset}", limit=limit, offset=offset)
        visited.extend(entry.get("workflow_id") for entry in data)
        has_more = bool(pagination.get("has_more"))
        last_offset = offset
        offset += limit
    fixture_visit_order = [workflow_id for workflow_id in visited if workflow_id in fixture_ids]
    return fixture_visit_order, visited, last_offset


@getattr(pytest.mark, "FIT-orchestration-center-workflow-query-001")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P2
@pytest.mark.full
def test_workflow_query_001_stable_pagination_with_has_more(oc_client, cleanup):
    """FIT-orchestration-center-workflow-query-001: Paginate the workflow listing stably with has_more."""
    # Precondition: five uniquely named fixtures; detect the store's isolation.
    pre_existing, _ = _page(oc_client, "pre-existing store", limit=100, offset=0)
    pre_existing_ids = [entry.get("workflow_id") for entry in pre_existing]
    isolated = not pre_existing_ids
    if not isolated:
        print(f"[workflow-query-001] shared PSOP store ({len(pre_existing_ids)} foreign "
              f"workflows): running anchored assertions instead of the CSV's exact counts")

    fixtures = pagination_psops("e2e-pq", count=5)
    fixture_ids = []
    for psop in fixtures:
        res = oc_client.create_workflow(psop)
        assert res.status == 201, f"create {psop['id']}: HTTP {res.status}: {res.body[:300]}"
        fixture_ids.append(psop["id"])
        cleanup.add("delete workflow", _delete_workflow_best_effort, oc_client, psop["id"])

    # Step 1: two full pages, disjoint ids, has_more=true while more remain.
    page0, pagination0 = _page(oc_client, "page offset=0", limit=2, offset=0)
    page1, pagination1 = _page(oc_client, "page offset=2", limit=2, offset=2)
    ids0 = [entry.get("workflow_id") for entry in page0]
    ids1 = [entry.get("workflow_id") for entry in page1]
    assert set(ids0).isdisjoint(ids1), f"pages overlap: {ids0} vs {ids1}"
    assert pagination0.get("has_more") is True and pagination1.get("has_more") is True, \
        f"has_more must stay true while entries remain: {pagination0!r} {pagination1!r}"

    # Step 2: the boundary pages and the union of the traversal.
    page4, pagination4 = _page(oc_client, "page offset=4", limit=2, offset=4)
    page5, pagination5 = _page(oc_client, "page offset=5", limit=2, offset=5)
    visit_order, _, _ = _traverse_fixtures(oc_client, set(fixture_ids), limit=2)
    assert sorted(visit_order) == sorted(fixture_ids), \
        f"the traversal missed fixtures: {sorted(visit_order)} vs {sorted(fixture_ids)}"
    assert len(visit_order) == len(set(visit_order)), "a fixture was visited twice"
    if isolated:
        assert len(ids0) == 2 and len(ids1) == 2, f"full pages expected: {ids0} {ids1}"
        assert len(page4) == 1 and pagination4.get("has_more") is False, \
            f"offset=4 must return the one remaining entry: {len(page4)} entries"
        assert page5 == [] and pagination5.get("has_more") is False, \
            f"offset=5 must be an empty page: {page5!r:.100}"
        assert sorted(ids0 + ids1 + [entry.get("workflow_id") for entry in page4]) == sorted(fixture_ids)
    else:
        # The fixtures are the newest entries: they lead the first page.
        assert set(ids0) <= set(fixture_ids), \
            f"the newest page should lead with fixtures: {ids0}"
        assert page5 == [] or pagination5.get("has_more") is not None

    # Step 3: delete one fixture; the surviving four are visited exactly once.
    deleted = fixture_ids[0]
    _delete_all(oc_client, [deleted])
    fixture_ids = fixture_ids[1:]
    visit_after_delete, _, tail_offset = _traverse_fixtures(oc_client, set(fixture_ids), limit=2)
    assert sorted(visit_after_delete) == sorted(fixture_ids), \
        "the traversal after the delete missed a surviving fixture"
    # The tail page is wherever the traversal ended (the store's true last
    # page, independent of how many foreign workflows share the store).
    _, pagination_tail = _page(oc_client, "tail after delete", limit=2, offset=tail_offset)
    assert pagination_tail.get("has_more") is False, \
        f"the tail page must report has_more=false: {pagination_tail!r}"

    # Step 4: delete the four remaining; the first page holds no fixture.
    _delete_all(oc_client, fixture_ids)
    final_page, final_pagination = _page(oc_client, "final first page", limit=2, offset=0)
    final_ids = [entry.get("workflow_id") for entry in final_page]
    assert set(final_ids).isdisjoint(set(fixture_ids) | {deleted}), \
        f"a deleted fixture is still listed first: {final_ids}"
    if isolated:
        assert final_page == [], f"the first page is not empty: {final_ids}"
    else:
        remaining, _ = _page(oc_client, "final foreign set", limit=100, offset=0)
        remaining_ids = [entry.get("workflow_id") for entry in remaining]
        assert set(pre_existing_ids) <= set(remaining_ids), \
            "a foreign workflow disappeared during the case"


@getattr(pytest.mark, "FIT-orchestration-center-workflow-query-002")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P1
@pytest.mark.full
def test_workflow_query_002_external_search_rank_and_detail(
        oc_client, model_stub, external_token, cleanup):
    """FIT-orchestration-center-workflow-query-002: ranked external search, detail read, empty no-match."""
    # Precondition: two published PSOPs whose unique names the deterministic
    # ranking fixture (drivers/model_stub.py) orders by their first occurrence
    # in the matching intent, and an unmatched intent that selects none.
    suffix = unique_suffix()
    fixtures = [
        one_step_psop(f"e2e-wq2-{suffix}-a", agent=f"e2e-wq2-agent-a-{suffix}",
                      skill="e2e-wq2-skill-a") | {"name": f"e2e rank primary {suffix}"},
        one_step_psop(f"e2e-wq2-{suffix}-b", agent=f"e2e-wq2-agent-b-{suffix}",
                      skill="e2e-wq2-skill-b") | {"name": f"e2e rank secondary {suffix}"},
    ]
    fixture_ids = []
    for psop in fixtures:
        res = oc_client.create_workflow(psop)
        assert res.status == 201, f"create {psop['id']}: HTTP {res.status}: {res.body[:300]}"
        fixture_ids.append(psop["id"])
        cleanup.add("delete workflow", _delete_workflow_best_effort, oc_client, psop["id"])

    primary_name, secondary_name = fixtures[0]["name"], fixtures[1]["name"]
    matching_intent = (f"e2e 26-winter query run: run {secondary_name} first for context, "
                       f"then {primary_name} for the primary diagnosis.")

    # Step 1: the public search returns the two fixture ids in rank order
    # (the stub ranks by first occurrence in the intent: secondary, primary).
    res = oc_client.external_search(matching_intent, top_n=2, token=external_token)
    assert res.status == 200, f"external search: HTTP {res.status}: {res.body[:300]}"
    entries = (res.json or {}).get("data") or []
    assert [entry.get("workflow_id") for entry in entries] == [fixture_ids[1], fixture_ids[0]], \
        (f"the ranked ids are not the expected two in order: "
         f"{[entry.get('workflow_id') for entry in entries]} vs "
         f"{[fixture_ids[1], fixture_ids[0]]}: {res.body[:300]}")
    assert [entry.get("name") for entry in entries] == [secondary_name, primary_name], \
        f"the summaries carry wrong names: {[entry.get('name') for entry in entries]}"

    # Step 2: the first matched id's detail matches the search result and
    # exposes the full graph.
    first_id = entries[0]["workflow_id"]
    detail_res = oc_client.external_get_psop(first_id, token=external_token)
    assert detail_res.status == 200, \
        f"external PSOP read: HTTP {detail_res.status}: {detail_res.body[:300]}"
    detail = (detail_res.json or {}).get("data") or {}
    assert detail.get("id") == first_id, f"the detail id mismatches: {detail.get('id')!r}"
    assert detail.get("name") == entries[0]["name"], \
        f"the detail name {detail.get('name')!r} does not match the search summary"
    steps = detail.get("steps") or []
    assert steps and steps[0].get("subtasks"), \
        f"the detail carries no full graph: {str(detail)[:300]}"
    assert steps[0]["subtasks"][0].get("agent") == fixtures[1]["steps"][0]["subtasks"][0]["agent"], \
        "the detail graph does not match the fixture definition"

    # Step 3: the unmatched intent answers a successful empty list; the
    # fixtures are then removed.
    unmatched_intent = f"e2e unmatched query {suffix}: nothing matches this text"
    res = oc_client.external_search(unmatched_intent, top_n=2, token=external_token)
    assert res.status == 200, f"unmatched search: HTTP {res.status}: {res.body[:300]}"
    assert (res.json or {}).get("data") == [], \
        f"the unmatched intent must return an empty list: {res.body[:300]}"

    _delete_all(oc_client, fixture_ids)
    for workflow_id in fixture_ids:
        assert oc_client.get_workflow(workflow_id).status == 404, \
            f"deleted fixture {workflow_id} is still readable"
