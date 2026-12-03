"""In-process A2A-T agents that accept real HTTP requests."""

import asyncio
import json
import socket
from contextlib import aclosing, asynccontextmanager, nullcontext

import uvicorn
from a2a.helpers.proto_helpers import new_task_from_user_message
from a2a.server.agent_execution import AgentExecutor
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import add_a2a_routes_to_fastapi, create_agent_card_routes, create_rest_routes
from a2a.server.tasks import InMemoryTaskStore, TaskUpdater
from a2a.types import AgentCard, Message, Part, TaskState
from fastapi import FastAPI
from google.protobuf.json_format import MessageToDict, ParseDict
from workflow_engine import A2ATExtension, MessageContent, execute_psop

TASK_T_URI = A2ATExtension.TASK_T.uri


def task_t_content(instruction):
    return MessageContent(parts=(Part(text=instruction),), metadata={TASK_T_URI: instruction},
                          extensions=frozenset({TASK_T_URI}))


class TaskPeer(AgentExecutor):
    streaming = False
    task_t_required = True

    def __init__(self, name, *, before_reply=None, artifact=True):
        self.name = name
        self.requests = []
        self.before_reply = before_reply
        self.artifact = artifact

    async def execute(self, context, queue):
        message = MessageToDict(context.message)
        self.requests.append(message)
        assert message["metadata"][TASK_T_URI]
        task = context.current_task or new_task_from_user_message(context.message)
        task.metadata.update({"task_scope": self.name})
        if context.current_task is None:
            await queue.enqueue_event(task)
        updater = TaskUpdater(queue, task.id, task.context_id)
        if self.before_reply:
            await self.before_reply(self.name)
        reply = ParseDict({
            "role": "ROLE_AGENT", "messageId": f"{task.id}-message",
            "parts": [{"text": f"{self.name} message"}, {"text": "second message part"}],
            "metadata": {"message_scope": self.name},
        }, Message())
        if self.artifact:
            await updater.add_artifact(
                [Part(text=f"{self.name} artifact"), Part(text="second part")],
                artifact_id=f"{task.id}-artifact", name="fixture-reply", metadata={"artifact_scope": self.name},
            )
        await updater.complete(reply)

    async def cancel(self, context, queue):
        if context.current_task is not None:
            await TaskUpdater(queue, context.task_id, context.context_id).cancel()


class StreamingSDKHost(TaskPeer):
    """Run the selected PSOP in the SDK and stream SDK events on one actual A2A task."""
    streaming = True
    task_t_required = False

    def __init__(self, name, control, *, cards=(), resolve=None, before_reply=None):
        super().__init__(name, before_reply=before_reply)
        self.control = control
        self.cards = list(cards)
        self.resolve = resolve
        self.updates = []

    async def execute(self, context, queue):
        message = MessageToDict(context.message)
        self.requests.append(message)
        task = context.current_task or new_task_from_user_message(context.message)
        if context.current_task is None:
            await queue.enqueue_event(task)
        updater = TaskUpdater(queue, task.id, task.context_id)
        if self.before_reply:
            await self.before_reply(self.name)
        snapshot = message.get("metadata", {}).get("__orch_psop__")
        workflow = json.loads(snapshot) if snapshot else await self.resolve(message)
        success = False
        async with aclosing(execute_psop(workflow, self.cards, self.control)) as events:
            async for event in events:
                if event["type"] == "close":
                    continue
                if event["type"] == "workflow_complete":
                    success = event["data"].get("success") is True
                metadata = {"__sdk_event__": json.dumps(event, ensure_ascii=False)}
                self.updates.append((task.id, metadata))
                await updater.update_status(TaskState.TASK_STATE_WORKING, metadata=metadata)
        if success:
            await updater.complete()
        else:
            await updater.failed()


@asynccontextmanager
async def serve_peers(*peers):
    app = FastAPI()
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        cards = []
        for peer in peers:
            prefix = f"/{peer.name}"
            payload = {
                "name": peer.name, "description": "E2E Task-T peer", "version": "1.0.0",
                "defaultInputModes": ["text"],
                "defaultOutputModes": ["text"],
                "capabilities": {
                    "streaming": peer.streaming,
                    "extensions": [{"uri": TASK_T_URI, "required": peer.task_t_required}],
                },
                "skills": [{"id": "analysis-eval", "name": "Analysis and Evaluation", "description": "FIT task"}],
                "supportedInterfaces": [{
                    "protocolBinding": "HTTP+JSON", "protocolVersion": "1.0.0",
                    "url": f"http://127.0.0.1:{port}{prefix}",
                }],
            }
            card = ParseDict(payload, AgentCard())
            handler = DefaultRequestHandler(
                agent_executor=peer, task_store=InMemoryTaskStore(), agent_card=card,
            )
            peer_app = FastAPI()
            add_a2a_routes_to_fastapi(
                peer_app, agent_card_routes=create_agent_card_routes(agent_card=card),
                rest_routes=create_rest_routes(handler),
            )
            app.mount(prefix, peer_app)
            cards.append(payload)
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning", lifespan="off"))
        # Successive fixture servers share a process. Keep their shutdown flags
        # out of the SSE library's process-wide signal handler.
        server.capture_signals = nullcontext
        task = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(5):
                while not server.started:
                    if task.done():
                        task.result()
                        raise RuntimeError("fixture agents stopped before accepting requests")
                    await asyncio.sleep(0.02)
            yield cards
        finally:
            server.should_exit = True
            await asyncio.wait_for(task, 10)
