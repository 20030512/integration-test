# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""FIT result-callback cases.

Source case table: ``docs/plans/26-winter/testcases-workflow-engine-sdk.csv``
Covered case IDs: FIT-workflow-engine-sdk-result-callback-001 ... -005

``-003`` (stable failure codes / redaction) and ``-005`` (callback containment)
run locally against the in-process stub client. ``-001``/``-002`` need the
mockagent fleet; ``-004`` needs the agent_request/agent_response event pair that
only a real dispatch produces.
"""

from __future__ import annotations

import json

import pytest
from _support import psop
from _support.callbacks import EventCollector, RecordingControlPoint
from _support.marks import case
from workflow_engine import (
    BusinessFailure,
    StubWorkflowEngineClient,
    Workflow,
    WorkflowExecutor,
    execute_psop,
)

pytestmark = pytest.mark.feature("workflow-engine-sdk")


class RaisingControlPoint(RecordingControlPoint):
    """Raises the configured exception from ``on_task``."""

    def __init__(self, error: BaseException) -> None:
        super().__init__()
        self.error = error

    async def on_task(self, request):
        raise self.error


async def _run_single_remote_step(error: BaseException):
    workflow = Workflow.from_dict(psop.one_remote_step_psop("agentA"))
    events = EventCollector()
    executor = WorkflowExecutor(
        workflow, RaisingControlPoint(error), StubWorkflowEngineClient(),
        event_callback=events,
    )
    return await executor.run(), events


@case("FIT-workflow-engine-sdk-result-callback-003", priority="P1", execution="full",
      case_type="Exception Test")
async def test_result_callback_003_stable_failure_code_and_redaction() -> None:
    """FIT-workflow-engine-sdk-result-callback-003: Return a stable failure code to the caller"""
    # result 1: a host business failure keeps its own code and message
    result, _ = await _run_single_remote_step(
        BusinessFailure("biz.policy_rejected", "policy rejected"))
    entry = result.history[0]
    assert result.success is False
    assert entry["status"] == "failed"
    assert entry["error_code"] == "biz.policy_rejected"
    assert entry["error"] == "policy rejected"

    # result 2: an unexpected integration fault is actionable
    result, _ = await _run_single_remote_step(ValueError("boom"))
    entry = result.history[0]
    assert entry["error_code"] == "workflow.execution_failed"
    assert entry["error"] == "boom"

    # result 3: a bare timeout maps to workflow.timeout with a non-empty error
    result, _ = await _run_single_remote_step(TimeoutError())
    entry = result.history[0]
    assert entry["error_code"] == "workflow.timeout"
    assert entry["error"]

    # result 4: credential-shaped text is redacted before it enters diagnostics
    result, events = await _run_single_remote_step(ValueError("Bearer s3cr3t-value"))
    entry = result.history[0]
    assert "Bearer ***" in entry["error"]
    assert "s3cr3t-value" not in json.dumps(entry, default=str)
    assert "s3cr3t-value" not in json.dumps(events.events, default=str)

    # result 5: cleanup
    events.clear()
    assert events.events == []


@case("FIT-workflow-engine-sdk-result-callback-005", priority="P1", execution="full",
      case_type="Exception Test")
async def test_result_callback_005_callback_exceptions_are_contained() -> None:
    """FIT-workflow-engine-sdk-result-callback-005: Contain exceptions raised by on_task, on_event and on_finish"""
    workflow = Workflow.from_dict(psop.remote_two_step_psop("agentA"))
    control = RecordingControlPoint()

    # result 1: a raising on_task fails the step but the iterator still terminates
    class ExplodingOnTask(RecordingControlPoint):
        async def on_task(self, request):
            raise RuntimeError("on_task exploded")

    exploding = ExplodingOnTask()
    events = [event async for event in execute_psop(
        workflow, [], exploding, engine_client=StubWorkflowEngineClient(),
    )]
    assert [event["type"] for event in events] == [
        "start", "step_start", "task_request", "task_status_changed",
        "task_response", "error", "workflow_complete", "error", "close",
    ]

    # result 2: the failure projection and the two error events
    complete = events[-3]
    assert complete["type"] == "workflow_complete"
    assert complete["data"]["success"] is False
    history = events[-2]["data"]["history"]
    diagnose = history[0]
    assert diagnose["status"] == "failed"
    assert diagnose["error"] == "on_task exploded"
    assert diagnose["error_code"] == "workflow.execution_failed"
    step_error = events[5]["data"]
    assert step_error["step"] == "diagnose"
    assert step_error["error_code"] == "workflow.step_failed"
    runner_error = events[-2]["data"]
    assert runner_error["error"] == "Step execution failed"
    assert set(runner_error["step_outputs"]) == {"diagnose"}

    # result 3: a raising on_event neither drops, duplicates nor reorders events
    baseline = [event["type"] for event in [event async for event in execute_psop(
        workflow, [], RecordingControlPoint(), engine_client=StubWorkflowEngineClient(),
    )]]

    def raising_transformer(event):
        raise RuntimeError("on_event exploded")

    transformed = [event["type"] for event in [event async for event in execute_psop(
        workflow, [], RecordingControlPoint(), engine_client=StubWorkflowEngineClient(),
        on_event=raising_transformer,
    )]]
    assert transformed == baseline
    assert transformed[-1] == "close"

    # result 4: a raising on_finish keeps the terminal sequence intact
    async def raising_hook(result, collected):
        raise RuntimeError("finish boom")

    finished = [event async for event in execute_psop(
        workflow, [], RecordingControlPoint(), engine_client=StubWorkflowEngineClient(),
        on_finish=raising_hook,
    )]
    assert [event["type"] for event in finished][-2:] == ["complete", "close"]
    assert finished[-2]["data"].get("history") is not None

    # result 5: cleanup
    control.task_requests.clear()
    assert control.task_requests == []
