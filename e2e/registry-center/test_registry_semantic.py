"""Exercise Registry publication rules at both sides of the model boundary."""
import json
from contextlib import ExitStack, contextmanager
from functools import partial

from _registry_deployment import RegistryDeployment
from framework.live import REGISTRY, fit, fixture_id, response_json
from framework.model_fixture import chat_model
from framework.registry_fixtures import _card, _change, _remove, _resource

case = partial(fit, "registry-center")
CARDS = f"{REGISTRY}/agent-cards"
LAYERS = f"{REGISTRY}/agent-cards-with-layer"
SEMANTIC = f"{CARDS}/semantic-query"


def agents_in_prompt(messages):
    prompt = messages[-1]["content"]
    _, agents = prompt.split("Available Agents:\n", 1)
    return json.loads(agents.split("\n\nAnalyze", 1)[0])


@contextmanager
def approved_registry(registry_source, response, module="agent_registry.start"):
    with ExitStack() as cleanup:
        registry = RegistryDeployment(registry_source, "file")
        model_env, requests = cleanup.enter_context(chat_model(registry_source / "fit-models.yml", response))
        registry.override_config(agent_approval_enabled="true")
        cleanup.callback(registry.stop)
        registry.start(model_env, entrypoint=module)
        registry.ready()
        session = cleanup.enter_context(registry.connect())
        with ExitStack() as cards:
            yield registry, model_env, requests, session, cards


def register(session, cleanup, organization, name, description, *, layer=None, published=False):
    item = _card(name, organization=organization, description=description)
    path = _resource(REGISTRY, item)
    payload = {"agentCard": item, "layer": layer} if layer else item
    assert response_json(session.post(CARDS, json={"agentCards": [payload]}), 201)["results"][0]["status"] == "registered"
    cleanup.callback(_remove, session, path)
    if published:
        _change(session, path, "publish", "FIT published model candidate")
    return path


def match_description(messages, marker):
    return json.dumps([
        {key: item[key] for key in ("name", "organization")}
        for item in agents_in_prompt(messages) if marker in item["description"]
    ])


@case("FIT-registry-center-semantic-search-001")
def test_pending_agents_never_reach_model_or_results(registry_source):
    """FIT-registry-center-semantic-search-001: Select a published agent and omit its pending peer before calling the model."""
    org = fixture_id("fit-semantic")
    published, pending = "published-ran", "pending-ran"
    marker = "radio traffic energy savings"
    with approved_registry(registry_source, lambda messages: match_description(messages, marker)) as (_, _, requests, session, cleanup):
        published_path = register(session, cleanup, org, published, marker, published=True)
        pending_path = register(session, cleanup, org, pending, marker)
        result, = response_json(session.post(SEMANTIC, json={"task": marker}))["agentCards"]
        assert result["name"] == published
        assert result == response_json(session.get(published_path))["agentCards"][0]
        assert "status" not in result and "publishStatus" not in result
        request, = requests
        assert [item["name"] for item in agents_in_prompt(request["messages"])] == [published]
        assert response_json(session.get(pending_path))["agentCards"] == []


@case("FIT-registry-center-semantic-search-002")
def test_layered_search_applies_publication_and_layer_before_ranking(registry_source):
    """FIT-registry-center-semantic-search-002: Rank only published agents from the requested layer."""
    org = fixture_id("fit-layered")
    marker = "metro routing"
    with approved_registry(registry_source, lambda messages: match_description(messages, marker)) as (_, _, requests, session, cleanup):
        register(session, cleanup, org, "service-ready", marker, layer="service", published=True)
        register(session, cleanup, org, "service-pending", marker, layer="service")
        register(session, cleanup, org, "network-ready", marker, layer="network", published=True)
        register(session, cleanup, org, "network-pending", marker, layer="network")
        endpoint = f"{LAYERS}/semantic-query"
        result = response_json(session.post(endpoint, json={"layer": "service", "task": marker}))
        assert result["count"] == 1
        agent, = result["agents"]
        assert agent["layer"] == "service" and agent["agentCard"]["name"] == "service-ready"
        request, = requests
        assert [agent["name"] for agent in agents_in_prompt(request["messages"])] == ["service-ready"]
        error = response_json(session.post(endpoint, json={"layer": "service"}), 422)
        assert "task" in json.dumps(error).lower()
        exact = response_json(session.post(LAYERS, json={"layer": "network"}))
        assert [row["agentCard"]["name"] for row in exact["agents"]] == ["network-ready"]


@case("FIT-registry-center-semantic-search-003")
def test_custom_retrieval_is_filtered_in_order_at_the_api_boundary(registry_source):
    """FIT-registry-center-semantic-search-003: Filter custom handler output using stored publication state without changing order."""
    org = fixture_id("fit-custom")
    names = ("ready-first", "pending-middle", "ready-last")
    fixtures = [_card(name, organization=org) for name in names]
    (registry_source / "fit_retrieve.py").write_text(
        "from a2a.types import AgentCard\n"
        "from google.protobuf.json_format import ParseDict\n"
        "from common.custom.custom_handle import BaseHandler, HandlerRegistry, InterfaceType\n"
        "from agent_registry.start import main\n\n"
        "class FixedRetrieve(BaseHandler):\n"
        "    async def handle(self, task, top_n):\n"
        f"        return [ParseDict(value, AgentCard()) for value in {fixtures!r}]\n\n"
        "HandlerRegistry.register(InterfaceType.RETRIEVE, FixedRetrieve)\n"
        "main()\n", encoding="utf-8",
    )
    with approved_registry(registry_source, lambda messages: match_description(messages, "match"),
                           module="fit_retrieve") as (registry, env, requests, session, cleanup):
        for index, name in enumerate(names):
            register(session, cleanup, org, name, "match", published=index != 1)
        custom = response_json(session.post(SEMANTIC, json={"task": "match"}))["agentCards"]
        assert [item["name"] for item in custom] == [names[0], names[2]]
        assert not requests
        registry.stop()
        registry.start(env)
        registry.ready()
        builtin = response_json(session.post(SEMANTIC, json={"task": "match"}))["agentCards"]
        assert {item["name"] for item in builtin} == {names[0], names[2]}
        assert len(requests) == 1
        assert response_json(session.get(f"{CARDS}/{org}/{names[1]}")) == {"agentCards": []}


@case("FIT-registry-center-semantic-search-005")
def test_empty_published_candidate_set_short_circuits_model(registry_source):
    """FIT-registry-center-semantic-search-005: Return an empty semantic response without sending pending cards to the model."""
    org = fixture_id("fit-no-semantic-match")
    marker = "satellite link budget"
    with approved_registry(registry_source, lambda messages: match_description(messages, marker)) as (_, _, requests, session, cleanup):
        for name in ("pending-satellite-a", "pending-satellite-b"):
            register(session, cleanup, org, name, marker)
        assert response_json(session.post(SEMANTIC, json={"task": marker})) == {"agentCards": []}
        assert not requests
