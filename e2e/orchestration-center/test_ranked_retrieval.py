"""HTTP retrieval through a test-owned catalog and real model transport."""
import json
import re
from contextlib import ExitStack
from functools import partial

from framework.live import OC, fit, fixture_id, response_json
from framework.model_fixture import chat_model
from framework.center_deployment import LocalCenter, snapshot

case = partial(fit, "orchestration-center")
PUBLIC = "/api/v1/orchestrate"


def definition(name, workflow_id=None):
    return {
        "id": workflow_id or fixture_id("fit-retrieval"),
        "name": name,
        "description": f"Test definition for {name}",
        "workflow_host": "fit-host",
        "steps": [{
            "name": "summarize",
            "type": "SelfLoop",
            "subtasks": [{"agent": "fit-host", "skill": "echo", "description": f"Echo {name}."}],
            "next": [{"step": "endNode", "condition": ""}],
        }],
    }


def store(session, cleanup, workflows):
    for workflow in workflows:
        response_json(session.post(f"{OC}/workflows", json={"psop": workflow}), 201)
        cleanup.callback(remove, session, workflow["id"])


def remove(session, identity):
    path = f"{OC}/workflows/{identity}"
    assert session.delete(path).status_code in (200, 404)
    assert session.get(path).status_code == 404


def ranker(intent, ranked_names):
    def reply(messages):
        prompt = messages[-1]["content"]
        task = prompt.split("## User Intent\n", 1)[1].split("\n\n", 1)[0]
        available = prompt.split("## Available PSOP Workflows\n", 1)[1].split("\n\n## Selection Criteria", 1)[0]
        assert all(name in available for name in ranked_names)
        count = int(re.search(r"select the top (\d+)", prompt, re.I).group(1))
        return json.dumps(ranked_names[:count] if task == intent else [])
    return reply


@case("FIT-orchestration-center-workflow-query-002")
def test_model_ranks_catalog_and_returns_empty_for_an_unmatched_intent(tmp_path):
    """FIT-orchestration-center-workflow-query-002: Rank the live PSOP catalog and preserve graph identity in detail reads."""
    first, second = [definition(f"{mode} incident triage") for mode in ("access", "backbone")]
    ranked = [second, first]
    intent = "diagnose the backbone incident before checking access"
    reply = ranker(intent, [row["name"] for row in ranked])
    with ExitStack() as cleanup:
        model_env, calls = cleanup.enter_context(chat_model(tmp_path / "models.yml", reply))
        deployment = LocalCenter(snapshot(tmp_path), tmp_path / "runtime", "file", **model_env)
        cleanup.callback(deployment.stop)
        deployment.start()
        deployment.wait_ready()
        editor = cleanup.enter_context(deployment.connect())
        external = cleanup.enter_context(deployment.connect())
        deployment.log_in(editor)
        deployment.log_in(external, external=True)
        store(editor, cleanup, [first, second])
        samples = [(intent, ranked), ("write a cookbook", [])]
        for task, expected_workflows in samples:
            public = response_json(external.post(f"{PUBLIC}/search", json={"intent": task, "top_n": 2}))["data"]
            internal = response_json(editor.post(f"{OC}/retrieve-topn-by-intent", json={
                "user_intent": task, "top_n": 2,
            }))["data"]
            keys = [(row["id"], row["name"]) for row in expected_workflows]
            for records in (public, internal):
                assert [(row["workflow_id"], row["name"]) for row in records] == keys
        detail = response_json(external.get(f"{PUBLIC}/psop/{ranked[0]['id']}"))["data"]
        assert detail["steps"] == response_json(editor.get(f"{OC}/workflows/{detail['id']}"))["data"]["steps"]
        expected_task, = ranked[0]["steps"][0]["subtasks"]
        actual_task, = detail["steps"][0]["subtasks"]
        assert {field: actual_task[field] for field in expected_task} == expected_task
        assert len(calls) == 4


@case("FIT-orchestration-center-api-channel-002")
async def test_ranked_execute_and_direct_dispatch_have_distinct_start_contracts(tmp_path):
    """FIT-orchestration-center-api-channel-002: Select a saved PSOP or dispatch raw intent for host-side loading."""
    import httpx
    from workflow_engine import BearerAuth, ControlPoint, load_psop

    from framework.live import REGISTRY, registry_client, required
    from framework.registry_fixtures import register_peer
    from framework.wire_agents import StreamingSDKHost, TaskPeer, serve_peers, task_t_content

    match = "Inspect the backbone circuit"
    unmatched = "Recommend a cookbook"

    class HostControl(ControlPoint):
        async def on_task(self, request):
            return task_t_content(request.instruction)

    worker = TaskPeer(fixture_id("fit-ranked-worker"))
    host = StreamingSDKHost(fixture_id("fit-ranked-host"), HostControl())
    workflow = definition("FIT Ranked Circuit")
    workflow["workflow_host"] = host.name
    workflow["steps"][0].update(type="AllSuccess", subtasks=[{
        "agent": worker.name, "skill": "analysis-eval", "description": "Collect diagnostics",
    }])
    registry_url = required("REGISTRY_CENTER_URL")
    registry_token = required("REGISTRY_ACCESS_TOKEN")
    async with serve_peers(host, worker) as cards:
        host.cards = cards[1:]
        with ExitStack() as cleanup:
            registry = cleanup.enter_context(registry_client(registry_token))
            organization = fixture_id("fit-ranked-org")
            for card in cards:
                register_peer(registry, cleanup, REGISTRY, card, organization)
            model_env, calls = cleanup.enter_context(chat_model(tmp_path / "model.yml", ranker(match, [workflow["name"]])))
            center = LocalCenter(snapshot(tmp_path), tmp_path / "runtime", "file",
                                 AGENT_REGISTRY_URL=registry_url, REGISTRY_ACCESS_TOKEN=registry_token, **model_env)
            cleanup.callback(center.stop)
            center.start()
            center.wait_ready()
            editor = cleanup.enter_context(center.connect())
            program = cleanup.enter_context(center.connect())
            center.log_in(editor)
            token = center.log_in(program, external=True)

            loaded = []

            async def resolve(message):
                assert not any(key.startswith("__orch_psop") for key in message.get("metadata", {}))
                assert "Delegate selection to the host" in json.dumps(message)
                loaded.append(workflow["id"])
                return await load_psop(center.base_url, workflow["id"], auth_provider=BearerAuth(token))

            host.resolve = resolve
            store(editor, cleanup, [workflow])
            list_path = f"{OC}/workflows"
            baseline = response_json(editor.get(list_path))["data"]
            record_list = f"{OC}/execution-records"
            before = {item["execution_id"] for item in response_json(editor.get(record_list))["data"]}

            def delete_records():
                for item in response_json(editor.get(record_list))["data"]:
                    if item["execution_id"] not in before:
                        assert editor.delete(f"{record_list}/{item['execution_id']}").status_code in (200, 404)
            cleanup.callback(delete_records)

            for task, expected in ((match, True), (unmatched, False)):
                detail = response_json(editor.post(f"{OC}/retrieve-by-intent", json={"user_intent": task}))["data"]
                choices = response_json(editor.post(f"{OC}/retrieve-topn-by-intent", json={"user_intent": task}))["data"]
                listed = response_json(program.post(f"{PUBLIC}/search", json={"intent": task}))["data"]
                if expected:
                    assert detail["id"] == workflow["id"] and detail["steps"]
                    assert [item["workflow_id"] for item in choices] == [workflow["id"]]
                    assert listed == choices
                else:
                    assert detail is None and choices == listed == []

            async with httpx.AsyncClient(base_url=center.base_url, timeout=30, trust_env=False,
                                         headers={"Authorization": f"Bearer {token}"}) as caller:
                async def sse(method, path, **kwargs):
                    async with caller.stream(method, path, **kwargs) as response:
                        assert response.status_code == 200
                        return [json.loads(line[5:]) async for line in response.aiter_lines() if line.startswith("data:")]

                accepted = await sse("POST", f"{PUBLIC}/execute", json={"task": match})
                assert sum(event["type"] == "complete" for event in accepted) == 1
                assert len(host.requests) == len(worker.requests) == 1
                metadata = host.requests[0]["metadata"]
                assert metadata["__orch_psop_id__"] == workflow["id"]
                assert json.loads(metadata["__orch_psop__"])["id"] == workflow["id"]
                rejected = await sse("POST", f"{PUBLIC}/execute", json={"task": unmatched})
                assert any(event.get("data", {}).get("code") == "PSOP_NOT_FOUND" for event in rejected)
                assert len(host.requests) == len(worker.requests) == 1
                count = len(calls)
                direct = await sse("GET", f"{OC}/dispatch", params={
                    "intent": "Delegate selection to the host", "agent_name": host.name,
                })
                assert sum(event["type"] == "complete" for event in direct) == 1, direct
                assert len(host.requests) == len(worker.requests) == 2
                assert loaded == [workflow["id"]] and len(calls) == count
                assert any(f"{worker.name} artifact" in json.dumps(event) for event in direct)
            assert response_json(editor.get(list_path))["data"] == baseline
