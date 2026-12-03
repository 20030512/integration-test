# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""FIT task-dispatch cases.

Source case table: ``docs/plans/26-winter/testcases-workflow-engine-sdk.csv``
Cases 001 and 002 use the configured AgentCards and remote Task-T interfaces.
Cases 005, 006 and 008 exercise the SDK dispatch failure paths locally.
"""

from __future__ import annotations

import asyncio
import json
import time

import httpx
import pytest
from _support import cards, psop
from _support.callbacks import RecordingControlPoint
from _support.marks import case
from workflow_engine import (
    A2ATransport,
    ControlPoint,
    MessageContent,
    Workflow,
    WorkflowEngineClient,
    WorkflowExecutor,
    execute_psop,
)

pytestmark = pytest.mark.feature("workflow-engine-sdk")

RAN_AGENT = "mockagent_an-l4-ran-agent"
ASSURANCE_AGENT = "mockagent_an-l4-service-assurance-agent"
TASK_T_REQUIRED = (
    "https://projects.tmforum.org/a2aproject/telecommunication/extensions/Task-T/v1"
)


def _card(name: str, url: str, *, required_task_t: bool = False,
          declare_task_t: bool = True) -> dict:
    """A minimal AgentCard dict with optional A2A-T extension declarations."""
    extensions = []
    if declare_task_t:
        extension = {"uri": TASK_T_REQUIRED, "description": "Task-T structured prompts"}
        if required_task_t:
            extension["required"] = True
        extensions.append(extension)
    return {
        "name": name,
        "description": "FIT AgentCard",
        "version": "1.0.0",
        "capabilities": {"streaming": False, "extensions": extensions},
        "supportedInterfaces": [{
            "protocolBinding": "HTTP+JSON", "protocolVersion": "1.0.0", "url": url,
        }],
        "skills": [{"id": "analysis-eval", "name": "Analysis and Evaluation",
                    "description": "FIT skill"}],
    }


class TaskTControlPoint(RecordingControlPoint):
    """Builds a deterministic A2A-T Task-T payload for every remote step."""

    async def on_task(self, request) -> MessageContent:
        self.order.append(request.step_name)
        self.task_requests.append(request)
        return cards.task_t_content(request.instruction or "fit prompt")


@case("FIT-workflow-engine-sdk-task-dispatch-005", priority="P2", execution="full",
      components="mockagent")
async def test_task_dispatch_005_absent_agent_fails_without_protocol_traffic(psop_dir) -> None:
    """FIT-workflow-engine-sdk-task-dispatch-005: Fail dispatch when the target AgentCard is absent"""
    fixture = psop.write_psop(psop_dir, "one-step.json",
                              psop.remote_two_step_psop("mockagent_not_registered"))
    wire = []

    async def capture(request):
        wire.append(request.url)

    control = TaskTControlPoint()
    async with httpx.AsyncClient(trust_env=False, event_hooks={"request": [capture]}) as http:
        transport = A2ATransport(
            agent_cards=[_card(RAN_AGENT, "http://127.0.0.1:1")], httpx_client=http,
            send_timeout_seconds=5,
        )
        try:
            stream = [event async for event in execute_psop(
                Workflow.from_dict(json.loads(fixture.read_text(encoding="utf-8"))),
                [], control, engine_client=WorkflowEngineClient.owning(transport),
            )]
        finally:
            await transport.close()
    complete = [event for event in stream if event["type"] in {"complete", "error"}][-1]

    # result 1: a failed outcome, no exception out of the run
    assert complete["type"] == "error"
    assert complete["data"]["error"]

    # result 2: the failure projection names the missing agent
    diagnose = next(entry for entry in complete["data"]["history"])
    assert diagnose["status"] == "failed"
    assert diagnose["error_code"] == "workflow.execution_failed"
    assert diagnose["error"] == "Agent not found: mockagent_not_registered"

    # result 3: zero HTTP requests to agents.
    assert not wire

    # result 4: the downstream step never ran
    assert set(complete["data"]["step_outputs"]) == {"diagnose"}
    assert control.order == ["diagnose"]

    # result 5: cleanup
    fixture.unlink()
    assert not fixture.exists()


class ShortCallbackClient(WorkflowEngineClient):
    """Bounds the callback wait so the timeout variant is deterministic and quick."""

    @property
    def callback_timeout_seconds(self) -> int:
        return 1


async def _silent_listener() -> tuple[asyncio.AbstractServer, str]:
    """A TCP endpoint that accepts the A2A connection and never answers."""

    async def handle(reader, writer):
        try:
            await asyncio.sleep(30)
        finally:
            writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    return server, f"http://127.0.0.1:{port}"


@case("FIT-workflow-engine-sdk-task-dispatch-006", priority="P0", execution="smoke",
      components="mockagent")
async def test_task_dispatch_006_remote_timeout_and_unreachable_agent_fail_stably(psop_dir) -> None:
    """FIT-workflow-engine-sdk-task-dispatch-006: Fail dispatch when the remote agent times out or is unreachable"""
    fixture = psop.write_psop(psop_dir, "two-step.json",
                              psop.remote_two_step_psop(RAN_AGENT))
    workflow = Workflow.from_dict(json.loads(fixture.read_text(encoding="utf-8")))
    server, silent_url = await _silent_listener()

    async def run_variant(url: str, client_cls):
        transport = A2ATransport(
            agent_cards=[_card(RAN_AGENT, url)],
            httpx_client=httpx.AsyncClient(trust_env=False), send_timeout_seconds=10,
        )
        control = TaskTControlPoint()
        executor = WorkflowExecutor(workflow, control, client_cls.owning(transport))
        started = time.monotonic()
        result = await asyncio.wait_for(executor.run(), timeout=10)
        return result, control, time.monotonic() - started

    try:
        # result 1: the timeout variant returns quickly with a failed step
        timeout_result, timeout_control, elapsed = await run_variant(
            silent_url, ShortCallbackClient)
        assert elapsed < 10
        timeout_entry = timeout_result.history[0]
        assert timeout_entry["status"] == "failed"

        # result 2: the stable timeout projection (workflow.cancelled, not workflow.timeout)
        assert timeout_entry["error"]
        assert timeout_entry["error_code"] == "workflow.cancelled"
        repeat_result, _, _ = await run_variant(silent_url, ShortCallbackClient)
        assert repeat_result.history[0]["error_code"] == "workflow.cancelled"
    finally:
        server.close()
        await server.wait_closed()

    # result 3: the unreachable projection
    unreachable_result, unreachable_control, _ = await run_variant(
        "http://127.0.0.1:1", WorkflowEngineClient)
    unreachable_entry = unreachable_result.history[0]
    assert unreachable_entry["error_code"] == "workflow.execution_failed"
    assert unreachable_entry["error"] == "All connection attempts failed"
    repeat_unreachable, _, _ = await run_variant("http://127.0.0.1:1", WorkflowEngineClient)
    assert repeat_unreachable.history[0]["error_code"] == "workflow.execution_failed"
    assert repeat_unreachable.history[0]["error"] == "All connection attempts failed"

    # result 4: the dependent step never ran in either variant
    for result, control in ((timeout_result, timeout_control),
                            (unreachable_result, unreachable_control)):
        assert set(result.step_outputs) == {"diagnose"}
        assert control.order == ["diagnose"]

    # result 5: cleanup
    fixture.unlink()
    assert not fixture.exists()


@case("FIT-workflow-engine-sdk-task-dispatch-008", priority="P0", execution="smoke",
      components="mockagent", case_type="Protocol Test")
async def test_task_dispatch_008_extension_gate_rejects_before_protocol_exchange(psop_dir) -> None:
    """FIT-workflow-engine-sdk-task-dispatch-008: Reject a dispatch whose required A2A-T extension is missing or undeclared"""
    fixture = psop.write_psop(psop_dir, "one-step.json",
                              psop.one_remote_step_psop(RAN_AGENT,
                                                        "Analysis and Evaluation"))
    workflow = Workflow.from_dict(json.loads(fixture.read_text(encoding="utf-8")))

    class PlainTextControl(TaskTControlPoint):
        async def on_task(self, request) -> MessageContent:
            self.order.append(request.step_name)
            self.task_requests.append(request)
            return MessageContent.text(request.instruction)

    wire = []

    async def capture(request):
        wire.append(request.url)

    async def run(card: dict, control: ControlPoint):
        async with httpx.AsyncClient(trust_env=False, event_hooks={"request": [capture]}) as http:
            transport = A2ATransport(agent_cards=[card], httpx_client=http, send_timeout_seconds=5)
            try:
                stream = [event async for event in execute_psop(
                    workflow, [], control, engine_client=WorkflowEngineClient.owning(transport),
                )]
            finally:
                await transport.close()
        return [event for event in stream if event["type"] in {"complete", "error"}][-1]

    # result 1: the missing-required-extension variant fails
    required_card = _card(RAN_AGENT, "http://127.0.0.1:1", required_task_t=True)
    payload = await run(required_card, PlainTextControl())
    assert payload["type"] == "error"

    # result 2: the rejection names the required extension
    entry = payload["data"]["history"][0]
    assert entry["error_code"] == "workflow.execution_failed"
    assert entry["error"] == f"Required extension not activated: {TASK_T_REQUIRED}"

    # result 3: activating an undeclared extension is rejected too
    plain_card = _card(RAN_AGENT, "http://127.0.0.1:1", declare_task_t=False)
    payload = await run(plain_card, TaskTControlPoint())
    entry = payload["data"]["history"][0]
    assert entry["error_code"] == "workflow.execution_failed"
    assert entry["error"] == f"Extension not declared by AgentCard: {TASK_T_REQUIRED}"

    # result 4: neither variant attempted a protocol request.
    assert not wire

    # result 5: cleanup
    fixture.unlink()
    assert not fixture.exists()


def _network_psop(agents, *, aggregate=False):
    steps = [{
        "name": "diagnose",
        "subtasks": [
            {"agent": name, "skill": skill, "description": "analyze current conditions"}
            for name, skill in agents
        ],
        "next": [{"step": "aggregate" if aggregate else "endNode", "condition": ""}],
    }]
    if aggregate:
        steps.append({
            "name": "aggregate", "type": "SelfLoop",
            "subtasks": [{"agent": "e2e-host", "skill": "aggregate", "description": "aggregate replies"}],
            "next": [{"step": "endNode", "condition": ""}],
        })
    return {"id": "fit-network-dispatch", "name": "FIT network dispatch", "steps": steps}


async def _dispatch_live(psop_dir, agents, *, aggregate=False):
    seed = cards.load_seed_cards()
    by_name = {card["name"]: card for card in seed}
    urls = {name: cards.interface_url(by_name[name]) for name, _ in agents}
    assert all(urls.values()), "selected AgentCards require an HTTP+JSON interface"
    workflow_dict = _network_psop(agents, aggregate=aggregate)
    fixture = psop.write_psop(psop_dir, "dispatch.json", workflow_dict)
    workflow = Workflow.from_dict(json.loads(fixture.read_text(encoding="utf-8")))
    wire = []

    async def capture(request):
        if request.method == "POST":
            wire.append((str(request.url), request.headers.get("A2A-Extensions", "")))

    control = TaskTControlPoint()
    finished = []

    async def save_result(result, _events):
        finished.append(result)

    try:
        async with httpx.AsyncClient(trust_env=False, event_hooks={"request": [capture]}) as http:
            transport = A2ATransport(seed, httpx_client=http, send_timeout_seconds=30)
            try:
                assert set(transport.agent_names) == set(by_name)
                assert all(transport.get_card(name).supported_interfaces for name, _ in agents)
                events = [event async for event in execute_psop(
                    workflow, [], control, engine_client=WorkflowEngineClient.owning(transport),
                    on_finish=save_result,
                )]
            finally:
                await transport.close()
        assert len(finished) == 1
        assert finished[0].success, finished[0].error
        requests = [event["data"] for event in events if event["type"] == "agent_request"]
        assert sorted(event["agent"] for event in requests) == sorted(urls)
        for name, url in urls.items():
            assert any(actual.startswith(url) and TASK_T_REQUIRED in extensions.split(",")
                       for actual, extensions in wire), f"{name} never received Task-T at its advertised endpoint"
        return finished[0], requests, control.task_requests
    finally:
        fixture.unlink(missing_ok=True)


@case("FIT-workflow-engine-sdk-task-dispatch-001", priority="P0", execution="smoke", components="mockagent")
async def test_task_dispatch_001_reaches_agent_over_task_t(psop_dir):
    """FIT-workflow-engine-sdk-task-dispatch-001: Dispatch a Task-T request to an AgentCard agent."""
    skill = "Analysis and Evaluation"
    result, requests, callbacks = await _dispatch_live(psop_dir, [(RAN_AGENT, skill)])
    assert len(result.history) == 1
    history = result.history[0]
    assert history["agent"] == RAN_AGENT and history["status"] == "success"
    assert len(callbacks) == 1 and callbacks[0].skill == skill
    assert history['outputs'] and not history.get('error') and not history.get('error_code')
    content = requests[0]["content"]
    assert TASK_T_REQUIRED in content["extensions"] and content["metadata"][TASK_T_REQUIRED].strip()


@case("FIT-workflow-engine-sdk-task-dispatch-002", priority="P1", execution="full", components="mockagent")
async def test_task_dispatch_002_preserves_agent_skill_and_outputs(psop_dir):
    """FIT-workflow-engine-sdk-task-dispatch-002: Route each subtask to the PSOP agent and skill."""
    agents = [(RAN_AGENT, "Analysis and Evaluation"),
              (ASSURANCE_AGENT, "Service Assurance Root Cause Analysis")]
    result, _, requests = await _dispatch_live(psop_dir, agents, aggregate=True)
    assert len(requests) == 2 and {(r.agent_name, r.skill) for r in requests} == set(agents)
    description = "analyze current conditions"
    assert all(r.instruction == description and r.input.text == description for r in requests)
    outputs = result.step_outputs["diagnose"]
    assert set(outputs) == {f"{description} [{name}#{index}]" for index, (name, _) in enumerate(agents)}
    assert all(outputs[key] for key in outputs)
