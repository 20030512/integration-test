"""Generate PSOPs through public and internal authoring APIs and verify stored artifacts."""
import asyncio
import json
from contextlib import ExitStack, aclosing, asynccontextmanager
from functools import partial
from threading import Event
from time import monotonic

import pytest
from workflow_engine import BearerAuth, CenterExecutionReporting, ControlPoint, TaskResult, execute_psop, load_psop

from framework.center_deployment import LocalCenter, SUPPORTED_MODES, snapshot, storage
from framework.live import OC, REGISTRY, fit, fixture_id, registry_client, required, response_json
from framework.model_fixture import chat_model
from framework.registry_fixtures import register_peer
from framework.wire_agents import TaskPeer, serve_peers, task_t_content

case = partial(fit, "orchestration-center")
PUBLIC = "/api/v1/orchestrate"
PROCEDURE = "Collect the circuit measurement. Summarize it for the operator."
INTRO = "### Procedure\n1. Collect the circuit measurement.\n2. Summarize it for the operator."


class GenerationControl(ControlPoint):
    async def on_task(self, request):
        return task_t_content(request.instruction)

    async def on_self_task(self, request):
        return TaskResult.succeeded(["FIT aggregated generated workflow"])


def solution_package():
    fitz = pytest.importorskip("fitz")
    with fitz.open() as document:
        page = document.new_page()
        page.insert_text((50, 45), "5. Interaction Flow")
        page.insert_text((50, 80), PROCEDURE)
        document.set_toc([[1, "5. Interaction Flow", 1]])
        return document.tobytes()


def model_for(host, worker):
    def reply(messages):
        prompt = messages[-1]["content"]
        if "## Available capabilities\n" not in prompt:
            assert "Interaction Flow" in prompt or "Collect the circuit measurement" in prompt
            return INTRO
        raw = prompt.split("## Available capabilities\n", 1)[1].split("\n\n## PSOP Format Specification", 1)[0]
        cards = {item["name"]: item for item in json.loads(raw)}
        task_tokens = {name: cards[name]["skills"][0]["skill"] for name in (host, worker)}
        step = [{
            "name": "collect", "type": "AllSuccess",
            "subtasks": [{"agent": "catalog", "skill": task_tokens[worker], "description": "Read the circuit"}],
            "next": [{"step": "report", "condition": ""}],
        }, {
            "name": "report", "type": "SelfLoop", "layer": 1, "context_from": ["collect"],
            "subtasks": [{"agent": "catalog", "skill": task_tokens[host], "description": "Summarize measurements"}],
            "next": [],
        }]
        if "FIT_INVALID_MODEL" in prompt:
            step[0]["subtasks"][0]["skill"] = "s999999"
        return json.dumps({"name": "FIT Generated Workflow", "workflow_host": host, "steps": step})

    return reply


@asynccontextmanager
async def isolated_generator(workspace, mode):
    registry_url = required("REGISTRY_CENTER_URL")
    registry_token = required("REGISTRY_ACCESS_TOKEN")
    names = [fixture_id("fit-generation-host"), fixture_id("fit-generation-worker")]
    host, worker = (TaskPeer(name) for name in names)
    async with serve_peers(host, worker) as cards, aclosing_context(workspace, mode, registry_url,
                                                                  registry_token, names, cards) as resources:
        yield resources, worker, cards


@asynccontextmanager
async def aclosing_context(workspace, mode, registry_url, registry_token, names, cards):
    with ExitStack() as cleanup:
        database = cleanup.enter_context(storage(mode))
        source = snapshot(workspace)
        environment, requests = cleanup.enter_context(chat_model(workspace / "models.yml", model_for(*names)))
        registry = cleanup.enter_context(registry_client(registry_token))
        organization = fixture_id("fit-generation-org")
        for card in cards:
            register_peer(registry, cleanup, REGISTRY, card, organization)
        deployment = LocalCenter(source, workspace / "runtime", mode, database,
                                 AGENT_REGISTRY_URL=registry_url, REGISTRY_ACCESS_TOKEN=registry_token,
                                 **environment)
        cleanup.callback(deployment.stop)
        deployment.start()
        deployment.wait_ready()
        editor = cleanup.enter_context(deployment.connect())
        client = cleanup.enter_context(deployment.connect())
        deployment.log_in(editor)
        token = deployment.log_in(client, external=True)
        yield deployment, editor, client, token, requests, names


def delete_if_active(session, path):
    assert session.delete(path).status_code in (200, 404)


def track_workflow(cleanup, editor, response, status=200):
    data = response_json(response, status)["data"]
    cleanup.callback(delete_if_active, editor, f"{OC}/workflows/{data['id']}")
    return data


def verify_workflow(editor, program, data, names):
    path = f"{PUBLIC}/psop/{data['id']}"
    live = response_json(program.get(path))["data"]
    assert len(live["revision"]) == 64 and all(char in "0123456789abcdef" for char in live["revision"])
    assert live["workflow_host"] == names[0]
    assert [step["name"] for step in live["steps"]] == ["collect", "report"]
    assert [step["subtasks"][0]["agent"] for step in live["steps"]] == [names[1], names[0]]
    assert all(step["subtasks"][0]["skill"] == "Analysis and Evaluation" for step in live["steps"])
    assert response_json(editor.get(f"{OC}/workflows/{data['id']}"))["data"]["steps"] == live["steps"]
    return live


def upload(editor, target, pdf_name, payload, **data):
    return editor.post(target, data=data, files={"file": (pdf_name, payload, "application/pdf")})


@case("FIT-orchestration-center-workflow-generation-001")
async def test_generated_psops_execute_once_with_real_endpoint_and_report(tmp_path):
    """FIT-orchestration-center-workflow-generation-001: Generate from intent, preflow and PDF and run each loaded revision once."""
    async with isolated_generator(tmp_path, "file") as (resources, worker, cards):
        deployment, editor, program, token, requests, names = resources
        route = f"{OC}/generate-psop"
        pdf = fixture_id("fit-generation") + ".pdf"
        package = f"{OC}/solution-packages/{pdf}"
        with ExitStack() as cleanup:
            generated = []
            for source, value in (("intent", PROCEDURE), ("preflow", {"name": "source flow", "steps_md": INTRO})):
                generated.append(track_workflow(cleanup, editor, editor.post(route, json={
                    "source": source, "input": value, "name": fixture_id(source),
                })))
            cleanup.callback(delete_if_active, editor, package)
            generated.append(track_workflow(cleanup, editor, upload(editor, route, pdf, solution_package(), source="spg_pdf")))
            assert response_json(editor.get(package))["data"]["workflow_id"] == generated[-1]["id"]
            reporter_session = CenterExecutionReporting(deployment.base_url, BearerAuth(token), spool=tmp_path / "spool")
            cleanup.callback(reporter_session.close)
            for count, data in enumerate(generated, start=1):
                current = verify_workflow(editor, program, data, names)
                workflow = await load_psop(deployment.base_url, data["id"], access_token=token)
                reporter = reporter_session.for_psop(workflow)
                assert reporter is not None and workflow.revision == current["revision"]
                async with aclosing(execute_psop(workflow, cards[1:], GenerationControl(), reporter=reporter)) as events:
                    observed = [event async for event in events]
                identity = observed[0]["data"]["execution_id"]
                record_path = f"{OC}/execution-records/{identity}"
                cleanup.callback(delete_if_active, editor, record_path)
                assert len(worker.requests) == count and observed[-2]["type"] == "complete"
                assert await asyncio.to_thread(reporter.await_delivery, identity, 20)
                stored = response_json(editor.get(record_path))["data"]
                assert stored["execution_id"] == identity and stored["status"] == "success"
                assert stored["psop_id"] == workflow.id and stored["psop_revision"] == workflow.revision
                assert worker.name + " artifact" in json.dumps(stored)
            assert sum("## Available capabilities" in item["messages"][-1]["content"] for item in requests) == 3


@case("FIT-orchestration-center-workflow-generation-002")
async def test_invalid_generation_is_never_saved_or_dispatched(tmp_path):
    """FIT-orchestration-center-workflow-generation-002: Reject invalid inputs, role catalog versions and model bindings."""
    async with isolated_generator(tmp_path, "file") as (resources, worker, _):
        _, editor, _, _, calls, _ = resources
        workflows = f"{OC}/workflows"
        route = f"{OC}/generate-psop"
        before = response_json(editor.get(workflows))["data"]
        cases = [
            ({"source": "preflow", "input": {"name": "malformed"}}, "invalid"),
            ({"source": "intent", "input": PROCEDURE, "binding": "role", "catalog_version": "fit-missing"}, "catalog"),
            ({"source": "intent", "input": "FIT_INVALID_MODEL " + PROCEDURE}, "catalog skill reference"),
        ]
        for payload, fragment in cases:
            error = response_json(editor.post(route, json=payload), 422)
            assert fragment in json.dumps(error).lower()
            assert not isinstance(error.get("data"), dict) or "id" not in error["data"]
        assert len(calls) == 2
        assert response_json(editor.get(workflows))["data"] == before and not worker.requests


@case("FIT-orchestration-center-api-channel-001")
async def test_public_sop_and_intent_share_the_internal_published_catalog(tmp_path):
    """FIT-orchestration-center-api-channel-001: Author with public credentials and verify through both entry points."""
    async with isolated_generator(tmp_path, "file") as (resources, _, _):
        deployment, editor, program, _, calls, names = resources
        parsed_name = fixture_id("fit-parse") + ".pdf"
        package = f"{OC}/solution-packages/{parsed_name}"
        with ExitStack() as cleanup:
            baseline = response_json(editor.get(f"{OC}/workflows"))["data"]
            sop = f"{PUBLIC}/sop"
            intent = f"{PUBLIC}/intent"
            requests = [
                program.post(sop, json={"name": fixture_id("fit-sop-json"), "sop_content": PROCEDURE}),
                program.post(sop, files={"file": (fixture_id("fit-sop-upload") + ".txt", PROCEDURE, "text/plain")}),
                program.post(intent, json={"name": fixture_id("fit-intent"), "intent": PROCEDURE}),
            ]
            persisted = [track_workflow(cleanup, editor, response, 201) for response in requests]
            with deployment.connect() as anonymous:
                assert anonymous.post(intent, json={"intent": PROCEDURE}).status_code == 401
            assert program.post(intent, json={"intent": ""}).status_code == 422
            parsed = response_json(upload(editor, f"{OC}/parse-pdf", parsed_name, solution_package()))["data"]
            cleanup.callback(delete_if_active, editor, package)
            assert parsed["name"] == parsed_name and "Collect the circuit measurement" in parsed["steps_md"]
            assert response_json(editor.get(package))["data"]["chapter_count"] == 1
            for workflow in persisted:
                verify_workflow(editor, program, workflow, names)
            new_ids = {row["workflow_id"] for row in response_json(editor.get(f"{OC}/workflows"))["data"]} - {
                row["workflow_id"] for row in baseline
            }
            assert new_ids == {workflow["id"] for workflow in persisted}
            assert len(calls) == 4


def wait_report(editor, report_path):
    deadline = monotonic() + 20
    while monotonic() < deadline:
        status = response_json(editor.get(report_path))["data"]
        if "report" in status:
            assert status["status"] == "completed", status
            return status["report"]
        assert status["status"] in ("queued", "preparing", "running", "completed"), status
        Event().wait(.1)
    pytest.fail("Sandbox report did not reach its terminal state")


@case("FIT-orchestration-center-storage-backend-001")
@pytest.mark.parametrize("mode", SUPPORTED_MODES)
async def test_packages_workflows_templates_and_reports_survive_backend_restart(mode, tmp_path):
    """FIT-orchestration-center-storage-backend-001: Persist and re-open authoring and Sandbox data on every supported store."""
    async with isolated_generator(tmp_path, mode) as (resources, _, _):
        deployment, editor, program, _, _, names = resources
        pdf = fixture_id("fit-persist") + ".pdf"
        package = f"{OC}/solution-packages/{pdf}"
        with ExitStack() as cleanup:
            cleanup.callback(delete_if_active, editor, package)
            workflow = track_workflow(cleanup, editor, upload(
                editor, f"{OC}/generate-psop", pdf, solution_package(), source="spg_pdf",
            ))
            identity = workflow["id"]
            before = verify_workflow(editor, program, workflow, names)
            assert response_json(editor.get(package))["data"]["workflow_id"] == identity
            scoped = {"template_id": "FIT-scoped", "workflow_id": identity, "step": "collect",
                      "subtask_index": 0, "response_text": "FIT scoped collect output"}
            templates = f"{OC}/sandbox/templates/{identity}"
            assert response_json(editor.put(templates, json=[scoped]))["data"]["template_count"] == 1
            cleanup.callback(editor.put, templates, json=[])
            saved_templates = response_json(editor.get(templates))["data"]
            started = response_json(editor.post(f"{OC}/sandbox/{identity}/run", json={
                "scenario": "success", "lang": "en", "templates": saved_templates,
            }), 202)["data"]
            report_id = started["verification_id"]
            report_path = f"{OC}/sandbox/verifications/{report_id}"
            cleanup.callback(delete_if_active, editor, report_path)
            report = wait_report(editor, report_path)
            assert report["workflow_id"] == identity and report["verdict"] in {"pass", "warning"}, report
            interaction = next(row for row in report["stub_interactions"] if row["step"] == "collect")
            assert interaction["template_id"] == scoped["template_id"]
            assert interaction["response_text"] == scoped["response_text"]

            evidence = {"sandbox_reports": report_id, "sandbox_templates": identity}
            if deployment.database:
                assert deployment.database.query("SELECT id FROM psop WHERE id=%s", (identity,)) == [(identity,)]
                for namespace, key in evidence.items():
                    rows = deployment.database.query(
                        "SELECT payload FROM orchestration_documents WHERE namespace=%s AND document_key=%s",
                        (namespace, key),
                    )
                    assert len(rows) == 1
                assert deployment.database.query(
                    "SELECT document_key FROM orchestration_documents WHERE namespace=%s AND document_key=%s",
                    ("solution_packages", pdf.removesuffix(".pdf")),
                )
            else:
                for folder, key in (("psop", identity), ("sandbox/reports", report_id), ("sandbox/templates", identity)):
                    assert list((deployment.root / f"workflow_storage/{folder}").glob(f"*{key}*.json"))
                assert any(pdf in path.read_text(encoding="utf-8") for path in
                           (deployment.root / "solution_packages").glob("*.json"))

            deployment.stop()
            deployment.start()
            deployment.wait_ready()
            deployment.log_in(editor)
            deployment.log_in(program, external=True)
            assert verify_workflow(editor, program, workflow, names)["revision"] == before["revision"]
            assert response_json(editor.get(package))["data"]["workflow_id"] == identity
            assert response_json(editor.get(templates))["data"][0]["template_id"] == scoped["template_id"]
            assert response_json(editor.get(report_path))["data"]["report"] == report
            assert response_json(editor.delete(report_path))["data"]["deleted"] == report_id
            assert editor.get(report_path).status_code == 404
