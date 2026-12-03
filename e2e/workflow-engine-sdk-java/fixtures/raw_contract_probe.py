"""Capture raw Python SDK history and task responses from shared PSOP fixtures."""

import asyncio
import json
import sys
from contextlib import aclosing
from pathlib import Path
from types import MappingProxyType

from a2a.types import Part
from workflow_engine import A2ATExtension, ControlPoint, MessageContent, TaskResult, execute_psop


class FixtureControl(ControlPoint):
    async def on_task(self, request):
        extension = A2ATExtension.TASK_T.uri
        text = request.instruction
        return MessageContent(parts=(Part(text=text),), metadata={extension: text}, extensions=frozenset({extension}))

    async def on_self_task(self, request):
        if request.skill == "fail":
            return TaskResult.failed("fit.refused", "Fixture failed")
        return TaskResult.succeeded(["fixture completed"])


async def capture(source):
    findings = {}
    for name, workflow in source["workflows"].items():
        results = []
        responses = []

        async def finish(result, _events):
            results.append(result)

        async with aclosing(execute_psop(
            workflow, source["cards"], FixtureControl(), on_finish=finish,
        )) as events:
            async for event in events:
                if event["type"] == "task_response":
                    responses.append(event["data"])
        result, = results
        findings[name] = {"success": result.success, "error": result.error or "",
                          "history": result.history, "responses": responses}
    return findings


def encode(value):
    if isinstance(value, MappingProxyType):
        return dict(value)
    raise TypeError(f"Unexpected raw SDK value {type(value).__name__}")


if __name__ == "__main__":
    data = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    findings = asyncio.run(asyncio.wait_for(capture(data), 30))
    Path(sys.argv[2]).write_text(json.dumps(findings, default=encode), encoding="utf-8")
