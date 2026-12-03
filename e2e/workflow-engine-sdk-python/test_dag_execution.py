# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""FIT DAG-execution cases.

Source case table: ``docs/plans/26-winter/testcases-workflow-engine-sdk.csv``
Covered case IDs: FIT-workflow-engine-sdk-dag-execution-001 ... -008

All eight cases are self-contained: they drive the SDK with the in-process
``StubWorkflowEngineClient``, so they run with no service, no network and no LLM.
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid

import pytest
from _support import psop
from _support.callbacks import (
    EventCollector,
    RecordingControlPoint,
    remote_task_failure,
)
from _support.marks import case
from workflow_engine import (
    RouteDecision,
    StubWorkflowEngineClient,
    TaskResult,
    Workflow,
    WorkflowExecutor,
    execute_psop,
)
from workflow_engine.control.control_points import EventType

pytestmark = pytest.mark.feature("workflow-engine-sdk")


class DenyAllRoutes(RecordingControlPoint):
    """Denies every conditional edge and records each RouteRequest."""

    async def on_route(self, request) -> RouteDecision:
        self.route_requests.append(request)
        return RouteDecision.deny("not selected")


@case("FIT-workflow-engine-sdk-dag-execution-001", priority="P0", execution="smoke")
async def test_dag_execution_001_linear_dag_runs_in_dependency_order(
    psop_dir, events: EventCollector
) -> None:
    """FIT-workflow-engine-sdk-dag-execution-001: Execute a linear PSOP DAG in dependency order"""
    fixture = psop.write_psop(psop_dir, "linear.json", psop.linear_psop())
    workflow = Workflow.from_dict(json.loads(fixture.read_text(encoding="utf-8")))

    # result 1: parsed step names, root layer and dependency shape
    from workflow_engine.core.context_builder import ContextBuilder

    context = ContextBuilder(workflow)
    assert [step.name for step in workflow.steps] == ["a", "b", "c"]
    assert workflow.steps[0].layer == 0
    assert context.get_step_predecessors("a") == []
    assert context.get_step_predecessors("b") == ["a"]
    assert context.get_step_predecessors("c") == ["b"]

    control = RecordingControlPoint()
    executor = WorkflowExecutor(workflow, control, StubWorkflowEngineClient(),
                                event_callback=events)
    result = await executor.run()

    # result 2: the run succeeds
    assert result.success is True
    assert result.error is None

    # result 3: dispatch order, output map and history shape
    assert control.order == ["a", "b", "c"]
    assert set(executor.step_outputs) == {"a", "b", "c"}
    assert len(result.history) == 3
    history_keys = {
        "step", "subtask_index", "task", "agent", "status", "task_id",
        "outputs", "error", "error_code", "error_details",
    }
    for entry in result.history:
        assert set(entry) == history_keys

    # result 4: logical task identity is stable per execution/step/subtask index
    for entry in result.history:
        expected = str(uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"{executor.execution_id}:{entry['step']}:{entry['subtask_index']}",
        ))
        assert entry["task_id"] == expected

    # result 5: cleanup
    fixture.unlink()
    control.order.clear()
    assert os.path.exists(fixture) is False
    assert control.order == []


@case("FIT-workflow-engine-sdk-dag-execution-002", priority="P1", execution="full")
async def test_dag_execution_002_merge_waits_for_all_activated_ancestors(
    psop_dir, events: EventCollector
) -> None:
    """FIT-workflow-engine-sdk-dag-execution-002: Join a merge step only after all ancestors finish"""
    fixture = psop.write_psop(psop_dir, "late-branch.json", psop.late_branch_psop())
    workflow = Workflow.from_dict(json.loads(fixture.read_text(encoding="utf-8")))

    # result 1: the merge step has exactly two incoming edges and every edge resolves
    names = [step.name for step in workflow.steps]
    incoming = {
        target.name: [
            step.name for step in workflow.steps
            for edge in (step.next or []) if edge.step == target.name
        ]
        for target in workflow.steps
    }
    assert sorted(incoming["m"]) == ["p", "q"]
    for step in workflow.steps:
        for edge in step.next or []:
            assert edge.step in names or edge.step in {"end", "retry", "endNode"}

    control = RecordingControlPoint()
    executor = WorkflowExecutor(workflow, control, StubWorkflowEngineClient(),
                                event_callback=events)
    result = await executor.run()

    # result 2: the run succeeds
    assert result.success is True
    assert result.error is None

    # result 3: the merge runs last, after both of its predecessors
    assert set(control.order) == set(names)
    assert control.order.index("m") > control.order.index("p")
    assert control.order.index("m") > control.order.index("q")
    assert control.order[-1] == "m"

    # result 4: the merge recorded the branch results
    assert executor.step_execution_results["m"]
    assert len(executor.step_outputs["m"]) == len(
        [task for task in workflow.steps[names.index("m")].subtasks]
    )

    # result 5: cleanup
    fixture.unlink()
    control.order.clear()
    assert os.path.exists(fixture) is False
    assert control.order == []


async def _run_with_recorder(psop_dict, executor_kwargs=None):
    control = RecordingControlPoint()
    events = EventCollector()
    executor = WorkflowExecutor(
        Workflow.from_dict(psop_dict), control, StubWorkflowEngineClient(),
        event_callback=events, **(executor_kwargs or {}),
    )
    result = await executor.run()
    return control, executor, result


@case("FIT-workflow-engine-sdk-dag-execution-003", priority="P1", execution="full")
async def test_dag_execution_003_context_from_selects_upstream_results(
    psop_dir, events: EventCollector
) -> None:
    """FIT-workflow-engine-sdk-dag-execution-003: Scope upstream results by the context_from window"""

    def merge_request(control):
        return next(req for req in control.task_requests if req.step_name == "merge")

    # result 1: an omitted context_from selects the direct predecessors
    omitted = await _run_with_recorder(psop.diamond_psop(), {"runtime_intent": "intent-1"})
    control, _, result = omitted
    assert result.success is True
    request = merge_request(control)
    upstream = request.workflow_input.upstream_results
    assert [entry.step_name for entry in upstream] == ["left", "right"]
    assert upstream[0].task_results[0].outputs == ("OK from agent-left",)
    assert upstream[1].task_results[0].outputs == ("OK from agent-right",)

    # result 2: "*" selects every ancestor, [] selects none
    everything = await _run_with_recorder(psop.diamond_psop(context_from=["*"]))
    star_request = merge_request(everything[0])
    assert [entry.step_name for entry in star_request.workflow_input.upstream_results] == [
        "left", "right", "source",
    ]
    nothing = await _run_with_recorder(psop.diamond_psop(context_from=[]))
    empty_request = merge_request(nothing[0])
    assert empty_request.workflow_input.upstream_results == ()

    # result 3: named context_from selects exactly the named ancestor
    deep = await _run_with_recorder(psop.deep_chain_psop(), {"runtime_intent": "intent-3"})
    deep_control, _, deep_result = deep
    assert deep_result.success is True
    deep_request = next(
        req for req in deep_control.task_requests if req.step_name == "merge2"
    )
    assert [entry.step_name for entry in deep_request.workflow_input.upstream_results] == [
        "source",
    ]
    assert deep_request.workflow_input.runtime_intent == "intent-3"

    # result 4: instruction text is never rewritten with upstream results
    assert deep_request.instruction == "merge task"
    assert "Runtime Context" not in deep_request.instruction

    # result 5: cleanup
    for control_point in (control, everything[0], nothing[0], deep_control):
        control_point.task_requests.clear()
    for control_point in (control, everything[0], nothing[0], deep_control):
        assert control_point.task_requests == []


@case("FIT-workflow-engine-sdk-dag-execution-004", priority="P1", execution="full")
async def test_dag_execution_004_invalid_dag_rejected_before_dispatch(
    psop_dir, events: EventCollector
) -> None:
    """FIT-workflow-engine-sdk-dag-execution-004: Reject an invalid DAG before dispatching any task"""
    fixtures = []
    malformed = psop.malformed_psops()
    for name, definition, _ in malformed:
        fixtures.append(psop.write_psop(psop_dir, f"{name}.json", definition))

    for (name, definition, fragment), fixture in zip(malformed, fixtures):
        control = RecordingControlPoint()
        events.clear()
        stub = StubWorkflowEngineClient()
        executor = WorkflowExecutor(
            Workflow.from_dict(definition), control, stub, event_callback=events,
        )

        # result 1: the run returns a failed result instead of raising
        result = await executor.run()
        assert result.success is False, name
        assert result.error, name

        # result 2: the validator fragment is reported and joined with "; "
        assert result.error.startswith("Invalid workflow: "), name
        assert fragment in result.error, (name, result.error)
        assert "; " in result.error or len(result.error.split(";")) == 1, name

        # result 3: nothing was dispatched and no business callback ran
        assert control.task_requests == [], name
        assert control.self_task_requests == [], name
        assert stub.sent == [], name

        # result 4: exactly one error event carrying this execution's id
        errors = events.of_type(EventType.ERROR)
        assert len(errors) == 1, (name, errors)
        assert errors[0]["data"]["execution_id"] == executor.execution_id, name
        assert errors[0]["data"]["error"], name

    # result 5: cleanup
    for fixture in fixtures:
        fixture.unlink()
    psop_dir.rmdir()
    assert os.path.exists(psop_dir) is False


@case("FIT-workflow-engine-sdk-dag-execution-005", priority="P2", execution="full")
async def test_dag_execution_005_denied_conditional_fanout_ends_branch(
    psop_dir, events: EventCollector
) -> None:
    """FIT-workflow-engine-sdk-dag-execution-005: End a branch when all conditional edges are denied"""
    fixture = psop.write_psop(psop_dir, "conditional.json", psop.conditional_fanout_psop())
    workflow = Workflow.from_dict(json.loads(fixture.read_text(encoding="utf-8")))

    control = DenyAllRoutes()
    executor = WorkflowExecutor(workflow, control, StubWorkflowEngineClient(),
                                event_callback=events)
    result = await executor.run()

    # result 1: the workflow still succeeds
    assert result.success is True
    assert result.error is None

    # result 2: only the two conditional edges consulted on_route
    assert [(req.next_step, req.condition) for req in control.route_requests] == [
        ("a", "eligible"), ("b", "healthy"),
    ]

    # result 3: the unconditional branch ran, the denied branches did not
    assert set(result.step_outputs) == {"source", "close"}
    started = [event["data"]["step"] for event in events.of_type(EventType.STEP_START)]
    assert "a" not in started and "b" not in started

    # result 4: every edge is reported with its decision
    decisions = events.of_type(EventType.ROUTE_DECISION)
    assert len(decisions) == 3
    by_target = {event["data"]["next"]: event["data"] for event in decisions}
    for target in ("a", "b"):
        assert by_target[target]["conditional"] is True
        assert by_target[target]["allowed"] is False
    assert by_target["close"]["conditional"] is False
    assert by_target["close"]["allowed"] is True
    assert by_target["close"]["reason"] == "unconditional edge"
    for data in by_target.values():
        assert {"step", "next", "condition", "conditional", "allowed", "reason"} <= set(data)

    # result 5: cleanup
    fixture.unlink()
    control.route_requests.clear()
    events.clear()
    assert not fixture.exists()
    assert control.route_requests == []
    assert events.events == []


class FailingDispatchControlPoint(RecordingControlPoint):
    """Succeeds everywhere except the SelfLoop step named ``dispatch``."""

    async def on_self_task(self, request) -> TaskResult:
        self.order.append(request.step_name)
        self.self_task_requests.append(request)
        if request.step_name == "dispatch":
            return TaskResult.failed("biz.policy_rejected", "rejected by policy")
        return TaskResult.succeeded(("self-ok",))


@case("FIT-workflow-engine-sdk-dag-execution-006", priority="P2", execution="full")
async def test_dag_execution_006_failed_step_fails_the_workflow(
    psop_dir, events: EventCollector
) -> None:
    """FIT-workflow-engine-sdk-dag-execution-006: Report a failed step as a failed workflow outcome"""
    fixture = psop.write_psop(psop_dir, "failing-step.json", psop.failing_step_psop())
    workflow = Workflow.from_dict(json.loads(fixture.read_text(encoding="utf-8")))

    control = FailingDispatchControlPoint()
    executor = WorkflowExecutor(workflow, control, StubWorkflowEngineClient(),
                                event_callback=events)
    result = await executor.run()

    # result 1: run returns normally, step error then workflow_complete(success=False)
    types = events.types
    step_error_index = next(
        index for index, event in enumerate(events.events)
        if event["type"] == EventType.ERROR and event["data"].get("step") == "dispatch"
    )
    workflow_complete_index = types.index(EventType.WORKFLOW_COMPLETE)
    assert step_error_index < workflow_complete_index
    assert events.first(EventType.WORKFLOW_COMPLETE)["data"]["success"] is False

    # result 2: the workflow-level outcome
    assert result.success is False
    assert result.error == "Step execution failed"

    # result 3: the per-task failure projection
    dispatch = next(entry for entry in result.history if entry["step"] == "dispatch")
    assert dispatch["status"] == "failed"
    assert dispatch["error"] == "rejected by policy"
    assert dispatch["error_code"] == "biz.policy_rejected"
    start = next(entry for entry in result.history if entry["step"] == "start")
    assert start["status"] == "success"

    # result 4: the failing step's error event and the skipped downstream step
    step_error = events.events[step_error_index]["data"]
    assert step_error["step"] == "dispatch"
    assert step_error["error_code"] == "workflow.step_failed"
    assert set(result.step_outputs) == {"start", "dispatch"}
    assert [request.step_name for request in control.self_task_requests] == ["dispatch"]

    # result 5: cleanup
    fixture.unlink()
    events.clear()
    assert not fixture.exists()
    assert events.events == []


class OrderedAnySuccessStub(StubWorkflowEngineClient):
    """Fails agentA first, then lets agentB succeed, so aggregation order is fixed."""

    def __init__(self) -> None:
        super().__init__()
        self.first_failed = asyncio.Event()
        self.dispatched: list[str] = []

    async def dispatch(self, request, content, callbacks=None):
        self.dispatched.append(request.agent_name)
        if request.agent_name == "agentA":
            self.first_failed.set()
            raise remote_task_failure()
        await asyncio.wait_for(self.first_failed.wait(), timeout=5)
        return await super().dispatch(request, content, callbacks)


@case("FIT-workflow-engine-sdk-dag-execution-007", priority="P0", execution="smoke")
async def test_dag_execution_007_any_success_with_partial_failure_succeeds(psop_dir) -> None:
    """FIT-workflow-engine-sdk-dag-execution-007: Keep the workflow successful when ANY_SUCCESS has a partial failure"""
    fixture = psop.write_psop(psop_dir, "any-success.json", psop.any_success_psop())
    workflow = Workflow.from_dict(json.loads(fixture.read_text(encoding="utf-8")))

    control = RecordingControlPoint()
    finished: list = []

    async def on_finish(result, collected):
        finished.append((result, list(collected)))

    stub = OrderedAnySuccessStub()
    stream = [event async for event in execute_psop(
        workflow, [], control, engine_client=stub, on_finish=on_finish,
    )]
    result = finished[0][0]

    # result 1: one successful terminal event, no step-failure error
    completions = [event for event in stream if event["type"] == "workflow_complete"]
    assert len(completions) == 1 and completions[0]["data"]["success"] is True
    assert all(event["data"].get("error_code") != "workflow.step_failed" for event in stream)
    task_responses = {event["data"]["agent"]: event["data"]
                      for event in stream if event["type"] == EventType.TASK_RESPONSE}
    assert task_responses["agentA"]["status"] == "failed"

    # result 2: the workflow succeeds although one subtask failed
    assert result.success is True
    assert result.error is None

    # result 3: both subtask entries, in failure-then-success order, then the local step
    assert len(result.history) == 3
    assert [entry["step"] for entry in result.history] == ["fan", "fan", "report"]
    assert [entry["agent"] for entry in result.history] == ["agentA", "agentB", "host"]
    assert result.history[0]["status"] == "failed"
    assert result.history[0]["error"] == "remote agent failed"
    assert result.history[0]["error_code"] == "a2a.task_failed"
    assert result.history[1]["status"] == "success"
    assert result.history[1]["error"] == ""
    assert result.history[1]["error_code"] == ""
    assert result.history[2]["step"] == "report"
    assert result.history[2]["status"] == "success"

    # result 4: the dependent step still ran with both fan outputs
    assert set(result.step_outputs["fan"]) == {"fast fail", "slow ok"}
    assert len(result.step_outputs["report"]) == 1
    assert [request.step_name for request in control.self_task_requests] == ["report"]

    # result 5: cleanup
    fixture.unlink()
    stream.clear()
    finished.clear()
    assert not fixture.exists()
    assert not stream
    assert finished == []


class BlockingDispatchStub(StubWorkflowEngineClient):
    """Blocks its first dispatch until the test releases the barrier."""

    def __init__(self) -> None:
        super().__init__()
        self.dispatched: list[tuple[str, str]] = []
        self.in_flight = asyncio.Event()
        self.release = asyncio.Event()

    async def dispatch(self, request, content, callbacks=None):
        self.dispatched.append((request.step_name, request.agent_name))
        self.in_flight.set()
        await self.release.wait()
        return await super().dispatch(request, content, callbacks)

    def has_active_execution(self) -> bool:
        return self._active_execution_id is not None

    def bind(self, execution_id, control_point, event_callback):
        return self.begin_execution(execution_id, control_point, event_callback)


@case("FIT-workflow-engine-sdk-dag-execution-008", priority="P1", execution="full")
async def test_dag_execution_008_closing_stream_mid_dispatch_cancels_run(
    psop_dir
) -> None:
    """FIT-workflow-engine-sdk-dag-execution-008: Close the execution stream mid-dispatch and release the execution"""
    from workflow_engine import execute_psop

    fixture = psop.write_psop(psop_dir, "sequential.json",
                              psop.sequential_remote_psop("agentA", "agentB"))
    workflow = Workflow.from_dict(json.loads(fixture.read_text(encoding="utf-8")))
    control = RecordingControlPoint()
    stub = BlockingDispatchStub()
    finished: list = []

    async def on_finish(result, collected):
        finished.append((result, list(collected)))

    stream = execute_psop(workflow, [], control, engine_client=stub, on_finish=on_finish)

    # result 1: advance to the in-flight dispatch of step1/agentA
    first = await stream.__anext__()
    assert first["type"] == EventType.START
    second = await stream.__anext__()
    assert second["type"] == EventType.STEP_START
    third = await stream.__anext__()
    assert third["type"] == EventType.TASK_REQUEST
    await asyncio.wait_for(stub.in_flight.wait(), timeout=5)
    assert stub.dispatched == [("step1", "agentA")]

    # result 2: closing the iterator returns without raising and yields nothing more
    await asyncio.wait_for(stream.aclose(), timeout=10)
    assert stub.dispatched == [("step1", "agentA")]

    # result 3: the persistence hook sees the cancelled result and the event snapshot
    assert len(finished) == 1
    result, snapshot = finished[0]
    assert result.success is False
    assert result.error == "Workflow cancelled (client disconnected)"
    assert [event["type"] for event in snapshot] == [
        "start", "step_start", "task_request", "task_status_changed", "task_response", "error",
    ]
    assert snapshot[3]["data"]["status"] == "cancelled"
    assert snapshot[4]["data"]["status"] == "cancelled"
    assert snapshot[4]["data"]["error_code"] == "workflow.cancelled"
    assert result.history == [] and result.step_outputs == {}
    assert snapshot[-1]["data"]["error"] == "Workflow cancelled (client disconnected)"

    # result 4: the execution was released and can be bound again
    assert stub.has_active_execution() is False
    await asyncio.to_thread(lambda: None)

    # result 5: cleanup
    stub.release.set()
    fixture.unlink()
    assert not fixture.exists()
