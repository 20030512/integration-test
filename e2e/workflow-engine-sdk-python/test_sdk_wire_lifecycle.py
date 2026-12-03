"""Workflow dispatch, state synchronization and callbacks over real Task-T."""

import asyncio
from contextlib import aclosing

import pytest
from workflow_engine import A2ATransport, TaskStatus, WorkflowEngineClient, execute_psop

from _support import psop
from _support.callbacks import RecordingControlPoint
from _support.marks import case
from framework.wire_agents import TaskPeer, serve_peers, task_t_content


class TaskControl(RecordingControlPoint):
    async def on_task(self, request):
        await super().on_task(request)
        return task_t_content(request.instruction)


def workflow_for(peer):
    payload = psop.remote_two_step_psop(peer.name)
    payload["steps"][0]["next"][0]["step"] = "aggregate"
    payload["steps"][1]["name"] = "aggregate"
    return payload


async def run(workflow, agents, control=None, *, on_event=None, intent="", client=None):
    results = []

    async def on_finish(result, events):
        results.append((result, list(events)))

    async with aclosing(execute_psop(
        workflow, agents, control or TaskControl(), engine_client=client,
        runtime_intent=intent, on_finish=on_finish, on_event=on_event,
        send_timeout_seconds=8,
    )) as stream:
        events = [event async for event in stream]
    return events, results


@case("FIT-workflow-engine-sdk-state-sync-001", priority="P0", execution="smoke", components="mockagent")
async def test_successful_run_emits_monotonic_engine_events():
    """FIT-workflow-engine-sdk-state-sync-001: Emit ordered state events during a successful run."""
    worker = TaskPeer("mockagent_an-l4-ran-agent")
    workflow = workflow_for(worker)
    async with serve_peers(worker) as agents:
        events, results = await run(workflow, agents)

    assert events[0]["type"] == "start"
    assert events[0]["data"]["workflow"] == workflow["name"] and events[0]["data"]["steps"] == 2
    assert [event["type"] for event in events][-3:] == ["workflow_complete", "complete", "close"]
    assert len(results) == len(worker.requests) == 1
    assert [event["data"]["success"] for event in events if event["type"] == "workflow_complete"] == [True]
    execution_id = events[0]["data"]["execution_id"]
    local = ["step_start", "task_request", "task_status_changed", "task_response", "step_complete"]
    remote = local[:2] + ["agent_request", "agent_response"] + local[2:]
    for step, sequence in (("diagnose", remote), ("aggregate", local)):
        projected = [event["type"] for event in events
                     if event["data"].get("step") == step and event["type"] in sequence]
        # Transport events may only identify the agent. The fixture has one remote step.
        if step == "diagnose" and "agent_request" not in projected:
            projected = [event["type"] for event in events
                         if event["type"] in sequence and (
                             event["data"].get("step") == step or event["type"] in {"agent_request", "agent_response"}
                         )]
        assert projected == sequence
    types = set(local) | {"route_decision", "workflow_complete", "error"}
    assert {event["data"]["execution_id"] for event in events if event["type"] in types} == {execution_id}
    assert set(events[-2]["data"]["step_outputs"]) == {"diagnose", "aggregate"}
    assert len(events[-2]["data"]["history"]) == 2


@case("FIT-workflow-engine-sdk-result-callback-001", priority="P0", execution="smoke", components="mockagent")
async def test_finish_hook_receives_result_and_unfiltered_snapshot():
    """FIT-workflow-engine-sdk-result-callback-001: Hand the final workflow result back once."""
    worker = TaskPeer("mockagent_an-l4-ran-agent")
    workflow = workflow_for(worker)
    async with serve_peers(worker) as agents:
        events, results = await run(workflow, agents)
    assert len(results) == 1 and events[-1]["type"] == "close"
    result, snapshot = results[0]
    assert result.success and result.error is None
    assert len(result.history) == 2 and set(result.step_outputs) == {"diagnose", "aggregate"}
    remote, _ = result.history
    task = workflow["steps"][0]["subtasks"][0]
    assert (remote["step"], remote["agent"], remote["task"], remote["status"]) == (
        "diagnose", worker.name, task["description"], "success",
    )
    assert remote["task_id"] and remote["outputs"]
    assert remote["error"] == remote["error_code"] == ""
    assert snapshot[-1]["type"] == "complete"
    serialized_outputs = {
        step: {task_name: list(values) for task_name, values in outputs.items()}
        for step, outputs in result.step_outputs.items()
    }
    assert snapshot[-1]["data"]["step_outputs"] == serialized_outputs
    assert len(snapshot[-1]["data"]["history"]) == len(result.history)


@case("FIT-workflow-engine-sdk-result-callback-004", priority="P2", execution="full", components="mockagent")
async def test_stream_transformer_keeps_engine_snapshot_and_contains_errors():
    """FIT-workflow-engine-sdk-result-callback-004: Reshape SDK events for the application stream."""
    worker = TaskPeer("mockagent_an-l4-ran-agent")
    workflow = workflow_for(worker)

    def transform(event):
        match event["type"]:
            case "agent_request" | "agent_response":
                return None
            case "task_response":
                return [{"type": kind, "step": event["data"]["step"]} for kind in ("result", "metrics")]
            case "workflow_complete":
                return [event, {"type": "psop_update", "data": {"updated": True}}]
            case _:
                return event

    def raises_on_response(event):
        if event["type"] == "agent_response":
            raise ValueError("fixture transformer failure")
        return event

    async with serve_peers(worker) as agents:
        events, results = await run(workflow, agents, on_event=transform)
        failed_transform, baseline = await run(workflow, agents, on_event=raises_on_response)
    assert events[0]["type"] == failed_transform[0]["type"] == "start"
    assert events[-1]["type"] == failed_transform[-1]["type"] == "close"
    result, snapshot = results[0]
    assert result.success
    assert {"agent_request", "agent_response"} <= {event["type"] for event in snapshot}
    expected = []
    for event in snapshot:
        converted = transform(event)
        if isinstance(converted, list):
            expected.extend(converted)
        elif converted is not None:
            expected.append(converted)
    assert events[:-1] == expected
    assert [event for event in events if event["type"] == "psop_update"] == [
        {"type": "psop_update", "data": {"updated": True}},
    ]
    assert failed_transform[:-1] == baseline[0][1]


@case("FIT-workflow-engine-sdk-task-dispatch-003", priority="P1", execution="full", components="mockagent")
async def test_same_step_agents_receive_tasks_before_any_replies():
    """FIT-workflow-engine-sdk-task-dispatch-003: Dispatch same-step subtasks concurrently."""
    barrier = asyncio.Barrier(2)
    trace = []

    async def rendezvous(name):
        trace.append(("arrived", name))
        await asyncio.wait_for(barrier.wait(), timeout=5)
        trace.append(("released", name))

    workers = [TaskPeer(name, before_reply=rendezvous) for name in ("fit-ran", "fit-assurance")]
    workflow = psop.two_subtask_step_psop(workers[0].name, "analysis-eval", workers[1].name, "analysis-eval")
    workflow["steps"] = workflow["steps"][:1]
    workflow["steps"][0]["next"] = [{"step": "endNode"}]
    assert not trace and barrier.n_waiting == 0
    async with serve_peers(*workers) as agents:
        _, results = await run(workflow, agents)
    result = results[0][0]
    assert result.success and result.error is None
    assert [state for state, _ in trace] == ["arrived", "arrived", "released", "released"]
    assert len(result.history) == 2
    assert {item["agent"] for item in result.history} == {worker.name for worker in workers}
    assert len(result.step_outputs[workflow["steps"][0]["name"]]) == 2 and barrier.n_waiting == 0


@case("FIT-workflow-engine-sdk-result-callback-002", priority="P1", execution="full", components="mockagent")
@pytest.mark.parametrize("with_artifact", [True, False], ids=["artifact", "message"])
async def test_downstream_callback_preserves_upstream_protocol_metadata(with_artifact):
    """FIT-workflow-engine-sdk-result-callback-002: Deliver ordered upstream outputs and metadata."""
    worker = TaskPeer("fit-collect", artifact=with_artifact)
    next_agent = TaskPeer("fit-analyze")
    workflow = psop.remote_two_step_psop(worker.name, "analysis-eval")
    collect, analyze = workflow["steps"]
    collect["name"] = "collect"
    collect["next"][0]["step"] = "analyze"
    analyze["name"] = "analyze"
    analyze["type"] = "AllSuccess"
    analyze["subtasks"][0].update(agent=next_agent.name, skill="analysis-eval")
    control = TaskControl()
    runtime_intent = "Explain the changed transport path"
    async with serve_peers(worker, next_agent) as agents:
        _, results = await run(workflow, agents, control, intent=runtime_intent)

    assert results[0][0].success
    assert len(control.task_requests) == 2
    workflow_input = control.task_requests[1].workflow_input
    assert workflow_input.runtime_intent == runtime_intent
    upstream, = workflow_input.upstream_results
    assert upstream.step_name == "collect"
    task, = upstream.task_results
    assert task.agent_name == worker.name and task.skill == "analysis-eval"
    assert task.task_id and task.task_description == collect["subtasks"][0]["description"]
    assert task.status == TaskStatus.SUCCESS and not task.error and not task.error_code
    response, = task.received_messages
    assert response.message.metadata["message_scope"] == worker.name
    assert response.task_metadata["task_scope"] == worker.name
    if with_artifact:
        assert task.outputs == (f"{worker.name} artifact", "second part")
        artifact, = response.artifacts
        assert artifact.artifact_id.endswith("-artifact") and artifact.name == "fixture-reply"
        assert artifact.metadata["artifact_scope"] == worker.name
    else:
        assert not response.artifacts
        assert task.outputs == (f"{worker.name} message", "second message part")


@case("FIT-workflow-engine-sdk-state-sync-006", priority="P1", execution="full", components="mockagent")
async def test_concurrent_stream_rejects_client_reuse_without_dispatch():
    """FIT-workflow-engine-sdk-state-sync-006: Reject a second run on an active client."""
    arrived, release = asyncio.Event(), asyncio.Event()

    async def hold(_agent):
        arrived.set()
        await asyncio.wait_for(release.wait(), timeout=8)

    worker = TaskPeer("fit-held", before_reply=hold)
    workflow = psop.one_remote_step_psop(worker.name, "analysis-eval")
    async with serve_peers(worker) as agents:
        transport = A2ATransport(agents, send_timeout_seconds=8)
        client = WorkflowEngineClient.owning(transport)
        first_events = []
        try:
            async with aclosing(execute_psop(workflow, [], TaskControl(), engine_client=client)) as stream:
                while len(first_events) < 4:
                    first_events.append(await anext(stream))
                assert [event["type"] for event in first_events] == [
                    "start", "step_start", "task_request", "agent_request",
                ]
                await asyncio.wait_for(arrived.wait(), timeout=5)
                first_id = first_events[0]["data"]["execution_id"]
                rejected, _ = await run(workflow, [], intent="rejected run", client=client)
                assert [event["type"] for event in rejected] == ["start", "error", "close"]
                assert f"WorkflowEngineClient is already bound to execution {first_id}" in rejected[1]["data"]["error"]
                assert len(worker.requests) == 1
                release.set()
                first_events.extend([event async for event in stream])

            assert first_events[-2]["type"] == "complete"
            history, = first_events[-2]["data"]["history"]
            assert history["agent"] == worker.name and history["status"] == "success"
            assert {item["data"]["execution_id"] for item in first_events
                    if item["type"] == "task_response"} == {first_id}
            _, third = await run(workflow, [], client=client)
            assert third[0][0].success and len(worker.requests) == 2
        finally:
            release.set()
            await client.close()


@case("FIT-workflow-engine-sdk-state-sync-008", priority="P1", execution="full", components="mockagent")
async def test_refreshed_agent_cards_move_real_task_traffic_to_new_endpoint():
    """FIT-workflow-engine-sdk-state-sync-008: Refresh a live transport without retaining the replaced or removed endpoints."""
    from a2a.types import AgentCard
    from google.protobuf.json_format import ParseDict

    original = TaskPeer("fit-refresh-ran")
    new_endpoint = TaskPeer(original.name)
    removed = TaskPeer("fit-refresh-removed")
    remote = psop.one_remote_step_psop(original.name, "analysis-eval")
    removed_workflow = psop.one_remote_step_psop(removed.name, "analysis-eval")
    async with serve_peers(original, removed) as initial, serve_peers(new_endpoint) as replacement:
        transport = A2ATransport(initial, send_timeout_seconds=8)
        client = WorkflowEngineClient.owning(transport)
        try:
            _, results = await run(remote, [], client=client)
            assert results[0][0].success
            assert [len(peer.requests) for peer in (original, new_endpoint, removed)] == [1, 0, 0]
            first = transport.client_for(original.name)
            assert transport.get_card(original.name).supported_interfaces[0].url == initial[0]["supportedInterfaces"][0]["url"]
            transport.update_agent_cards(replacement)
            assert set(transport.agent_names) == {original.name}
            assert transport.get_card(removed.name) is None
            second = transport.client_for(original.name)
            assert second is not first
            _, results = await run(remote, [], client=client)
            assert results[0][0].success
            assert [len(peer.requests) for peer in (original, new_endpoint, removed)] == [1, 1, 0]

            _, rejected = await run(removed_workflow, [], client=client)
            failed = rejected[0][0]
            assert not failed.success
            failure, = failed.history
            assert failure["error_code"] == "workflow.execution_failed"
            assert failure["error"] == f"Agent not found: {removed.name}"
            with pytest.raises(RuntimeError, match=f"Agent not found: {removed.name}"):
                transport.client_for(removed.name)
            with pytest.raises(ValueError, match=f"Duplicate AgentCard name: {original.name}"):
                transport.update_agent_cards(replacement * 2)
            bad = {key: value for key, value in replacement[0].items() if key != "supportedInterfaces"}
            with pytest.raises(ValueError, match=f"AgentCard supported_interfaces are required: {original.name}"):
                transport.update_agent_cards([ParseDict(bad, AgentCard())])
            assert transport.client_for(original.name) is second
            assert set(transport.agent_names) == {original.name}
            _, recovered = await run(remote, [], client=client)
            assert recovered[0][0].success and len(new_endpoint.requests) == 2
            assert len(original.requests) == 1 and not removed.requests
        finally:
            await client.close()


@case("FIT-workflow-engine-sdk-task-dispatch-004", priority="P1", execution="full",
      components="registry-center,mockagent", environment="with-workload-cluster")
async def test_sdk_loads_and_uses_the_published_task_t_endpoint():
    """FIT-workflow-engine-sdk-task-dispatch-004: Discover a published AgentCard and dispatch using its HTTP+JSON interface."""
    from contextlib import ExitStack
    from workflow_engine import RegistryClient
    from framework.live import REGISTRY, fixture_id, registry_client, required, response_json, setting
    from framework.registry_fixtures import _change, _remove, _resource

    worker = TaskPeer(fixture_id("fit-sdk-agent"))
    auth = required("REGISTRY_ACCESS_TOKEN")
    url = required("REGISTRY_CENTER_URL")
    organization, other_org = fixture_id("fit-sdk-org"), fixture_id("fit-sdk-other")
    cards_url = f"{REGISTRY}/agent-cards"
    loader = RegistryClient(url, access_token=auth, ca_certs_path=setting("REGISTRY_CA_CERT") or None,
                            ssl_verify=setting("REGISTRY_VERIFY_TLS", "true").lower() != "false")
    async with serve_peers(worker) as peers:
        with registry_client(auth) as registry, ExitStack() as clean:
            added = []
            for provider in (organization, other_org):
                added.append(peers[0] | {"provider": {"organization": provider, "url": "https://example.invalid"},
                                        "skills": [peers[0]["skills"][0] | {"tags": ["test"]}]})
            added.extend(added[0] | {"name": fixture_id("fit-sdk-catalog")} for _ in range(20))
            for item in added:
                path = _resource(REGISTRY, item)
                result = registry.post(cards_url, json={"agentCards": [item]})
                if result.status_code == 201:
                    clean.callback(_remove, registry, path)
                response_json(result, 201)
                if not response_json(registry.get(path))["agentCards"]:
                    _change(registry, path, "publish", "Python SDK query fixture")

            all_cards = await loader.fetch_agent_cards()
            fixtures = [card for card in all_cards if card.provider.organization in (organization, other_org)]
            assert len(fixtures) == len(added) and len(fixtures) >= 21
            assert all(card.name and card.HasField("capabilities") and card.supported_interfaces for card in fixtures)
            qualified = await loader.fetch_agent_card(worker.name, organization)
            assert qualified is not None and qualified.name == worker.name
            assert qualified.provider.organization == organization
            with pytest.raises(ValueError, match="Multiple AgentCards matched"):
                await loader.fetch_agent_card(worker.name)
            assert qualified.supported_interfaces[0].protocol_binding == "HTTP+JSON"
            assert qualified.supported_interfaces[0].url == peers[0]["supportedInterfaces"][0]["url"]
            events, results = await run(psop.one_remote_step_psop(worker.name, "analysis-eval"), [qualified])
            reply, = results[0][0].history
            assert results[0][0].success and reply["agent"] == worker.name
            assert reply["status"] == "success" and len(worker.requests) == 1
            assert any(event["type"] == "agent_request" for event in events)
            assert await loader.fetch_agent_cards() == all_cards
        assert not any(card.provider.organization in (organization, other_org) for card in await loader.fetch_agent_cards())
