# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Business callbacks and recording doubles shared by the FIT cases."""

from __future__ import annotations

import asyncio
import copy
from typing import Any

from workflow_engine import (
    ControlPoint,
    EventCallback,
    MessageContent,
    RouteDecision,
    StubWorkflowEngineClient,
    TaskResult,
)
from workflow_engine.client.remote_error import RemoteA2AError


class EventCollector(EventCallback):
    """Records ``(type, data)`` snapshots in arrival order."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def on_event(self, event_type: str, data: dict) -> None:
        self.events.append({"type": event_type, "data": copy.deepcopy(data)})

    @property
    def types(self) -> list[str]:
        return [event["type"] for event in self.events]

    def of_type(self, event_type: str) -> list[dict[str, Any]]:
        return [event for event in self.events if event["type"] == event_type]

    def first(self, event_type: str) -> dict[str, Any]:
        return next(event for event in self.events if event["type"] == event_type)

    def clear(self) -> None:
        self.events.clear()


class RecordingControlPoint(ControlPoint):
    """Records every callback and answers deterministically.

    ``on_task`` returns a plain text message, ``on_self_task`` succeeds with a
    fixed marker, and both record the step name in arrival order. A subclass
    overrides the pieces a case needs (route denial, failures, blocking).
    """

    def __init__(self, self_task_result: TaskResult | None = None) -> None:
        self.order: list[str] = []
        self.task_requests: list[Any] = []
        self.route_requests: list[Any] = []
        self.self_task_requests: list[Any] = []
        self.self_task_result = self_task_result or TaskResult.succeeded(("self-ok",))

    async def on_task(self, request) -> MessageContent:
        self.order.append(request.step_name)
        self.task_requests.append(request)
        return MessageContent.text(request.instruction)

    async def on_self_task(self, request) -> TaskResult:
        self.order.append(request.step_name)
        self.self_task_requests.append(request)
        return self.self_task_result

    async def on_route(self, request) -> RouteDecision:
        self.route_requests.append(request)
        return RouteDecision.allow(request.condition)


class SelfTaskOnlyControlPoint(RecordingControlPoint):
    """Local-only workflow control point: remote callbacks are a defect."""

    async def on_task(self, request) -> MessageContent:  # pragma: no cover - failure path
        raise AssertionError(f"on_task must not be called for step {request.step_name}")


class FailingDispatchStub(StubWorkflowEngineClient):
    """Stub client whose agents can fail, block and record dispatch order."""

    def __init__(self) -> None:
        super().__init__()
        self.dispatched: list[tuple[str, str]] = []
        self._gates: dict[str, asyncio.Event] = {}
        self._entered: dict[str, asyncio.Event] = {}
        self.failures: dict[str, BaseException] = {}

    def gate(self, agent_name: str) -> asyncio.Event:
        self._gates.setdefault(agent_name, asyncio.Event())
        return self._gates[agent_name]

    def entered(self, agent_name: str) -> asyncio.Event:
        self._entered.setdefault(agent_name, asyncio.Event())
        return self._entered[agent_name]

    async def dispatch(self, request, content, callbacks=None):
        self.dispatched.append((request.step_name, request.agent_name))
        self.entered(request.agent_name).set()
        gate = self._gates.get(request.agent_name)
        if gate is not None:
            await gate.wait()
        failure = self.failures.get(request.agent_name)
        if failure is not None:
            raise failure
        return await super().dispatch(request, content, callbacks)


def remote_task_failure(message: str = "remote agent failed",
                        reason: str = "task_failed") -> RemoteA2AError:
    """A protocol-shaped remote failure, as the transport would report it."""
    return RemoteA2AError(http_status=500, code=500, message=message, reason=reason)
