"""Execute workflows while varying live event-reporting policy and delivery."""

import asyncio
import json
from contextlib import ExitStack, aclosing
from types import SimpleNamespace
from threading import Event

import httpx
from loguru import logger
from workflow_engine import BearerAuth, CenterExecutionReporting, ControlPoint, TaskResult, execute_psop, load_psop
from workflow_engine import observation
from workflow_engine.observation_content import ContentCapture

from _support import psop
from _support.callbacks import FailingDispatchStub, RecordingControlPoint
from _support.marks import case
from framework.live import OC, fixture_id, oc_client, oc_login, response_json, setting


class ReportingRun:
    def __init__(self, session, cleanup, spool):
        self.session = session
        self.cleanup = cleanup
        self.spool = spool
        self.base = setting("ORCHESTRATION_CENTER_URL")
        self.token = oc_login(session)
        self.session.headers["Authorization"] = f"Bearer {self.token}"

    async def publish(self, definition):
        workflow_id = fixture_id("fit-sdk-policy")
        stored = dict(definition, id=workflow_id, name=workflow_id)
        path = f"{OC}/workflows/{workflow_id}"
        response_json(self.session.post(f"{OC}/workflows", json={"psop": stored}), 201)
        self.cleanup.callback(self.remove, path)
        return await load_psop(self.base, workflow_id, access_token=self.token,
                               ca_certs_path=setting("OC_CA_CERT") or None)

    def remove(self, path):
        result = self.session.delete(path)
        assert result.status_code in (200, 404)
        assert self.session.get(path).status_code == 404

    def bind(self, workflow, *, capture=None, instance="default"):
        from ssl import create_default_context

        bridge = CenterExecutionReporting(
            self.base, BearerAuth(self.token), spool=self.spool / instance,
            verify=create_default_context(cafile=setting("OC_CA_CERT") or None), capture=capture,
        )
        self.cleanup.callback(bridge.close)
        reporter = bridge.for_psop(workflow)
        assert reporter is not None
        return reporter

    async def execute(self, workflow, control, reporter=None, client=None):
        completed = []
        execution_id = None

        async def finish(result, _events):
            completed.append(result)

        async with aclosing(execute_psop(
            workflow, [], control, reporter=reporter, engine_client=client, on_finish=finish,
        )) as stream:
            events = []
            async for event in stream:
                if event["type"] == "start":
                    execution_id = event["data"]["execution_id"]
                    self.cleanup.callback(self.remove, f"{OC}/execution-records/{execution_id}")
                events.append(event)
        assert execution_id and len(completed) == 1 and events[-1]["type"] == "close"
        return execution_id, events, completed[0]

    async def events(self, reporter, execution_id):
        assert await asyncio.to_thread(reporter.await_delivery, execution_id, 20)
        response = response_json(self.session.get(f"{OC}/executions/{execution_id}/events"))
        return [row["event"] for row in response["events"]]


def local_workflow():
    return {
        "workflow_host": "fit-host", "steps": [{
            "name": "summarize", "type": "SelfLoop",
            "subtasks": [{"agent": "fit-host", "skill": "echo", "description": "Summarize test work"}],
            "next": [{"step": "endNode", "condition": ""}],
        }],
    }


class LocalResult(ControlPoint):
    def __init__(self, *outputs):
        self.outputs = outputs

    async def on_self_task(self, request):
        return TaskResult.succeeded(self.outputs)


def find_event(events, kind):
    event, = [event["data"] for event in events if event["type"].endswith(f".{kind}.v1")]
    return event


@case("FIT-workflow-engine-sdk-state-sync-012", priority="P1", execution="full",
      components="orchestration-center", environment="with-workload-cluster")
async def test_observation_content_policy_excludes_unapproved_fields(case_dir):
    """FIT-workflow-engine-sdk-state-sync-012: Observe only the approved result fields."""
    marker = "observed business conclusion"
    outputs = {"result": "eligible value", "private_business": "never exported",
               "api_key": "fit-credential-value"}
    readable = marker + " Bearer fixture-sentinel"
    with oc_client() as session, ExitStack() as cleanup:
        run = ReportingRun(session, cleanup, case_dir)
        workflow = await run.publish(local_workflow())
        policies = (
            (None, "default"),
            (ContentCapture(0, ("result",)), "whitelist"),
            (ContentCapture.all(), "redaction"),
            (ContentCapture.all(content_chars=150), "trim"),
        )
        reports = {}
        for policy, instance in policies:
            reporter = run.bind(workflow, capture=policy, instance=instance)
            fixture_outputs = outputs
            if instance == "trim":
                fixture_outputs = {**outputs, "bulk": "x" * 62500}
            execution_id, _, result = await run.execute(workflow, LocalResult(readable * 12, fixture_outputs), reporter)
            assert result.success
            events = await run.events(reporter, execution_id)
            reports[instance] = find_event(events, "task.finished")
            reporter.close()

        assert marker in reports["default"]["result"]["summary"]
        assert "outputs" not in reports["default"]["result"]
        assert reports["whitelist"]["result"] == {"outputs": {"result": outputs["result"]}}
        assert "summary" not in reports["whitelist"]
        redacted = reports["redaction"]["result"]
        assert redacted["outputs"] == {key: outputs[key] for key in ("result", "private_business")}
        assert "Bearer ***" in redacted["summary"]
        assert all(secret not in json.dumps(redacted) for secret in ("fixture-sentinel", "fit-credential-value"))
        trimmed = reports["trim"]
        assert trimmed["step_ref"] == "s0" and trimmed["task_ref"] == "s0/t0"
        assert trimmed["attempt"] == 1 and trimmed["task_id"] and trimmed["outcome"] == "succeeded"
        assert len(trimmed["result"]["summary"]) <= 150
        assert trimmed["result"]["outputs"]["result"] == outputs["result"] and "bulk" not in trimmed["result"]["outputs"]
        assert not list(case_dir.rglob("*.json"))


@case("FIT-workflow-engine-sdk-state-sync-007", priority="P1", execution="full",
      components="orchestration-center", environment="with-workload-cluster")
async def test_sdk_reported_stream_resumes_from_the_last_consumed_cursor(case_dir):
    """FIT-workflow-engine-sdk-state-sync-007: Resume after a disconnected replay without repeating SDK events."""
    def frames(response):
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        cursor = None
        for line in response.iter_lines():
            if line.startswith("id:"):
                cursor = int(line.removeprefix("id:"))
            elif line.startswith("data:"):
                assert cursor is not None, line
                yield cursor, json.loads(line.removeprefix("data:"))
                cursor = None

    with oc_client() as session, ExitStack() as cleanup:
        run = ReportingRun(session, cleanup, case_dir)
        workflow = await run.publish(local_workflow())
        reporter = run.bind(workflow)
        execution_id, _, result = await run.execute(workflow, LocalResult("resume result"), reporter)
        assert result.success
        persisted = await run.events(reporter, execution_id)
        assert len(persisted) > 3
        stream_path = f"{OC}/executions/{execution_id}/stream"
        with session.stream("GET", stream_path) as started:
            reader = frames(started)
            prefix = [next(reader) for _ in range(3)]
            reader.close()
        cut = prefix[-1][0]
        with session.stream("GET", stream_path, headers={"Last-Event-ID": str(cut)}) as resumed:
            suffix = list(frames(resumed))
        ordered = prefix + suffix
        assert [cursor for cursor, _ in ordered] == list(range(1, len(persisted) + 1))
        assert [event for _, event in ordered] == persisted
        assert len({event["id"] for event in persisted}) == len(persisted)
        assert [int(event["seq"]) for event in persisted] == list(range(1, len(persisted) + 1))
        assert find_event(persisted, "execution.started")["psop_revision"] == workflow.revision
        assert find_event(persisted, "task.finished")["task_ref"] == "s0/t0"
        assert persisted[-1]["type"].endswith(".execution.finished.v1")
        assert find_event(persisted, "execution.finished")["outcome"] == "succeeded"
        duplicate = response_json(session.post("/api/v1/execution-events", json=persisted, headers={
            "Content-Type": "application/cloudevents-batch+json",
        }))
        assert duplicate["accepted"] == 0 and duplicate["duplicates"] == len(persisted)
        raw = response_json(session.get(f"/api/v1/executions/{execution_id}/events"))
        assert [row["event"] for row in raw["events"]] == persisted
        ended = session.get(stream_path, headers={"Last-Event-ID": str(len(persisted))})
        assert ended.status_code == 204 and ended.headers["X-Execution-Stream-State"] == "complete"
        reporter.close()
        assert not list(case_dir.rglob("*.json"))


@case("FIT-workflow-engine-sdk-dag-execution-009", priority="P1", execution="full")
async def test_any_success_projects_losing_task_cancellation_once(case_dir):
    """FIT-workflow-engine-sdk-dag-execution-009: Cancel the outstanding task after its sibling succeeds."""
    definition = psop.any_success_psop()
    definition["steps"] = definition["steps"][:1]
    fan = definition["steps"][0]
    fan["next"] = [{"step": "endNode", "condition": ""}]
    winner, loser = fan["subtasks"]
    winner.update(description="fast win", skill="analysis-eval")
    loser.update(description="slow pending", skill="analysis-eval")

    class OrderedTasks(FailingDispatchStub):
        async def dispatch(self, request, content, callbacks=None):
            if request.agent_name == winner["agent"]:
                await asyncio.wait_for(self.entered(loser["agent"]).wait(), timeout=5)
            return await super().dispatch(request, content, callbacks)

    with oc_client() as session, ExitStack() as cleanup:
        run = ReportingRun(session, cleanup, case_dir)
        workflow = await run.publish(definition)
        reporter = run.bind(workflow)
        dispatch = OrderedTasks()
        try:
            dispatch.gate(loser["agent"])
            execution_id, events, result = await run.execute(workflow, RecordingControlPoint(), reporter, dispatch)
        finally:
            dispatch.gate(loser["agent"]).set()
            await dispatch.close()

        assert result.success and result.error is None
        assert [item["data"]["success"] for item in events if item["type"] == "workflow_complete"] == [True]
        assert [item["agent"] for item in result.history] == [winner["agent"]]
        assert "slow pending" not in result.step_outputs["fan"]
        pending = [event for event in events if event["data"].get("agent") == loser["agent"]]
        assert [event["type"] for event in pending] == ["task_request", "task_status_changed", "task_response"]
        assert pending[1]["data"]["status"] == pending[2]["data"]["status"] == "cancelled"
        assert pending[2]["data"]["error_code"] == "workflow.cancelled"
        wire = await run.events(reporter, execution_id)
        cancelled, = [event["data"] for event in wire if event["type"].endswith(".task.finished.v1") and
                      event["data"]["task_ref"] == "s0/t1"]
        assert cancelled["outcome"] == "cancelled"
        reporter.close()


@case("FIT-workflow-engine-sdk-state-sync-010", priority="P1", execution="full",
      components="orchestration-center", environment="with-workload-cluster")
async def test_reporting_failure_variants_preserve_the_business_result(case_dir, monkeypatch):
    """FIT-workflow-engine-sdk-state-sync-010: Degrade reporting without changing execution."""
    rejected = Event()
    restore = Event()
    messages = []

    class IntermittentClient(httpx.Client):
        def post(self, url, *, json, headers, **kwargs):
            if not restore.is_set():
                rejected.set()
                return httpx.Response(503, request=httpx.Request("POST", url))
            return super().post(url, json=json, headers=headers, **kwargs)

    class BrokenBegin:
        def begin(self, *args, **kwargs):
            raise OSError("fixture reporter could not begin")

    with oc_client() as session, ExitStack() as cleanup:
        run = ReportingRun(session, cleanup, case_dir)
        workflow = await run.publish(local_workflow())
        cleanup.callback(logger.remove, logger.add(messages.append, level="WARNING"))
        control = LocalResult("business result")
        _, baseline, expected = await run.execute(workflow, control)
        assert expected.success and expected.history[0]["outputs"] == ("business result",)
        control_types = [item["type"] for item in baseline]

        def unaffected(events, result):
            assert [item["type"] for item in events] == control_types
            assert result.success and result.error is None and result.step_outputs == expected.step_outputs
            for item in ("agent", "task", "step", "status", "outputs"):
                assert result.history[0][item] == expected.history[0][item]

        _, events, result = await run.execute(workflow, control, BrokenBegin())
        unaffected(events, result)
        assert any("reporting" in str(message).lower() or "observation" in str(message).lower() for message in messages)

        original = observation._Run._translate

        def bad_translation(stream, kind, data):
            if kind == "task_status_changed":
                raise ValueError("fixture capture fault")
            return original(stream, kind, data)

        with monkeypatch.context() as patch:
            patch.setattr(observation._Run, "_translate", bad_translation)
            reporter = run.bind(workflow, instance="capture")
            execution_id, events, result = await run.execute(workflow, control, reporter)
            unaffected(events, result)
            assert find_event(await run.events(reporter, execution_id), "execution.finished")["capture_status"] == "degraded"
            reporter.close()

        with monkeypatch.context() as patch:
            patch.setattr(observation, "httpx", SimpleNamespace(
                Client=IntermittentClient, AsyncClient=httpx.AsyncClient, HTTPError=httpx.HTTPError, URL=httpx.URL,
            ))
            reporter = run.bind(workflow, instance="transport")
            try:
                execution_id, events, result = await run.execute(workflow, control, reporter)
                unaffected(events, result)
                assert await asyncio.to_thread(rejected.wait, 5)
                assert list((case_dir / "transport").rglob("*.json"))
                assert session.get(f"{OC}/execution-records/{execution_id}").status_code == 404
                restore.set()
                delivered = await run.events(reporter, execution_id)
                assert "capture_status" not in find_event(delivered, "execution.finished")
            finally:
                restore.set()
                reporter.close()
        assert not list(case_dir.rglob("*.json"))
