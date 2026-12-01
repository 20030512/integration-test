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

"""Standalone Host Agent driver for the FIT-orchestration-center-dispatch-proof cases.

Run with OC_DRIVER_PYTHON and OC_REPO_PATH on sys.path (an interpreter with the
orchestration-center dependency set and workflow_engine >= 0.1.2)::

    python host_server.py --port <p> --host-name <name> \
        --claims <file> --records <jsonl> --state-output <json> \
        [--center-url http://127.0.0.1:5001] [--registry-url http://...]

Composes a real ``HostAgentExecutor`` (from ``host_agent.runtime``) behind
``host_agent.service.create_agent_app``: the A2A JSONRPC server the center
dispatches to, with a fixed-reply ControlPoint (no LLM, deterministic). The
driver records, for the test to assert on:

- every raw JSONRPC request body (the exact wire envelope the center signed);
- each dispatch proof verification + claim outcome (claimed / already received);
- every control-point invocation (proof that a workflow actually executed);
- every task status update the executor emits (terminal states, error text).

Introspection routes (outside the A2A contract, for the test only):
``GET /__e2e/health``, ``GET /__e2e/records``, ``POST /__e2e/shutdown``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path

TASK_T_URI = "https://projects.tmforum.org/a2aproject/telecommunication/extensions/Task-T/v1"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Standalone Host Agent driver (dispatch-proof)")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--host-name", required=True)
    parser.add_argument("--center-url", default="")
    parser.add_argument("--registry-url", default="")
    parser.add_argument("--claims", required=True,
                        help="dispatch-claims store path (OPENAN_CENTER_DISPATCH_CLAIMS)")
    parser.add_argument("--records", required=True, help="intake capture JSONL")
    parser.add_argument("--state-output", required=True, help="final state JSON on exit")
    parser.add_argument("--spool", default="", help="execution-reporter spool directory")
    parser.add_argument("--role-execution-mode", default="disabled",
                        help="HostAgentConfig.role_execution_mode (role pilot: pilot)")
    parser.add_argument("--deployment-environment", default="production",
                        help="HostAgentConfig.deployment_environment (role pilot: testing)")
    return parser.parse_args()


class DriverState:
    """Everything the test asserts on; also mirrored to the JSONL file."""

    def __init__(self, records_path: str):
        self.path = Path(records_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = asyncio.Lock()
        self.requests: list[dict] = []
        self.dispatches: list[dict] = []
        self.claims: list[dict] = []
        self.invocations: list[dict] = []
        self.task_updates: list[dict] = []

    async def add(self, kind: str, entry: dict) -> None:
        entry = dict(entry)
        entry["kind"] = kind
        entry["ts"] = time.time()
        bucket = {
            "request": self.requests, "dispatch": self.dispatches,
            "claim": self.claims, "invocation": self.invocations,
            "task_update": self.task_updates,
        }[kind]
        bucket.append(entry)
        line = json.dumps(entry, ensure_ascii=False, default=str)
        async with self.lock:
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")

    def snapshot(self) -> dict:
        return {
            "requests": list(self.requests),
            "dispatches": list(self.dispatches),
            "claims": list(self.claims),
            "invocations": list(self.invocations),
            "task_updates": list(self.task_updates),
        }


class RawRequestRecorder:
    """Pure-ASGI middleware: keep every non-introspection POST body verbatim."""

    def __init__(self, app, state: DriverState):
        self.app = app
        self.state = state

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["path"].startswith("/__e2e"):
            await self.app(scope, receive, send)
            return
        chunks: list[bytes] = []

        async def wrapped_receive():
            message = await receive()
            if message["type"] == "http.request":
                chunks.append(message.get("body", b""))
            return message

        await self.app(scope, wrapped_receive, send)
        if scope.get("method") == "POST" and chunks:
            raw = b"".join(chunks).decode("utf-8", "replace")
            try:
                body = json.loads(raw)
            except ValueError:
                body = raw[:4000]
            await self.state.add("request", {"path": scope["path"], "body": body})


def build_agent_card(host_name: str, port: int):
    from a2a.types import (
        AgentCapabilities,
        AgentCard,
        AgentExtension,
        AgentInterface,
        AgentProvider,
        AgentSkill,
    )

    card = AgentCard(
        name=host_name,
        description=f"E2E driver Host Agent {host_name}",
        version="1.0.0",
        default_input_modes=["text"],
        default_output_modes=["text"],
    )
    card.provider.organization = "e2e"
    card.provider.url = f"http://127.0.0.1:{port}/a2a"
    # streaming=True: the center's dispatch uses message/stream (SSE), and the
    # a2a DefaultRequestHandler refuses streams when the *server's* card
    # declares streaming=False. The registry-side fixture card mirrors this.
    card.capabilities.CopyFrom(AgentCapabilities(
        streaming=True, push_notifications=False))
    card.capabilities.extensions.append(AgentExtension(
        uri=TASK_T_URI, description="Task-T structured prompt support", required=False))
    card.skills.append(AgentSkill(
        id="e2e-dispatch", name="e2e-dispatch",
        description="deterministic host skill", tags=["e2e"]))
    card.supported_interfaces.append(AgentInterface(
        url=f"http://127.0.0.1:{port}/a2a",
        protocol_binding="JSONRPC",
        protocol_version="1.0",
    ))
    return card


def _mapped_role_binding(role_execution, request):
    """The frozen instance binding for one role task, or None for plain tasks.

    ``binding_for`` answers the resolved binding of the task the callback
    names; a LookupError means the callback never registered a task mapping
    (the bridge gates those earlier), and None means the task was never
    role-bound. Both leave the fixed reply in place.
    """
    if role_execution is None:
        return None
    try:
        return role_execution.binding_for(request)
    except LookupError:
        return None


async def main_async(args: argparse.Namespace) -> dict:
    from a2a.types import TaskState
    from fastapi import FastAPI, Request
    from workflow_engine import ControlPoint
    from workflow_engine.core.models import MessageContent, TaskResult
    from workflow_engine.observation import ContentCapture, ExecutionReporter

    # The orchestration-center checkout that provides host_agent (OC_REPO_PATH,
    # inherited from the pytest process's environment) must be importable.
    repo = os.environ.get("OC_REPO_PATH", "")
    if repo and repo not in sys.path:
        sys.path.insert(0, repo)

    import host_agent.runtime as runtime_module
    from host_agent.config import ControlPointContext, HostAgentConfig
    from host_agent.runtime import HostAgentExecutor
    from host_agent.service import create_agent_app

    center_url = args.center_url or "http://127.0.0.1:5001"
    registry_url = args.registry_url or "http://127.0.0.1:5000"
    state = DriverState(args.records)
    os.environ["OPENAN_CENTER_DISPATCH_CLAIMS"] = str(Path(args.claims).resolve())

    # The snapshot guard requires a configured reporter; a reporter that is
    # never begun never sends anything, which is exactly the center-signed
    # contract (the center books those runs itself).
    reporter = ExecutionReporter(
        center_url.rstrip("/") + "/api/v1/execution-events",
        "e2e-driver-unused-token",
        "urn:openan:host:identity-" + "0" * 64,
        args.spool or None,
        verify=False, capture=ContentCapture(content_chars=0),
    )

    def control_point_factory(context: ControlPointContext):
        role_execution = context.role_execution

        class FixedReplyControlPoint(ControlPoint):
            async def on_self_task(self, request):
                await state.add("invocation", {
                    "task_id": request.task_id, "agent": request.agent_name,
                    "kind": "self", "execution_id": request.execution_id,
                })
                return TaskResult.succeeded(({"e2e_dispatch_reply": True},))

            async def on_task(self, request):
                await state.add("invocation", {
                    "task_id": request.task_id, "agent": request.agent_name,
                    "kind": "remote", "execution_id": request.execution_id,
                })
                binding = _mapped_role_binding(role_execution, request)
                if binding is not None:
                    # Role pilot dispatches speak the technical contract of
                    # samples/role_pilot/technical_server.py: a JSON body
                    # naming the frozen execution scope and the instance
                    # skill. The center resolved both into the authenticated
                    # role context, so the pilot Host composes the request
                    # from that context instead of a fixed reply.
                    payload = {
                        "tenant": role_execution.scope.tenant,
                        "site": role_execution.scope.site,
                        "business_object": role_execution.scope.business_object,
                        "skill_id": binding.instance_skill_id,
                    }
                    return MessageContent.text(json.dumps(payload))
                return MessageContent.text("e2e driver host fixed reply")

        return FixedReplyControlPoint()

    executor = HostAgentExecutor(
        config=HostAgentConfig(
            orchestration_url=center_url,
            registry_url=registry_url,
            ssl_verify=False,
            role_execution_mode=args.role_execution_mode,
            deployment_environment=args.deployment_environment,
        ),
        control_point_factory=control_point_factory,
        execution_reporter=reporter,
        host_name=args.host_name,
    )

    # ---- recording patches (driver process only; product files untouched) ----
    original_verify = runtime_module.verified_center_dispatch_id

    def verifying_dispatch(metadata, *, intent):
        result = original_verify(metadata, intent=intent)
        asyncio.get_running_loop().create_task(state.add("dispatch", {
            "intent": (intent or "")[:120],
            "verified_execution_id": result,
            "metadata_keys": sorted(k for k in metadata.keys()),
        }))
        return result

    runtime_module.verified_center_dispatch_id = verifying_dispatch

    original_claim = runtime_module.claim_execution

    def claiming_dispatch(execution_id):
        try:
            original_claim(execution_id)
            asyncio.get_running_loop().create_task(state.add("claim", {
                "execution_id": execution_id, "outcome": "claimed"}))
        except ValueError as exc:
            asyncio.get_running_loop().create_task(state.add("claim", {
                "execution_id": execution_id, "outcome": "rejected",
                "error": str(exc)}))
            raise

    runtime_module.claim_execution = claiming_dispatch

    def task_state_name(update) -> str:
        state_value = getattr(getattr(update, "status", None), "state", None)
        return getattr(state_value, "name", str(state_value))

    original_to_update = HostAgentExecutor._event_to_task_update

    def recording_to_update(self, event, context, lang):
        update = original_to_update(self, event, context, lang)
        text = ""
        parts = getattr(getattr(getattr(update, "status", None), "message", None), "parts", None)
        if parts:
            text = str(getattr(parts[0], "text", "") or "")
        asyncio.get_running_loop().create_task(state.add("task_update", {
            "task_id": getattr(context, "task_id", None),
            "state": task_state_name(update),
            "event_type": event.get("type"),
            "text": text,
            "event_data": event.get("data"),
        }))
        return update

    HostAgentExecutor._event_to_task_update = recording_to_update

    original_error_task = HostAgentExecutor._error_task

    def recording_error_task(self, context, error_msg, lang):
        update = original_error_task(self, context, error_msg, lang)
        asyncio.get_running_loop().create_task(state.add("task_update", {
            "task_id": getattr(context, "task_id", None),
            "state": task_state_name(update),
            "event_type": "error",
            "error": error_msg,
        }))
        return update

    HostAgentExecutor._error_task = recording_error_task

    # ---- app + introspection routes ----
    card = build_agent_card(args.host_name, args.port)
    app: FastAPI = create_agent_app(card, executor)

    server_holder = {}

    @app.get("/__e2e/health")
    async def _health():
        return {"ok": True, "host_name": args.host_name}

    @app.get("/__e2e/records")
    async def _records():
        return state.snapshot()

    @app.post("/__e2e/shutdown")
    async def _shutdown():
        server = server_holder.get("server")
        if server is not None:
            server.should_exit = True
        return {"ok": True}

    import uvicorn

    wrapped = RawRequestRecorder(app, state)
    uvicorn_config = uvicorn.Config(
        wrapped, host="127.0.0.1", port=args.port, log_level="warning", lifespan="off")
    server = uvicorn.Server(uvicorn_config)
    server_holder["server"] = server
    await server.serve()
    return state.snapshot()


def main() -> int:
    args = parse_args()
    try:
        final_state = asyncio.run(main_async(args))
        Path(args.state_output).write_text(
            json.dumps(final_state, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8")
        return 0
    except Exception as exc:  # noqa: BLE001 - the state file carries the reason
        Path(args.state_output).write_text(
            json.dumps({"error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False, indent=2),
            encoding="utf-8")
        return 2


if __name__ == "__main__":
    sys.exit(main())
