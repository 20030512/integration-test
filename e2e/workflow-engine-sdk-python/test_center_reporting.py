
"""Host-driven reporting to a deployed orchestration center."""

import asyncio
import json
import ssl
from collections import defaultdict
from contextlib import ExitStack, aclosing
from threading import Lock
from types import SimpleNamespace

import httpx

from _support.marks import case
from framework.live import OC, fixture_id, oc_client, oc_login, response_json, setting


@case("FIT-workflow-engine-sdk-state-sync-009", priority="P0", execution="smoke",
      components="orchestration-center", environment="with-workload-cluster")
async def test_same_psop_runs_report_and_replay_independently(case_dir, monkeypatch):
    """FIT-workflow-engine-sdk-state-sync-009: Bind reporting to a PSOP and deliver a run."""
    from workflow_engine import (BearerAuth, CenterExecutionReporting, ControlPoint,
                                 TaskResult, execute_psop, load_psop, observation)

    base = setting("ORCHESTRATION_CENTER_URL")
    workflow_id = fixture_id("python-reporting")
    drafts = {
        "id": workflow_id, "name": workflow_id, "workflow_host": "test-host",
        "steps": [{"name": "report", "type": "SelfLoop",
                   "subtasks": [{"agent": "test-host", "skill": "echo", "description": "report fixture"}],
                   "next": [{"step": "endNode", "condition": ""}]}],
    }
    captured = defaultdict(list)
    lock = Lock()

    class RecordingClient(httpx.Client):
        def post(self, url, *, json, headers, **kwargs):
            result = super().post(url, json=json, headers=headers, **kwargs)
            if result.is_success:
                with lock:
                    captured[json[0]["subject"]].append((json, result.json()))
            return result

    monkeypatch.setattr(observation, "httpx", SimpleNamespace(
        Client=RecordingClient, AsyncClient=httpx.AsyncClient, HTTPError=httpx.HTTPError, URL=httpx.URL,
    ))

    with oc_client() as session, ExitStack() as cleanup:
        token = oc_login(session)
        session.headers["Authorization"] = f"Bearer {token}"

        def remove(path):
            result = session.delete(path)
            assert result.status_code in (200, 404)
            assert session.get(path).status_code == 404

        workflow_path = f"{OC}/workflows/{workflow_id}"
        created = session.post(f"{OC}/workflows", json={"psop": drafts})
        if created.status_code == 201:
            cleanup.callback(remove, workflow_path)
        assert response_json(created, 201)["data"]["workflow_id"] == workflow_id
        workflow = await load_psop(base, workflow_id, access_token=token,
                                   ca_certs_path=setting("OC_CA_CERT") or None)
        assert workflow.revision and len(workflow.revision) == 64
        assert workflow.reporting_source
        published = response_json(session.get(f"/api/v1/orchestrate/psop/{workflow_id}"))["data"]
        assert published["revision"] == workflow.revision
        spool = case_dir / "reporting"
        reporting = CenterExecutionReporting(base, BearerAuth(token), spool=spool, verify=ssl.create_default_context(cafile=setting('OC_CA_CERT') or None))
        cleanup.callback(reporting.close)
        reporter = reporting.for_psop(workflow)
        assert reporter is not None and reporting.for_psop(workflow) is reporter
        barrier = asyncio.Barrier(2)

        async def run(business_ref):
            class HostControl(ControlPoint):
                async def on_self_task(self, request):
                    await asyncio.wait_for(barrier.wait(), 10)
                    return TaskResult.succeeded([business_ref])

            execution_id = None
            finish = []

            async def after(result, _events):
                finish.append(result)

            async with aclosing(execute_psop(
                workflow, [], HostControl(), reporter=reporter,
                business_ref=business_ref, on_finish=after,
            )) as events:
                async for event in events:
                    if event["type"] == "start":
                        execution_id = event["data"]["execution_id"]
                        cleanup.callback(remove, f"{OC}/execution-records/{execution_id}")
            assert execution_id is not None and len(finish) == 1 and finish[0].success
            assert await asyncio.to_thread(reporter.await_delivery, execution_id, 20)
            return execution_id

        refs = ("e2e-python-one", "e2e-python-two")
        executions = await asyncio.wait_for(asyncio.gather(*(run(ref) for ref in refs)), 45)
        assert len(set(executions)) == 2

        for execution_id, own, other in zip(executions, refs, reversed(refs), strict=True):
            record = response_json(session.get(f"{OC}/execution-records/{execution_id}"))["data"]
            assert record["psop_revision"] == workflow.revision
            assert own in json.dumps(record) and other not in json.dumps(record)
            assert record["execution_id"] == execution_id and record["status"] == "success"
            events_path = f"{OC}/executions/{execution_id}/events"
            page = response_json(session.get(events_path, params={"limit": 2}))
            suffix = response_json(session.get(events_path, params={"after_cursor": page["next_cursor"]}))
            raw = [row["event"] for row in page["events"] + suffix["events"]]
            assert [int(event["seq"]) for event in raw] == list(range(1, len(raw) + 1))
            assert raw[0]["type"].endswith(".execution.started.v1")
            assert raw[0]["data"]["business_ref"] == own
            assert raw[-1]["type"].endswith(".execution.finished.v1")
            assert raw[-1]["data"]["outcome"] == "succeeded"
            assert {event["subject"] for event in raw} == {raw[0]["subject"]}
            replay = session.get(f"{OC}/executions/{execution_id}/stream",
                                 headers={"Last-Event-ID": str(page["next_cursor"])})
            assert replay.status_code == 200
            data = [json.loads(line[6:]) for line in replay.text.splitlines() if line.startswith("data: ")]
            assert data == [row["event"] for row in suffix["events"]]

            assert captured[raw[0]["subject"]]
            for batch, ack in captured[raw[0]["subject"]]:
                assert ack["execution_id"] == execution_id and ack["accepted"] == len(batch)
                duplicate = response_json(session.post("/api/v1/execution-events", json=batch, headers={
                    "Content-Type": "application/cloudevents-batch+json",
                }))
                assert duplicate["accepted"] == 0 and duplicate["duplicates"] == len(batch)
            assert response_json(session.get(f"{OC}/execution-records/{execution_id}"))["data"] == record

        reporting.close()
        assert not list(spool.rglob("*.json"))
