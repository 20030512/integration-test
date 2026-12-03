"""Execute the shared compatibility PSOP with the selected Python SDK."""

import asyncio
import json
import os
import ssl
import sys
from contextlib import aclosing
from pathlib import Path

from workflow_engine import BearerAuth, CenterExecutionReporting, ControlPoint, TaskResult, execute_psop, load_psop


class LocalControl(ControlPoint):
    async def on_self_task(self, request):
        return TaskResult.succeeded([f"result for {request.step_name}"])


async def run(workflow_id, evidence):
    center = os.environ["ORCHESTRATION_CENTER_URL"]
    token = os.environ["E2E_JAVA_OC_TOKEN"]
    ca = os.environ.get("OC_CA_CERT") or None
    workflow = await load_psop(center, workflow_id, access_token=token, ca_certs_path=ca)
    reporting = CenterExecutionReporting(center, BearerAuth(token), verify=ssl.create_default_context(cafile=ca))
    try:
        reporter = reporting.for_psop(workflow)
        assert reporter is not None, "the published PSOP must allow SDK reporting"
        execution_id = None
        async with aclosing(execute_psop(workflow, [], LocalControl(), reporter=reporter)) as events:
            async for event in events:
                if event["type"] == "start":
                    execution_id = event["data"]["execution_id"]
                    # Record the identity as soon as possible so the outer test can
                    # remove it even if this client never sees the terminal event.
                    evidence.write_text(json.dumps({"execution_id": execution_id}), encoding="utf-8")
                if event["type"] == "workflow_complete":
                    assert event["data"]["success"]
        assert execution_id and await asyncio.to_thread(reporter.await_delivery, execution_id, 20)
    finally:
        reporting.close()


if __name__ == "__main__":
    asyncio.run(asyncio.wait_for(run(sys.argv[1], Path(sys.argv[2])), 40))
