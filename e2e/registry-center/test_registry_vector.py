"""Probe the opt-in Milvus index and its authoritative-store boundary."""
from contextlib import ExitStack
from functools import partial

import pytest

from _registry_deployment import RegistryDeployment
from framework.live import REGISTRY, fit, fixture_id, required, response_json, setting
from framework.model_fixture import model_endpoints
from framework.registry_fixtures import _card, _resource

case = partial(fit, "registry-center")
COLLECTION = "agent_card_collection"
CARDS = f"{REGISTRY}/agent-cards"
HEALTH = f"{REGISTRY}/agents/health"
AUTHORITATIVE = "use_vectordb=true replaces the authoritative record store"
VECTOR = [1.0] + [0.0] * 1023


@pytest.fixture
def vector_registry(registry_source):
    url = required("E2E_REGISTRY_MILVUS_URL")
    pymilvus = pytest.importorskip("pymilvus")
    token = setting("E2E_REGISTRY_MILVUS_TOKEN")
    vector_db = pymilvus.MilvusClient(uri=url, token=token, timeout=5)
    with ExitStack() as cleanup:
        cleanup.callback(vector_db.close)
        assert not vector_db.has_collection(COLLECTION), "provide a disposable Milvus database without this collection"

        def drop_collection():
            if vector_db.has_collection(COLLECTION):
                vector_db.drop_collection(COLLECTION)

        cleanup.callback(drop_collection)
        model_config, requests = cleanup.enter_context(model_endpoints(
            registry_source / "fit-embed.yml", embed=lambda _: (200, {"data": [{"embedding": VECTOR}]}),
        ))
        registry = RegistryDeployment(registry_source, "file")
        registry.override_config(use_vectordb="true", **{"startup.strict.storage": "false", "heartbeat.enabled": "true"})
        registry.write_profile("milvus", {"uri": url, "description": "FIT Milvus", "version": "2.x"})
        cleanup.callback(registry.stop)
        registry.start(model_config | ({"MILVUS_TOKEN": token} if token else {}))
        registry.ready()
        with registry.connect() as session:
            card = _card(fixture_id("fit-vector"), organization=fixture_id("fit-vector-org"))
            path = _resource(REGISTRY, card)
            result = session.post(CARDS, json={"agentCards": [card]})
            assert response_json(result, 201)["results"][0]["status"] == "published"
            assert requests["embed"]
            yield session, vector_db, card, path, requests["embed"]


def refused(response):
    error = response_json(response, 503)
    assert AUTHORITATIVE in error["errors"]["error"][0]["errorMessage"]


def remove_from_index(database, name):
    selector = f'name == "{name}"'
    database.delete(COLLECTION, filter=selector)
    database.flush(COLLECTION)
    assert database.query(COLLECTION, filter=selector, output_fields=["name"],
                          consistency_level="Strong") == []


@case("FIT-registry-center-third-party-db-003")
def test_vector_index_stores_real_embeddings(vector_registry):
    """FIT-registry-center-third-party-db-003: Inspect the stored Milvus entity, vector dimension and index."""
    session, database, card, path, requests = vector_registry
    assert response_json(session.get("/health"))["status"] == "ok"
    database.flush(COLLECTION)
    records = database.query(COLLECTION, filter=f'name == "{card["name"]}"', output_fields=["name", "embedding"],
                             consistency_level="Strong")
    record, = records
    assert record["name"] == card["name"] and record["embedding"] == VECTOR
    info = database.describe_index(COLLECTION, "embedding_index")
    assert info["index_type"] == "FLAT" and info["metric_type"] == "L2"
    embed, = requests
    assert card["description"] in str(embed["input"])
    refused(session.delete(path))
    remove_from_index(database, card["name"])


@case("FIT-registry-center-third-party-db-004")
def test_vector_only_reads_refuse_to_make_publication_decisions(vector_registry):
    """FIT-registry-center-third-party-db-004: Refuse list, exact and administrative queries without authoritative records."""
    session, database, card, path, _ = vector_registry
    for endpoint in (CARDS, path, f"{CARDS}/manage"):
        refused(session.get(endpoint))
    refused(session.post(f"{CARDS}/semantic-query", json={"task": "Find a matching agent"}))
    remove_from_index(database, card["name"])


@case("FIT-registry-center-third-party-db-005")
def test_vector_index_does_not_make_an_embedding_similarity_api_available(vector_registry):
    """FIT-registry-center-third-party-db-005: Distinguish a stored embedding from an exposed similarity API."""
    session, database, card, _, calls = vector_registry
    baseline = len(calls)
    refused(session.post(f"{CARDS}/semantic-query", json={"task": "Find a matching agent"}))
    refused(session.get(CARDS, params={"semantic_task": "Find a matching agent"}))
    candidate = session.post(f"{CARDS}/similarity-search", json={"task": "Find a matching agent"})
    assert candidate.status_code == 404 and candidate.json() == {"detail": "Not Found"}
    assert len(calls) == baseline
    remove_from_index(database, card["name"])
