# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""FIT state-synchronisation and lifecycle cases.

Source case table: ``docs/plans/26-winter/testcases-workflow-engine-sdk.csv``
Covered case IDs: FIT-workflow-engine-sdk-state-sync-001 ... -008

``-002``/``-003``/``-005`` run locally (in-process client binding, on_finish hook
and AgentCard map refresh). ``-001``/``-004``/``-006``/``-007``/``-008`` need the
mockagent fleet and/or the orchestration-center observation path and are
deferred with the reason recorded on each test.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Mapping

import httpx
import pytest
from _support import cards, psop
from _support.callbacks import (
    FailingDispatchStub,
    RecordingControlPoint,
)
from _support.marks import case
from workflow_engine import (
    A2ATransport,
    StubWorkflowEngineClient,
    TaskResult,
    Workflow,
    WorkflowExecutor,
    execute_psop,
)

pytestmark = pytest.mark.feature("workflow-engine-sdk")


@case("FIT-workflow-engine-sdk-state-sync-002", priority="P1", execution="full",
      case_type="Exception Test")
async def test_state_sync_002_one_client_binds_one_execution() -> None:
    """FIT-workflow-engine-sdk-state-sync-002: Bind one client to one execution and reject reuse"""
    workflow = Workflow.from_dict(psop.one_remote_step_psop("agentA"))
    stub = FailingDispatchStub()
    stub.gate("agentA")

    first_executor = WorkflowExecutor(workflow, RecordingControlPoint(), stub)
    first_run = asyncio.create_task(first_executor.run())
    await asyncio.wait_for(stub.entered("agentA").wait(), timeout=5)

    # result 1 (precondition): the first execution holds the client binding
    assert stub._active_execution_id == first_executor.execution_id

    # result 2: a concurrent bind on the same client is rejected, the first run is unaffected
    second_executor = WorkflowExecutor(
        Workflow.from_dict(psop.one_remote_step_psop("agentB")),
        RecordingControlPoint(), stub,
    )
    with pytest.raises(RuntimeError, match="is already bound to"):
        await second_executor.run()

    stub.gate("agentA").set()
    first_result = await asyncio.wait_for(first_run, timeout=10)

    # result 1: the first run succeeds and releases the binding
    assert first_result.success is True
    assert stub._active_execution_id is None
    stub.begin_execution("probe-execution", RecordingControlPoint(), None)
    stub.end_execution("probe-execution")

    # result 3: an executor is single-use and does not dispatch again
    dispatched_before = len(stub.sent)
    with pytest.raises(RuntimeError, match="single-use"):
        await first_executor.run()
    assert len(stub.sent) == dispatched_before

    # result 4: a fresh executor binds the released client and succeeds
    fresh_executor = WorkflowExecutor(
        Workflow.from_dict(psop.one_remote_step_psop("agentC")),
        RecordingControlPoint(), stub,
    )
    fresh_result = await fresh_executor.run()
    assert fresh_result.success is True

    # result 5: cleanup
    await stub.close()
    assert stub._active_execution_id is None
    assert first_executor.execution_id != fresh_executor.execution_id


@case("FIT-workflow-engine-sdk-state-sync-003", priority="P1", execution="full")
async def test_state_sync_003_on_finish_persists_final_state(case_dir) -> None:
    """FIT-workflow-engine-sdk-state-sync-003: Persist final workflow state through on_finish"""
    persisted = case_dir / "finished.json"
    captured: list = []

    def jsonable(value):
        """Make the SDK's immutable snapshots JSON-serializable."""
        if isinstance(value, Mapping):
            return {str(key): jsonable(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [jsonable(item) for item in value]
        return value

    async def on_finish(result, collected):
        captured.append((result, list(collected)))
        persisted.write_text(json.dumps({
            "success": result.success,
            "error": result.error,
            "history": jsonable(result.history),
            "step_outputs": jsonable(result.step_outputs),
        }, ensure_ascii=False), encoding="utf-8")

    # result 1: the successful run ends with complete then close, on_finish once
    events = [event async for event in execute_psop(
        psop.self_loop_chain_psop(), [], RecordingControlPoint(),
        engine_client=StubWorkflowEngineClient(), on_finish=on_finish,
    )]
    assert [event["type"] for event in events][-2:] == ["complete", "close"]
    assert len(captured) == 1

    # result 2: the hook receives the result and a snapshot ending with "complete"
    _result, snapshot = captured[0]
    assert snapshot[-1]["type"] == "complete"
    assert "close" not in [event["type"] for event in snapshot]

    # result 3: the persisted payload is the ExecutionResult contract
    stored = json.loads(persisted.read_text(encoding="utf-8"))
    assert stored["success"] is True
    assert len(stored["history"]) == 3
    assert set(stored["step_outputs"]) == {"step1", "step2", "step3"}

    # result 4: the failing variant still fires the hook, and a raising hook keeps "close"
    failing: list = []

    class Failing(RecordingControlPoint):
        async def on_self_task(self, request) -> TaskResult:
            raise RuntimeError("local step exploded")

    async def capture(result, collected):
        failing.append((result, list(collected)))

    failing_events = [event async for event in execute_psop(
        psop.failing_self_loop_psop(), [], Failing(),
        engine_client=StubWorkflowEngineClient(), on_finish=capture,
    )]
    assert len(failing) == 1
    assert failing[0][0].success is False
    assert failing[0][0].error
    assert failing[0][1][-1]["type"] == "error"
    assert failing_events[-1]["type"] == "close"

    async def raising_hook(result, collected):
        raise RuntimeError("finish boom")

    raising_events = [event async for event in execute_psop(
        psop.self_loop_chain_psop(), [], RecordingControlPoint(),
        engine_client=StubWorkflowEngineClient(), on_finish=raising_hook,
    )]
    assert [event["type"] for event in raising_events][-2:] == ["complete", "close"]

    # result 5: cleanup
    persisted.unlink()
    captured.clear()
    failing.clear()
    assert not persisted.exists()
    assert captured == [] and failing == []


@case("FIT-workflow-engine-sdk-state-sync-005", priority="P2", execution="full")
async def test_state_sync_005_refresh_bound_agent_card_map() -> None:
    """FIT-workflow-engine-sdk-state-sync-005: Refresh the bound AgentCard map during a session"""
    httpx_client = httpx.AsyncClient(trust_env=False)
    url_a = "http://127.0.0.1:9201"
    url_b = "http://127.0.0.1:9202"
    set_a = [
        cards.make_card("fit-shared", url_a),
        cards.make_card("fit-removed", url_a),
    ]
    set_b = [cards.make_card("fit-shared", url_b)]
    set_c = [cards.make_card("fit-shared", url_b), cards.make_card("fit-shared", url_b)]
    set_d = [cards.make_card("fit-shared", url_b, with_interfaces=False)]

    transport = A2ATransport(agent_cards=set_a, httpx_client=httpx_client)
    other_transport = A2ATransport(
        agent_cards=set_b, httpx_client=httpx.AsyncClient(trust_env=False))

    # result 1: set A resolves
    assert set(transport.agent_names) == {"fit-shared", "fit-removed"}
    assert transport.get_card("fit-shared").supported_interfaces[0].url == url_a
    client_before = transport.client_for("fit-shared")

    # result 2: set B replaces the map, the removed card is gone
    transport.update_agent_cards(set_b)
    assert set(transport.agent_names) == {"fit-shared"}
    assert transport.get_card("fit-removed") is None

    # result 3: the pre-update cached client is not reused, the URL follows set B
    client_after = transport.client_for("fit-shared")
    assert client_after is not client_before
    assert transport.get_card("fit-shared").supported_interfaces[0].url == url_b

    # result 4: an invalid set is rejected and the previous map survives
    with pytest.raises(ValueError, match="Duplicate AgentCard name: fit-shared"):
        transport.update_agent_cards(set_c)
    with pytest.raises(ValueError,
                       match="AgentCard supported_interfaces are required: fit-shared"):
        transport.update_agent_cards(set_d)
    assert set(transport.agent_names) == {"fit-shared"}
    assert transport.get_card("fit-shared").supported_interfaces[0].url == url_b

    # result 5: cleanup
    await transport.close()
    await other_transport.close()
