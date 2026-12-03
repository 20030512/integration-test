
"""Registry lifecycle and listener checks from the Registry Center case table."""

from contextlib import ExitStack
from functools import partial

from framework.live import REGISTRY, fit, fixture_id, registry_client, required, response_json
from framework.registry_fixtures import _card, _cards, _change, _remove, _resource

case = partial(fit, "registry-center")
INTEGRATION = "/integration/v1"


@case("FIT-registry-center-integration-api-001")
def test_registry_cross_listener_vendor_lifecycle():
    """FIT-registry-center-integration-api-001: Register and publish a card across both ports."""
    main_token = required("REGISTRY_ACCESS_TOKEN")
    owner_token = required("REGISTRY_INTEGRATION_VENDOR_TOKEN")
    other_token = required("REGISTRY_INTEGRATION_OTHER_VENDOR_TOKEN")
    reader_token = required("REGISTRY_INTEGRATION_READER_TOKEN")
    card = _card(fixture_id("vendor"), organization=fixture_id("fit-org"))
    internal = _resource(REGISTRY, card)
    external = _resource(INTEGRATION, card)
    with (registry_client(main_token) as main, registry_client(owner_token, integration=True) as owner,
          registry_client(other_token, integration=True) as other, registry_client(reader_token, integration=True) as reader,
          ExitStack() as cleanup):
        created = owner.post(f"{INTEGRATION}/agent-cards", json={"agentCards": [card]})
        if created.status_code == 201:
            cleanup.callback(_remove, main, internal)
        response_json(created, 201)
        management = response_json(main.get(f"{REGISTRY}/agent-cards/manage"))["agentCards"]
        pending = next(item for item in management if (item.get("agentCard") or item)["name"] == card["name"])
        assert pending["publishStatus"] == "registered"
        assert _cards(main, internal) == _cards(reader, external) == []

        _change(main, internal, "publish", "Approved by registry E2E")
        assert _cards(main, internal) == _cards(reader, external)
        assert _cards(reader, external)[0]["name"] == card["name"]

        updated = card | {"description": "Own-card replacement"}
        response_json(other.put(external, json={"agentCards": [updated]}), 403)
        response_json(other.delete(external), 403)
        assert _cards(main, internal)[0]["description"] == card["description"]
        response_json(owner.put(external, json={"agentCards": [updated]}))
        assert _cards(main, internal)[0]["description"] == updated["description"]
        assert _cards(reader, external)[0]["description"] == updated["description"]

        response_json(owner.delete(external))
        assert _cards(main, internal) == _cards(reader, external) == []


@case("FIT-registry-center-review-lifecycle-001")
def test_registry_review_resubmission_and_discovery():
    """FIT-registry-center-review-lifecycle-001: Resubmit a rejected AgentCard for approval."""
    token = required("REGISTRY_ACCESS_TOKEN")
    required("E2E_REGISTRY_SEMANTIC_FIXTURE")
    org = fixture_id("fit-review")
    task = fixture_id("review-capability")
    card_a = _card(fixture_id("rejected"), organization=org, description=task)
    card_b = _card(fixture_id("published"), organization=org, description=task)
    path_a, path_b = (_resource(REGISTRY, c) for c in (card_a, card_b))
    with registry_client(token) as main, ExitStack() as cleanup:
        for card, path in ((card_a, path_a), (card_b, path_b)):
            result = main.post(f"{REGISTRY}/agent-cards", json={"agentCards": [card]})
            if result.status_code == 201:
                cleanup.callback(_remove, main, path)
            response_json(result, 201)
        assert _cards(main, path_a) == _cards(main, path_b) == []

        def semantic_names():
            result = response_json(main.post(f"{REGISTRY}/agent-cards/semantic-query", json={"task": task}))
            return {c["name"] for c in result["agentCards"] if c.get("provider", {}).get("organization") == org}

        _change(main, path_a, "reject", "Need corrected card")
        _change(main, path_b, "publish", "B approved")
        assert not _cards(main, path_a) and _cards(main, path_b)
        assert semantic_names() == {card_b["name"]}

        response_json(main.post(f"{path_a}/publish", json={"remark": "Direct approval is invalid"}), 409)
        corrected = card_a | {"description": f"{task} corrected"}
        response_json(main.put(path_a, json={"agentCards": [corrected]}))
        review = response_json(main.get(f"{path_a}/review-status"))
        assert review["status"] == "registered"
        assert review["last_transition"]["reason"] == "resubmitted"
        assert _cards(main, path_a) == []

        _change(main, path_a, "publish", "Corrected card approved")
        _change(main, path_b, "deprecate", "B retired")
        assert _cards(main, path_a)[0]["description"] == corrected["description"]
        assert _cards(main, path_b) == []
        assert semantic_names() == {card_a["name"]}
        assert response_json(main.get(f"{path_a}/review-status"))["history"][0]["reason"] == "Corrected card approved"
        assert response_json(main.get(f"{path_b}/review-status"))["history"][0]["reason"] == "B retired"
        for path in (path_a, path_b):
            response_json(main.delete(path))
            assert _cards(main, path) == []
@case("FIT-registry-center-integration-api-002")
def test_registry_integration_filters_discovery_and_layer():
    """FIT-registry-center-integration-api-002: Filter published cards on integration discovery."""
    token = required("REGISTRY_ACCESS_TOKEN")
    reader = required("REGISTRY_INTEGRATION_READER_TOKEN")
    required("E2E_REGISTRY_SEMANTIC_FIXTURE")
    org = fixture_id("fit-layer")
    query = fixture_id("layer-lookup")
    service = _card(fixture_id("service"), organization=org, description=query)
    network = _card(fixture_id("network"), organization=org, description=query)
    pending = _card(fixture_id("pending"), organization=org, description=query)
    with registry_client(token) as main, registry_client(reader, integration=True) as external, ExitStack() as cleanup:
        for card, layer in ((service, "service"), (network, "network"), (pending, "service")):
            path = _resource(REGISTRY, card)
            created = main.post(f"{REGISTRY}/agent-cards", json={"agentCards": [
                {"agentCard": card, "layer": layer},
            ]})
            if created.status_code == 201:
                cleanup.callback(_remove, main, path)
            response_json(created, 201)
            if card != pending:
                _change(main, path, "publish", "Integration layer fixture")

        def names(cards):
            return {item["name"] for item in cards if item["provider"]["organization"] == org}

        def layer_names(result):
            fixtures = [item for item in result["agents"] if item["agentCard"]["provider"]["organization"] == org]
            assert all(item["layer"] == "service" for item in fixtures)
            return {item["agentCard"]["name"] for item in fixtures}

        for session, prefix in ((main, REGISTRY), (external, INTEGRATION)):
            listed = response_json(session.get(f"{prefix}/agent-cards", params={"organization": org}))["agentCards"]
            assert names(listed) == {service["name"], network["name"]}
            assert _cards(session, _resource(prefix, pending)) == []
        assert _cards(main, _resource(REGISTRY, service)) == _cards(external, _resource(INTEGRATION, service))
        semantic = response_json(external.post(f"{INTEGRATION}/agent-cards/semantic-query", json={"task": query}))
        assert names(semantic["agentCards"]) == {service["name"], network["name"]}
        layer_path = f"{INTEGRATION}/agent-cards-with-layer"
        assert layer_names(response_json(external.post(layer_path, json={"layer": "service", "limit": 100}))) == {service["name"]}
        assert layer_names(response_json(external.post(f"{layer_path}/semantic-query", json={
            "task": query, "layer": "service",
        }))) == {service["name"]}
        layer_detail = f"{layer_path}/{org}/{service['name']}"
        layer_pending = f"{layer_path}/{org}/{pending['name']}"
        detail = response_json(external.get(layer_detail))
        assert detail["layer"] == "service" and detail["agentCard"]["name"] == service["name"]
        assert external.get(layer_pending).status_code == 404
        with registry_client(integration=True) as anonymous:
            assert anonymous.get(layer_detail).status_code == 401
        cleanup.close()
        for card in (service, network, pending):
            assert _cards(main, _resource(REGISTRY, card)) == _cards(external, _resource(INTEGRATION, card)) == []
