"""Publication transitions and semantic query validation."""

from contextlib import ExitStack
from functools import partial

from framework.live import REGISTRY, fit, fixture_id, registry_client, required, response_json
from framework.registry_fixtures import _card, _change, _remove, _resource

case = partial(fit, "registry-center")
CARDS = f"{REGISTRY}/agent-cards"


def find_card(data, name):
    return next((card for card in data["agentCards"] if (card.get("agentCard") or card)["name"] == name), None)


@case("FIT-registry-center-semantic-search-004")
def test_publication_status_changes_all_discovery_views():
    """FIT-registry-center-semantic-search-004: Update list and detail visibility after review."""
    name = fixture_id("fit-status")
    card = _card(name, organization=fixture_id("fit-org"))
    detail = _resource(REGISTRY, card)
    with registry_client(required("REGISTRY_ACCESS_TOKEN")) as admin, ExitStack() as cleanup:
        created = admin.post(CARDS, json={"agentCards": [card]})
        if created.status_code == 201:
            cleanup.callback(_remove, admin, detail)
        response_json(created, 201)

        def observe(state, visible):
            listed = response_json(admin.get(CARDS, params={"name": name}))
            by_id = response_json(admin.get(detail))
            assert (find_card(listed, name) is not None) is visible
            assert (find_card(by_id, name) is not None) is visible
            dashboard = response_json(admin.get(f"{CARDS}/manage"))
            record = find_card(dashboard, name)
            assert record["publishStatus"] == state
            assert dashboard["statusCounts"][state] >= 1

        observe("registered", False)
        _change(admin, detail, "publish", "FIT approval")
        observe("published", True)
        _change(admin, detail, "deprecate", "FIT retirement")
        observe("deprecated", False)
        assert response_json(admin.delete(detail))["deleted"] is True
        assert not find_card(response_json(admin.get(f"{CARDS}/manage")), name)


@case("FIT-registry-center-semantic-search-006")
def test_semantic_query_validates_task_length_and_top_n():
    """FIT-registry-center-semantic-search-006: Reject malformed task and retrieval limits."""
    with registry_client(required("REGISTRY_ACCESS_TOKEN")) as admin:
        def state():
            listing = response_json(admin.get(CARDS))["agentCards"]
            stats = response_json(admin.get(f"{CARDS}/manage"))["statusCounts"]
            return listing, stats

        before = state()
        url = f"{CARDS}/semantic-query"
        for task in ("", "x" * 10001):
            body = response_json(admin.post(url, json={"task": task}), 422)
            assert body["errors"]["error"][0]["errorMessage"] == (
                "task must be a non-empty string of at most 10000 characters"
            )
        for limit in (0, 51):
            body = response_json(admin.post(url, params={"top_n": limit}, json={"task": "Check status"}), 422)
            assert "top_n" in str(body)
        assert state() == before
