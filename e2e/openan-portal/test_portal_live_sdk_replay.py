"""Replay a live Task-T execution through the Portal's real Center gateway."""

import asyncio
import ssl
from contextlib import ExitStack, aclosing
from functools import partial

import pytest

from framework.live import OC, REGISTRY, fit, fixture_id, oc_client, oc_credentials
from framework.live import oc_login, registry_client, required, response_json, setting
from framework.registry_fixtures import register_peer
from test_portal_execution_replay import _open_record

case = partial(fit, "openan-portal")


def remove(session, path):
    assert session.delete(path).status_code in (200, 404)
    assert session.get(path).status_code == 404


@pytest.fixture
def live_run(tmp_path):
    center = required("ORCHESTRATION_CENTER_URL")
    registry_url = required("REGISTRY_CENTER_URL")
    registry_token = required("REGISTRY_ACCESS_TOKEN")
    pytest.importorskip("workflow_engine")
    from workflow_engine import BearerAuth, CenterExecutionReporting, ControlPoint, RegistryClient
    from workflow_engine import TaskResult, execute_psop, load_psop

    from framework.wire_agents import TaskPeer, serve_peers, task_t_content

    identity = fixture_id("fit-live-browser")
    host = fixture_id("fit-browser-host")
    worker = TaskPeer(fixture_id("fit-browser-worker"))
    remote_step, local_step = "Read circuit", "Summarize circuit"
    current_step = "Edited circuit definition"
    request_text, local_text = "Read actual circuit measurement", "FIT local aggregation"

    class HostControl(ControlPoint):
        async def on_task(self, request):
            return task_t_content(request.instruction)

        async def on_self_task(self, request):
            return TaskResult.succeeded([local_text])

    definition = {
        "id": identity, "name": identity, "workflow_host": host,
        "steps": [
            {"name": remote_step, "type": "AllSuccess",
             "subtasks": [{"agent": worker.name, "skill": "analysis-eval", "description": request_text}],
             "next": [{"step": local_step, "condition": ""}]},
            {"name": local_step, "type": "SelfLoop", "context_from": [remote_step],
             "subtasks": [{"agent": host, "skill": "sum", "description": "Summarize measurement"}],
             "next": [{"step": "endNode", "condition": ""}]},
        ],
    }
    with ExitStack() as cleanup:
        browser_api = cleanup.enter_context(oc_client())
        oc_login(browser_api)
        program = cleanup.enter_context(oc_client())
        token = response_json(program.post("/api/v1/auth/token", json=oc_credentials()))["access_token"]
        program.headers["Authorization"] = f"Bearer {token}"
        workflows = f"{OC}/workflows"
        assert response_json(browser_api.post(workflows, json={"psop": definition}), 201)["data"]["workflow_id"] == identity
        cleanup.callback(remove, browser_api, f"{workflows}/{identity}")

        async def execute():
            async with serve_peers(worker) as cards:
                registry = cleanup.enter_context(registry_client(registry_token))
                organization = fixture_id("fit-browser-org")
                register_peer(registry, cleanup, REGISTRY, cards[0], organization)
                loader = RegistryClient(registry_url, access_token=registry_token,
                                        ca_certs_path=setting("REGISTRY_CA_CERT") or None,
                                        ssl_verify=setting("REGISTRY_VERIFY_TLS", "true").lower() != "false")
                card = await loader.fetch_agent_card(worker.name, organization)
                assert card is not None and card.provider.organization == organization
                assert card.supported_interfaces[0].url == cards[0]["supportedInterfaces"][0]["url"]
                ca = setting("OC_CA_CERT") or None
                loaded = await load_psop(center, identity, access_token=token, ca_certs_path=ca)
                assert loaded.declared_host() == host and loaded.revision
                reporting = CenterExecutionReporting(center, BearerAuth(token), spool=tmp_path / "spool",
                                                     verify=ssl.create_default_context(cafile=ca))
                cleanup.callback(reporting.close)
                reporter = reporting.for_psop(loaded)
                assert reporter is not None
                execution_id = None
                completed = []
                async with aclosing(execute_psop(loaded, [card], HostControl(), reporter=reporter)) as events:
                    async for event in events:
                        if event["type"] == "start":
                            execution_id = event["data"]["execution_id"]
                            cleanup.callback(remove, browser_api, f"{OC}/execution-records/{execution_id}")
                        elif event["type"] == "workflow_complete":
                            completed.append(event["data"]["success"])
                assert execution_id and completed == [True] and len(worker.requests) == 1
                assert await asyncio.to_thread(reporter.await_delivery, execution_id, 20)
                return execution_id, loaded.revision

        execution_id, revision = asyncio.run(asyncio.wait_for(execute(), 40))
        record = response_json(browser_api.get(f"{OC}/execution-records/{execution_id}"))["data"]
        assert record["status"] == "success" and record["psop_revision"] == revision
        assert record["event_coverage"] == "complete"
        histories = record["execution_history"]
        assert [item["task_ref"] for item in histories] == ["s0/t0", "s1/t0"]
        summaries = [item["attempts"]["1"]["result"]["summary"] for item in histories]
        assert summaries[0].count(f"{worker.name} artifact") == 1
        assert local_text in summaries[1]

        changed = definition | {"steps": [
            definition["steps"][0] | {"name": current_step},
            definition["steps"][1] | {"context_from": [current_step]},
        ]}
        response_json(browser_api.post(workflows, json={"psop": changed}), 201)
        latest = response_json(program.get(f"/api/v1/orchestrate/psop/{identity}"))["data"]
        assert latest["revision"] != revision and latest["steps"][0]["name"] == current_step
        yield record, summaries, current_step


@case("FIT-openan-portal-execution-replay-002")
def test_portal_replays_live_sdk_output_from_the_frozen_revision(live_run, portal_page):
    """FIT-openan-portal-execution-replay-002: Replay SDK-reported node output after the PSOP is edited."""
    record, summaries, current_step = live_run
    base, page, expect = portal_page
    page.goto(base + "/execution")
    with page.expect_response(lambda response: response.url.endswith("/execution-records")) as history:
        page.get_by_role("button", name="History", exact=True).click()
    assert history.value.ok
    assert any(item["execution_id"] == record["execution_id"] for item in history.value.json()["data"])
    _open_record(page, record, expect)
    timeline = page.get_by_role("heading", name="Interaction", exact=True).locator("../../../..")
    for step, summary in zip(record["final_psop"]["steps"], summaries, strict=True):
        timeline.get_by_text(step["name"], exact=True).click()
        task = timeline.get_by_text(step["subtasks"][0]["description"], exact=True).locator("..")
        expect(task.get_by_text(summary, exact=True)).to_be_visible()
    expect(page.locator(".react-flow__node").get_by_text(current_step, exact=True)).to_have_count(0)
