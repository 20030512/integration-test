# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# All Rights Reserved.
#
# SPDX-License-Identifier: Apache-2.0
#
#    Licensed under the Apache License, Version 2.0 (the "License"); you may
#    not use this file except in compliance with the License. You may obtain a
#    copy of the License at
#
#         http://www.apache.org/licenses/LICENSE-2.0
#
#    Unless required by applicable law or agreed to in writing, software
#    distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
#    WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
#    License for the specific language governing permissions and limitations
#    under the License.

"""SDK host driver for FIT-orchestration-center-execution-observation-001.

Run with OC_DRIVER_PYTHON (an interpreter with workflow_engine >= 0.1.2)::

    python sdk_runner.py --center-url http://127.0.0.1:5001 \
        --psop-id <id> [--access-token <token>] --spool <dir> --output <json>

Loads the published PSOP from the center's external API (the returned
``Workflow`` carries the frozen ``revision`` and the ``reporting_source`` the
center issued), binds an ``ExecutionReporter`` to them, and runs the workflow
once through ``execute_psop`` with a deterministic recording stub engine client
(the "deterministic remote agent" of the case: it records every logical task
invocation, answers with a fixed text reply, and mirrors the real
``WorkflowEngineClient`` interaction-event contract so the reply provably
reaches the remote task's ``task.finished`` result.summary). Waits for the
report delivery, then writes the outcome JSON.

Reporter binding follows the SDK's own two supported modes:

- ``OPENAN_EXECUTION_TOKEN`` + ``OPENAN_EXECUTION_SOURCE`` in the environment:
  the host reports under an independently issued source and builds
  ``ExecutionReporter`` directly;
- otherwise ``--access-token`` (an account token): ``CenterExecutionReporting``
  binds the reporter to the identity the PSOP response names.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

FIXED_REPLY_TEMPLATE = "e2e fixed reply from {agent}"


class RecordingStubEngineClient:
    """The deterministic remote agent: records invocations, answers fixed text.

    Mirrors the surface the executor and runner call (the same surface as the
    SDK's own ``StubWorkflowEngineClient``), and emits the same
    ``agent_request``/``agent_response`` events a real ``WorkflowEngineClient``
    emits around a dispatch, so the observation translation sees the
    interaction pair and the answer text.
    """

    def __init__(self, reply_template: str = FIXED_REPLY_TEMPLATE):
        self.reply_template = reply_template
        self.invocations: list[dict] = []
        self._event_callback = None
        self._active_execution_id = None

    @property
    def callback_timeout_seconds(self) -> int:
        return 600

    def begin_execution(self, execution_id, control_point, event_callback):
        if self._active_execution_id is not None:
            raise RuntimeError("WorkflowEngineClient is already bound to an execution")
        self._active_execution_id = execution_id
        self._event_callback = event_callback

    def end_execution(self, execution_id):
        if self._active_execution_id == execution_id:
            self._active_execution_id = None
            self._event_callback = None

    def set_control_point(self, control_point):
        pass

    def set_event_callback(self, callback):
        self._event_callback = callback

    def update_agent_cards(self, agent_cards):
        pass

    def get_card(self, agent_name):
        return None

    @property
    def agent_names(self):
        return []

    async def send_message(self, agent_name, content):
        return await self._answer(agent_name, None, content)

    async def dispatch(self, request, content, callbacks=None):
        reply = await self._answer(request.agent_name, request.task_id, content)
        return reply

    async def _answer(self, agent_name, task_id, content):
        from workflow_engine.core.models import MessageContent, ReceivedMessage, SendMessageResult

        reply = self.reply_template.format(agent=agent_name)
        self.invocations.append({"agent": agent_name, "task_id": task_id,
                                 "reply": reply})
        callback = self._event_callback
        if callback is not None:
            callback.on_event("agent_request", {
                "agent": agent_name, "task_id": task_id, "content": content,
            })
        received = ReceivedMessage(message=MessageContent.text(reply))
        result = SendMessageResult(text=reply, received_messages=(received,))
        if callback is not None:
            callback.on_event("agent_response", {
                "agent": agent_name, "task_id": task_id,
                "response": reply, "received_messages": result.received_messages,
            })
        return result

    async def close(self):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        await self.close()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="SDK host driver (observation-001)")
    parser.add_argument("--center-url", required=True)
    parser.add_argument("--psop-id", required=True)
    parser.add_argument("--access-token", default="")
    parser.add_argument("--spool", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--delivery-timeout", type=float, default=120.0)
    parser.add_argument("--self-output-key", default="e2e_self_result")
    return parser.parse_args()


async def run(args: argparse.Namespace) -> dict:
    import os

    from workflow_engine import ControlPoint, execute_psop
    from workflow_engine.core.models import MessageContent, TaskResult
    from workflow_engine.observation import (
        EVENTS_PATH,
        CenterExecutionReporting,
        ContentCapture,
        ExecutionReporter,
    )
    from workflow_engine.registry.http_auth import service_base_url
    from workflow_engine.registry.registry_client import load_psop

    workflow = await load_psop(args.center_url, args.psop_id,
                               access_token=args.access_token or None,
                               ssl_verify=False)
    if not getattr(workflow, "revision", None):
        raise RuntimeError(
            "the center returned no revision for this PSOP; execution observation "
            "must be enabled (external auth user/custom mode or OPENAN_EXECUTION_HOSTS)")

    env_token = os.environ.get("OPENAN_EXECUTION_TOKEN")
    env_source = os.environ.get("OPENAN_EXECUTION_SOURCE")
    if env_token and env_source:
        # An independently issued host identity: build the reporter directly.
        reporter = ExecutionReporter(
            service_base_url(args.center_url) + EVENTS_PATH,
            env_token, env_source, args.spool,
            verify=False, capture=ContentCapture.summaries(),
        )
        source, mode = env_source, "host-token"
    else:
        if not args.access_token:
            raise RuntimeError(
                "no reporter credential: set OPENAN_EXECUTION_TOKEN and "
                "OPENAN_EXECUTION_SOURCE, or pass --access-token (user mode)")
        reporting = CenterExecutionReporting(
            args.center_url, args.access_token, verify=False, spool=args.spool)
        reporter = reporting.for_psop(workflow)
        if reporter is None:
            raise RuntimeError(
                "the center offered no reporting identity for this PSOP "
                "(execution_reporting_source/revision missing or invalid)")
        source, mode = workflow.reporting_source, "account-identity"

    stub = RecordingStubEngineClient()

    class LocalAndRemoteTasks(ControlPoint):
        async def on_self_task(self, request):
            return TaskResult.succeeded(({args.self_output_key: True},))

        async def on_task(self, request):
            return MessageContent.text(
                f"e2e task request for {request.agent_name} "
                f"({request.skill or ''})".strip())

    events: list[dict] = []
    async for entry in execute_psop(workflow, [], LocalAndRemoteTasks(),
                                    engine_client=stub, reporter=reporter):
        events.append(entry)

    execution_id = None
    for entry in events:
        if entry.get("type") == "start":
            execution_id = (entry.get("data") or {}).get("execution_id")
            break
    if not execution_id:
        raise RuntimeError(
            f"the runner yielded no start event: {json.dumps(events[:3])[:400]}")

    delivered = reporter.await_delivery(execution_id, args.delivery_timeout)
    reporter.close()

    event_types = [entry.get("type") for entry in events]
    return {
        "execution_id": execution_id,
        "psop_id": args.psop_id,
        "revision": workflow.revision,
        "reporting_source": source,
        "reporter_mode": mode,
        "delivered": bool(delivered),
        "complete": "complete" in event_types,
        "error": next((entry for entry in events if entry.get("type") == "error"), None),
        "stub_invocations": stub.invocations,
        "event_types": event_types,
    }


def main() -> int:
    args = parse_args()
    try:
        outcome = asyncio.run(run(args))
        outcome["ok"] = True
    except Exception as exc:  # noqa: BLE001 - the outcome JSON carries the reason
        outcome = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    Path(args.output).write_text(json.dumps(outcome, ensure_ascii=False, indent=2),
                                 encoding="utf-8")
    print(json.dumps(outcome, ensure_ascii=False))
    return 0 if outcome.get("ok") else 2


if __name__ == "__main__":
    sys.exit(main())
