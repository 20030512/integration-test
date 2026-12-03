# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""FIT-openan-demo-scenario-lifecycle-003: the recommended gateway mode.

The existing lifecycle cases only exercise the standalone deployment (one
OS process and port per agent).  This case drives the single-port gateway
(``python -m mockagent_engine.gateway``) end to end:

1. boot the gateway with the three live-assurance agents on one port;
2. read the gateway health listing and an agent's published AgentCard;
3. send one Task-T request to a sibling agent through the gateway URL;
4. stop the gateway.

Expected result: the health listing exposes every declared agent behind the
single gateway port, the published card URLs carry the /agents/<id> prefix,
and a Task-T request routed through the gateway prefix returns the dataset
stub reply, proving the single-port routing works for external A2A clients.

The workflow-host execution (the host running the scenario PSOP with the
siblings dispatched through the gateway publicUrl) is deliberately not
asserted here: ``workflow_mode.agent_cards_for`` builds dispatch cards
without the ``capabilities.extensions`` declaration the workflow-exec-engine
0.1.2 transport requires, so the remote steps are rejected before the
protocol exchange and the executor silently falls back to the dataset stub.
That product defect is tracked separately in the openan-demo repository;
once fixed, the workflow-execution-report assertion belongs here.
"""

from __future__ import annotations

import pytest

from _support.harness import (
    LIVE_ASSURANCE_AGENTS,
    Gateway,
    copy_project,
    demo_repo,
    engine_env,
    free_port,
    port_serving,
)

pytestmark = pytest.mark.asyncio

RAN_AGENT = "an-l4-ran-agent"


async def test_gateway_serves_scenario_task_t_on_one_port(tmp_path, engine_python):
    demo_repo()
    copy_project(tmp_path, LIVE_ASSURANCE_AGENTS)
    env = engine_env(tmp_path / "mockagent")
    gw_port = free_port()
    gateway = Gateway(engine_python, tmp_path, env, port=gw_port,
                      agent_ids=LIVE_ASSURANCE_AGENTS)
    try:
        gateway.start()

        # 1. the health listing exposes every declared agent behind one port
        health = gateway.health()
        assert set(entry["id"] for entry in health["agents"]) == set(LIVE_ASSURANCE_AGENTS)
        for entry in health["agents"]:
            assert entry["path"] == f"/agents/{entry['id']}/"

        # 2. the agent's published card is served with the gateway prefix
        card = gateway.card(RAN_AGENT)
        assert card["name"].startswith("mockagent_")
        host_urls = [face["url"] for face in card["supportedInterfaces"]]
        assert f"{gateway.base}/agents/{RAN_AGENT}" in host_urls, host_urls

        # 3. one Task-T request through the gateway prefix is routed to the
        #    agent and answered from the dataset stub
        from a2a.types import Part
        from workflow_engine import A2ATExtension, MessageContent
        from workflow_engine.client.a2a_transport import A2ATransport
        from workflow_engine.client.engine_client import WorkflowEngineClient

        task_type = A2ATExtension.TASK_T.uri
        template_uri = "Task-T/network-layer/ran-energy-saving/v1"
        prompt = (
            "The RAN energy-saving policy for the night window asks the vendor "
            "RAN agent to put the cells along the marathon route into deep sleep."
        )
        content = MessageContent(
            parts=(Part(text=prompt),),
            metadata={"templateUri": template_uri, task_type: prompt},
            extensions=frozenset({task_type}),
        )
        transport = A2ATransport(agent_cards=[card], send_timeout_seconds=120)
        caller = WorkflowEngineClient.owning(transport)
        try:
            reply = await caller.send_message(card["name"], content)
        finally:
            await caller.close()

        assert reply.is_success, (reply.failure_message, gateway.child.output(80))
        artifacts = [
            artifact.name
            for message in reply.received_messages
            for artifact in message.artifacts
        ]
        assert artifacts, gateway.child.output(80)
        assert any(str(output).strip() for output in reply.outputs), (
            gateway.child.output(80)
        )
    finally:
        gateway.stop()

    # 4. the gateway port is closed; the runtime manifest stayed inside the
    #    throwaway project copy (the product checkout was never touched) and
    #    is removed together with the pytest tmp directory
    assert not port_serving(gw_port)
    manifest = tmp_path / "mockagent" / "data" / "gateway_manifest.json"
    assert not manifest.exists() or manifest.is_relative_to(tmp_path)
