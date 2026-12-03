"""Knowledge graph REST lifecycle cases against the Registry Center and Neo4j."""

from contextlib import ExitStack
from functools import partial
from urllib.parse import quote
from uuid import uuid4

import pytest

from framework.live import REGISTRY, fit, fixture_id, registry_client, required, response_json, setting
from framework.registry_fixtures import _card, _change, _remove, _resource

case = partial(fit, "registry-center")
GRAPH = f"{REGISTRY}/knowledge-graph"


def payload(name, label="Agent"):
    return {"labels": [label], "properties": {"name": name}}


def edge(left, right):
    return {"type": "DEPENDS_ON", "startNodeId": left, "endNodeId": right, "properties": {"weight": 1}}


def error_message(response, status):
    body = response_json(response, status)
    return body["errors"]["error"][0]["errorMessage"]


class Graph:
    def __init__(self, session, cleanup):
        self.session = session
        self.cleanup = cleanup

    @staticmethod
    def path(collection, identity):
        return f"{GRAPH}/{collection}/{quote(identity, safe='')}"

    def create(self, collection, value):
        body = response_json(self.session.post(f"{GRAPH}/{collection}", json=value), 201)
        created = body["data"]
        self.cleanup.callback(self.remove, collection, created["id"], allow_missing=True)
        assert body["success"] is True
        return created

    def remove(self, collection, identity, *, force=False, allow_missing=False):
        path = self.path(collection, identity)
        result = self.session.delete(path, params={"force": str(force).lower()} if force else None)
        assert result.status_code in ((204, 404) if allow_missing else (204,))
        assert self.session.get(path).status_code == 404

    def by_label(self, label):
        body = response_json(self.session.get(f"{GRAPH}/export", params={"filter": f"label={label}"}))
        assert body["success"] is True
        return body["data"]

    def clean_label(self, label):
        data = self.by_label(label)
        for rel in data["relationships"]:
            self.remove("relationships", rel["id"])
        for node in data["nodes"]:
            self.remove("nodes", node["id"])
        assert self.by_label(label)["nodes"] == []


@pytest.fixture
def graph():
    if setting("E2E_REGISTRY_GRAPH_PROFILE") != "enabled":
        pytest.skip("requires the registry with its authenticated Neo4j graph profile enabled")
    with registry_client(required("REGISTRY_ACCESS_TOKEN")) as session, ExitStack() as cleanup:
        yield Graph(session, cleanup)


@case("FIT-registry-center-knowledge-graph-001")
def test_graph_node_create_read_merge_and_delete(graph):
    """FIT-registry-center-knowledge-graph-001: Merge properties of a stored node."""
    request = payload(fixture_id("fit-graph-a"))
    created = graph.create("nodes", request)
    assert created["id"] and created["labels"] == request["labels"] and created["properties"] == request["properties"]
    path = graph.path("nodes", created["id"])
    assert response_json(graph.session.get(path))["data"] == created
    merged = response_json(graph.session.put(path, json={"properties": {"domain": "core"}}))["data"]
    assert merged == created | {"properties": request["properties"] | {"domain": "core"}}
    graph.remove("nodes", created["id"])
    assert error_message(graph.session.get(path), 404) == "Node not found"


def connected_nodes(graph):
    first, second = [graph.create("nodes", payload(fixture_id("fit-graph"))) for _ in range(2)]
    assert first["id"] != second["id"]
    request = edge(first["id"], second["id"])
    relation = graph.create("relationships", request)
    assert relation == request | {"id": relation["id"]}
    return first, second, relation


@case("FIT-registry-center-knowledge-graph-002")
def test_graph_relation_round_trips_endpoints_and_properties(graph):
    """FIT-registry-center-knowledge-graph-002: Store and retrieve a directional relationship."""
    first, second, relation = connected_nodes(graph)
    path = graph.path("relationships", relation["id"])
    assert response_json(graph.session.get(path))["data"] == relation
    graph.remove("relationships", relation["id"])
    for node in (first, second):
        graph.remove("nodes", node["id"])


@case("FIT-registry-center-knowledge-graph-003")
def test_graph_view_contains_created_nodes_and_relationship(graph):
    """FIT-registry-center-knowledge-graph-003: Return a traversable render payload."""
    first, second, relation = connected_nodes(graph)
    path = f"{GRAPH}/graph"
    response = response_json(graph.session.get(path))
    assert response["success"] is True
    nodes = [row for row in response["data"]["nodes"] if row["id"] in {first["id"], second["id"]}]
    assert {row["id"]: row for row in nodes} == {first["id"]: first, second["id"]: second}
    assert len(nodes) == 2
    assert [row for row in response["data"]["relationships"] if row["id"] == relation["id"]] == [relation]
    graph.remove("relationships", relation["id"])
    graph.remove("nodes", first["id"])
    graph.remove("nodes", second["id"])
    after = response_json(graph.session.get(path))["data"]
    assert all(row["id"] not in {first["id"], second["id"]} for row in after["nodes"])
    assert all(row["id"] != relation["id"] for row in after["relationships"])


@case("FIT-registry-center-knowledge-graph-004")
def test_graph_bulk_export_filters_to_fixture_nodes(graph):
    """FIT-registry-center-knowledge-graph-004: Export only a bulk fixture label and its relationships."""
    label = f"FitBulk_{uuid4().hex}"
    assert graph.by_label(label)["nodes"] == []
    graph.cleanup.callback(graph.clean_label, label)
    requests = [payload(fixture_id("fit-bulk"), label) for _ in range(3)]
    bulk = response_json(graph.session.post(f"{GRAPH}/bulk/nodes", json={"nodes": requests}), 201)
    assert bulk["success"] is True and bulk["count"] == 3
    nodes = bulk["data"]
    ids = [node["id"] for node in nodes]
    assert len(set(ids)) == 3
    relationships = [edge(ids[0], ids[1]), edge(ids[1], ids[2])]
    result = response_json(graph.session.post(f"{GRAPH}/bulk/relationships", json={"relationships": relationships}), 201)
    assert result["success"] is True and result["count"] == 2
    exported = graph.by_label(label)
    assert {row["id"]: row for row in exported["nodes"]} == {row["id"]: row for row in nodes}
    assert {row["id"]: row for row in exported["relationships"]} == {row["id"]: row for row in result["data"]}
    graph.clean_label(label)
    assert graph.by_label(label) == {"nodes": [], "relationships": []}


@case("FIT-registry-center-knowledge-graph-005")
def test_relationships_require_explicit_force_when_deleting_node(graph):
    """FIT-registry-center-knowledge-graph-005: Refuse deletion of a node with live relationships."""
    first, second, relation = connected_nodes(graph)
    first_path, relation_path = graph.path("nodes", first["id"]), graph.path("relationships", relation["id"])
    result = graph.session.delete(first_path)
    assert error_message(result, 409) == "Cannot delete node with relationships. Use force=true."
    assert response_json(graph.session.get(first_path))["data"] == first
    assert response_json(graph.session.get(relation_path))["data"] == relation
    graph.remove("nodes", first["id"], force=True)
    assert graph.session.get(relation_path).status_code == 404
    graph.remove("nodes", second["id"])


@case("FIT-registry-center-knowledge-graph-006")
def test_disabled_graph_guard_blocks_reads_and_writes():
    """FIT-registry-center-knowledge-graph-006: Refuse all graph methods when the feature is disabled."""
    if setting("E2E_REGISTRY_GRAPH_PROFILE") != "disabled":
        pytest.skip("requires a registry with the knowledge graph switch disabled")
    neo4j = pytest.importorskip("neo4j")
    name = fixture_id("fit-disabled")
    with registry_client(required("REGISTRY_ACCESS_TOKEN")) as session, neo4j.GraphDatabase.driver(
        required("E2E_REGISTRY_NEO4J_URI"),
        auth=(required("E2E_REGISTRY_NEO4J_USER"), required("E2E_REGISTRY_NEO4J_PASSWORD")),
    ) as driver:
        with driver.session() as database:
            read = "MATCH (n {name: $name}) RETURN count(n) AS count"
            assert database.run(read, name=name).single()["count"] == 0
            for response in (session.get(f"{GRAPH}/nodes"),
                             session.post(f"{GRAPH}/nodes", json=payload(name)),
                             session.get(f"{GRAPH}/graph")):
                assert error_message(response, 404) == "Knowledge graph API is disabled"
            assert database.run(read, name=name).single()["count"] == 0
            assert error_message(session.get(f"{GRAPH}/nodes"), 404) == "Knowledge graph API is disabled"


@case("FIT-registry-center-knowledge-graph-007")
def test_graph_relation_does_not_change_semantic_discovery(graph):
    """FIT-registry-center-knowledge-graph-007: Verify graph traversal is absent from semantic retrieval."""
    required("E2E_REGISTRY_SEMANTIC_FIXTURE")
    org, query = fixture_id("fit-graph"), fixture_id("fit-retrieve")
    registered = []
    for _ in range(2):
        card = _card(fixture_id("fit-card"), organization=org, description=query)
        path = _resource(REGISTRY, card)
        response_json(graph.session.post(f"{REGISTRY}/agent-cards", json={"agentCards": [card]}), 201)
        graph.cleanup.callback(_remove, graph.session, path)
        if not response_json(graph.session.get(path))["agentCards"]:
            _change(graph.session, path, "publish", "FIT graph semantic fixture")
        registered.append((card["name"], path))

    def find_cards():
        result = response_json(graph.session.post(f"{REGISTRY}/agent-cards/semantic-query", json={"task": query}))
        return {card["name"] for card in result["agentCards"] if card["provider"]["organization"] == org}

    nodes = [graph.create("nodes", payload(name)) for name, _ in registered]
    assert response_json(graph.session.get(f"{GRAPH}/graph"))["success"] is True
    assert response_json(graph.session.post(f"{GRAPH}/traverse", json={}), 404) == {"detail": "Not Found"}
    assert response_json(graph.session.get(f"{graph.path('nodes', nodes[0]['id'])}/neighbors"), 404) == {"detail": "Not Found"}
    before = find_cards()
    assert before == {name for name, _ in registered}
    relation = graph.create("relationships", edge(nodes[0]["id"], nodes[1]["id"]))
    assert find_cards() == before
    graph.remove("relationships", relation["id"])
    for node, (_, path) in zip(nodes, registered, strict=True):
        graph.remove("nodes", node["id"])
        assert response_json(graph.session.delete(path))["deleted"] is True


@case("FIT-registry-center-knowledge-graph-008")
def test_graph_import_reports_rejected_items_without_creating_them(graph):
    """FIT-registry-center-knowledge-graph-008: Return per-item errors for partial and failed imports."""
    label = f"FitImport_{uuid4().hex}"
    graph.cleanup.callback(graph.clean_label, label)
    assert graph.by_label(label)["nodes"] == []

    def imported(nodes, relationships, status=201):
        result = graph.session.post(f"{GRAPH}/import", json={"nodes": nodes, "relationships": relationships})
        body = response_json(result, status)
        assert body["success"] is (status == 201)
        return body["data"]

    first, second = [payload(fixture_id("fit-import"), label) for _ in range(2)]
    assert imported([first, second], []) == {"nodesCreated": 2, "relationshipsCreated": 0, "errors": []}
    nodes = {node["properties"]["name"]: node["id"] for node in graph.by_label(label)["nodes"]}
    relationship = edge(nodes[first["properties"]["name"]], nodes[second["properties"]["name"]])
    assert imported([], [relationship]) == {"nodesCreated": 0, "relationshipsCreated": 1, "errors": []}
    whole_graph = response_json(graph.session.get(f"{GRAPH}/graph"))["data"]
    assert any({key: row[key] for key in relationship} == relationship for row in whole_graph["relationships"])
    invalid_node = {"properties": {"name": fixture_id("fit-invalid")}}
    invalid_edge = {"type": "DEPENDS_ON", "endNodeId": relationship["endNodeId"]}
    valid = payload(fixture_id("fit-import"), label)
    mixed = imported([valid, invalid_node], [invalid_edge])
    assert mixed == {"nodesCreated": 1, "relationshipsCreated": 0, "errors": [
        {"index": 1, "message": "Missing labels"}, {"index": 0, "message": "Missing field: startNodeId"},
    ]}
    before = graph.by_label(label)
    assert {node["properties"]["name"] for node in before["nodes"]} == set(nodes) | {valid["properties"]["name"]}
    failed = imported([invalid_node], [invalid_edge], 422)
    assert failed["nodesCreated"] == failed["relationshipsCreated"] == 0
    assert failed["errors"] == [mixed["errors"][0] | {"index": 0}, mixed["errors"][1]]
    assert graph.by_label(label) == before
    graph.clean_label(label)
