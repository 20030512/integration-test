
"""Lifecycle acceptance for a dedicated openan-demo mockagent deployment."""

import asyncio
import json
from contextlib import ExitStack
from functools import partial
from pathlib import Path
from urllib.parse import quote

import pytest

from framework.live import REGISTRY, client, fit, fixture_id, registry_client, required, response_json, setting

case = partial(fit, "openan-demo")


def _snapshot(session, path):
    return response_json(session.get(f"{path}/status"))


async def _ready(session, path, declared_ids):
    async with asyncio.timeout(45):
        while True:
            status = await asyncio.to_thread(_snapshot, session, path)
            agents = status["agents"]
            if {item["id"] for item in agents} == declared_ids and all(
                item["running"] and item["healthy"] and item["pid"] for item in agents
            ):
                assert status["status"] == "ready"
                return {item["id"]: item["pid"] for item in agents}
            await asyncio.sleep(0.25)


def _stop(session, path):
    result = response_json(session.post(f"{path}/stop"))
    assert result["status"] == "stopped"
    status = _snapshot(session, path)
    assert status["status"] == "stopped"
    assert all(not item["running"] and not item["healthy"] for item in status["agents"])


@case("FIT-openan-demo-scenario-lifecycle-002")
def test_unknown_scenario_cannot_change_registered_scenario_state():
    """FIT-openan-demo-scenario-lifecycle-002: Reject unknown scenarios before starting or stopping agents."""
    base = required("E2E_DEMO_MANAGEMENT_URL")
    if setting("E2E_DEMO_DISPOSABLE") != "1":
        pytest.skip("requires an isolated scenario catalog")
    declared = f"/api/v1/scenarios/{required('E2E_DEMO_SCENARIO_ID')}"
    unknown = f"/api/v1/scenarios/{fixture_id('fit-missing-scenario')}"
    with client(base, ca=setting("E2E_DEMO_CA_CERT")) as session, registry_client() as registry:
        login = response_json(session.post("/api/v1/auth/login", json={
            "username": required("E2E_DEMO_USERNAME"), "password": required("E2E_DEMO_PASSWORD"),
        }))
        assert login["role"] == "admin"
        session.headers["Authorization"] = f"Bearer {login['token']}"
        before = _snapshot(session, declared)
        cards = response_json(registry.get(f"{REGISTRY}/agent-cards"))
        for path in (unknown, f"{unknown}/status"):
            assert session.get(path).status_code == 404
        for operation in ("init", "stop"):
            assert session.post(f"{unknown}/{operation}").status_code == 404
        assert _snapshot(session, declared) == before
        assert response_json(registry.get(f"{REGISTRY}/agent-cards")) == cards


@case("FIT-openan-demo-scenario-lifecycle-001")
@pytest.mark.asyncio
async def test_mockagent_scenario_runs_task_and_stops():
    """FIT-openan-demo-scenario-lifecycle-001: Run and stop one mockagent scenario."""
    base = required("E2E_DEMO_MANAGEMENT_URL")
    if setting("E2E_DEMO_DISPOSABLE") != "1":
        pytest.skip("scenario lifecycle requires its own mockagent data directory and processes")
    scenario_id = required("E2E_DEMO_SCENARIO_ID")
    user = required("E2E_DEMO_USERNAME")
    password = required("E2E_DEMO_PASSWORD")
    organization = required("E2E_DEMO_ORGANIZATION")
    runtime_root = Path(required("E2E_DEMO_RUNTIME_ROOT")).resolve(strict=True)
    replay_paths = {
        Path(name).resolve() for name in json.loads(required("E2E_DEMO_RUNTIME_FILES"))
    }
    assert len(replay_paths) == 2 and all(path.is_relative_to(runtime_root) for path in replay_paths)
    assert all(not path.exists() for path in replay_paths), "use fresh scenario runtime paths"
    cards_path = Path(required("E2E_DEMO_SEED_CARDS"))
    seed_cards = json.loads(cards_path.read_text(encoding="utf-8"))
    assert seed_cards and all(card["provider"]["organization"] == organization for card in seed_cards)
    task = required("E2E_DEMO_TASK_TEXT")
    template_uri = required("E2E_DEMO_TASK_TEMPLATE_URI")
    assert template_uri.startswith("Task-T/")
    expected = required("E2E_DEMO_EXPECTED_RESULT")
    pytest.importorskip("workflow_engine")
    from a2a.types import Part
    from workflow_engine import A2ATExtension, MessageContent
    from workflow_engine.client.a2a_transport import A2ATransport
    from workflow_engine.client.engine_client import WorkflowEngineClient

    path = f"/api/v1/scenarios/{scenario_id}"
    with (client(base, ca=setting("E2E_DEMO_CA_CERT")) as demo,
          registry_client() as registry, ExitStack() as cleanup):
        login = response_json(demo.post("/api/v1/auth/login", json={"username": user, "password": password}))
        assert login["role"] == "admin"
        demo.headers["Authorization"] = f"Bearer {login['token']}"
        scenario = response_json(demo.get(path))
        declared = {agent["id"] for agent in scenario["agents"]}
        assert declared
        hosts = [item for item in scenario["agents"] if item.get("role") == "workflow-host"]
        assert len(hosts) == 1 and hosts[0]["agent"]["name"]
        host = hosts[0]
        host_cards = [
            card for card in seed_cards
            if card["name"] in {host["agent"]["name"], f"mockagent_{host['id']}"}
        ]
        assert len(host_cards) == 1, "provide one AgentCard for the scenario's workflow host"
        host_name = host_cards[0]["name"]
        status = _snapshot(demo, path)
        assert status["status"] == "stopped" and not any(item["running"] for item in status["agents"])

        def remove_card(path):
            assert registry.delete(path).status_code == 200
            assert not response_json(registry.get(path))["agentCards"]

        for card in seed_cards:
            card_path = f"{REGISTRY}/agent-cards/{quote(organization, safe='')}/{quote(card['name'], safe='')}"
            assert not response_json(registry.get(card_path))["agentCards"]
            created = registry.post(f"{REGISTRY}/agent-cards", json={"agentCards": [card]})
            if created.status_code == 201:
                cleanup.callback(remove_card, card_path)
            response_json(created, 201)
            assert response_json(registry.get(card_path))["agentCards"], "use a disposable registry that publishes fixture cards"

        def remove_runtime_copies():
            for path in replay_paths:
                if path.is_file():
                    definition = json.loads(path.read_text(encoding="utf-8"))
                    assert definition["id"] == scenario["workflow"]["id"]
                    path.unlink()
            assert not any(path.exists() for path in replay_paths)

        cleanup.callback(remove_runtime_copies)
        init_timeout = 15 * len(declared) + 15
        try:
            initialized = response_json(demo.post(f"{path}/init", timeout=init_timeout))
            assert initialized["status"] == "ready"
            assert initialized["workflow"]["workflowId"] == scenario["workflow"]["id"]
            assert {Path(name).resolve() for name in initialized["workflow"]["written"]} == replay_paths
            for file in replay_paths:
                loaded = json.loads(file.read_text(encoding="utf-8"))
                assert loaded["id"] == scenario["workflow"]["id"]
                assert [step["name"] for step in loaded["steps"]] == [
                    step["name"] for step in scenario["workflow"]["steps"]
                ]
            assert {item["id"] for item in initialized["agents"]} == declared
            pids = await _ready(demo, path, declared)
            repeated = response_json(demo.post(f"{path}/init", timeout=init_timeout))
            assert {item["status"] for item in repeated["agents"]} == {"already-running"}
            assert await _ready(demo, path, declared) == pids

            host_path = f"{REGISTRY}/agent-cards/{quote(organization, safe='')}/{quote(host_name, safe='')}"
            cards = response_json(registry.get(host_path))["agentCards"]
            assert len(cards) == 1 and cards[0]["name"] == host_name
            caller = WorkflowEngineClient.owning(A2ATransport(
                agent_cards=cards, send_timeout_seconds=45,
                ca_certs_path=setting("E2E_DEMO_CA_CERT") or None,
            ))
            try:
                task_type = A2ATExtension.TASK_T.uri
                content = MessageContent(
                    parts=(Part(text=task),),
                    metadata={"templateUri": template_uri, task_type: task},
                    extensions=frozenset({task_type}),
                )
                reply = await caller.send_message(host_name, content)
                assert reply.is_success, reply.failure_message
                artifact_names = [artifact.name for message in reply.received_messages for artifact in message.artifacts]
                assert "workflow-execution-report" in artifact_names, f"expected workflow artifact, got {artifact_names}"
                assert any(expected in str(output) for output in reply.outputs)
            finally:
                await caller.close()
        finally:
            _stop(demo, path)
