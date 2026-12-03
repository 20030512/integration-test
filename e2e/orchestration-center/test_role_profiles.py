"""Role authoring and confirmed dispatch on isolated Center profiles."""
import json
import secrets
from contextlib import ExitStack, asynccontextmanager
from functools import partial

import httpx
import pytest
from workflow_engine import ControlPoint

from framework.center_deployment import LocalCenter, snapshot, storage
from framework.live import OC, REGISTRY, fit, fixture_id, registry_client, required, response_json
from framework.registry_fixtures import register_peer
from framework.wire_agents import StreamingSDKHost, TaskPeer, serve_peers, task_t_content
from test_ranked_retrieval import definition

case = partial(fit, "orchestration-center")
SCOPE = "fixture/metro/circuit"
VERSION = "fit-role-release"
INSTANCE = "fit-role-instance"


class RoleControl(ControlPoint):
    async def on_task(self, request):
        return task_t_content(request.instruction)


def write_role_sources(workspace, card):
    provenance = {"package": "Synthetic FIT", "pdf": "fixture.pdf", "pdf_pages": [1]}
    catalog = workspace / "roles.json"
    catalog.write_text(json.dumps({"catalog_version": VERSION, "roles": [{
        "role_id": "fit-meter", "role_version": "1", "name": "FIT Circuit Meter",
        "description": "Measure test circuit", "source": provenance, "review_status": "approved",
        "skills": [{"skill_id": "measure", "name": "Measure", "description": "Read the test meter",
                    "source": provenance, "review_status": "approved"}],
    }]}), encoding="utf-8")
    registry = workspace / "instances.json"
    tenant, site, business_object = SCOPE.split("/")
    registry.write_text(json.dumps({"config_version": "FIT-1", "instances": [{
        "instance_id": INSTANCE, "agent_name": card["name"], "endpoint": card["supportedInterfaces"][0]["url"],
        "enabled": True, "technical_status": "passed",
        "scopes": [{"tenant": tenant, "site": site, "business_object": business_object}],
        "skills": [{"role_id": "fit-meter", "role_version": "1", "skill_id": "measure",
                    "instance_skill_id": "analysis-eval", "execution_skill": "Analysis and Evaluation"}],
    }]}), encoding="utf-8")
    return catalog, registry


def role_definition(host):
    return {
        "id": fixture_id("fit-role-psop"),
        "name": "FIT Role Circuit",
        "workflow_host": host,
        "catalog_version": VERSION,
        "steps": [{
            "name": "collect", "type": "AllSuccess",
            "subtasks": [{"agent": "fit-meter", "skill": "measure", "description": "Read the assigned meter",
                          "binding": "role", "role_version": "1"}],
            "next": [],
        }],
    }


@asynccontextmanager
async def role_center(workspace, mode, execution_mode, environment, *, catalog=True):
    token = required("REGISTRY_ACCESS_TOKEN")
    registry_url = required("REGISTRY_CENTER_URL")
    peer = TaskPeer(fixture_id("fit-role-peer"))
    host = StreamingSDKHost(fixture_id("fit-role-host"), RoleControl())
    async with serve_peers(host, peer) as cards:
        host.cards = cards[1:]
        with ExitStack() as cleanup:
            backend = cleanup.enter_context(storage(mode))
            source = snapshot(workspace)
            catalog_path, registry_path = write_role_sources(workspace, cards[1])
            config = {
                "role_execution_mode": execution_mode, "deployment_environment": environment,
                "role_catalog_path": catalog_path.as_posix() if catalog else "",
                "role_registry_path": registry_path.as_posix(), "role_execution_scope": SCOPE,
                "role_authorized_instances": INSTANCE,
            }
            with (source / "etc/conf/server.properties").open("a", encoding="utf-8") as stream:
                stream.write("\n" + "".join(f"{key}={value}\n" for key, value in config.items()))
            registry = cleanup.enter_context(registry_client(token))
            organization = fixture_id("fit-role-org")
            for item in cards:
                register_peer(registry, cleanup, REGISTRY, item, organization)
            center = LocalCenter(source, workspace / "runtime", mode, backend,
                                 AGENT_REGISTRY_URL=registry_url, REGISTRY_ACCESS_TOKEN=token,
                                 ORCH_ROLE_DISPATCH_KEY=secrets.token_hex(32))
            cleanup.callback(center.stop)
            center.start()
            center.wait_ready()
            editor = cleanup.enter_context(center.connect())
            session = center.log_in(editor)
            yield center, editor, session, host, peer


def preview(editor, identity):
    path = f"{OC}/role-execution/preview"
    return response_json(editor.post(path, json={"psop_id": identity, "scope": SCOPE,
                                                  "authorized_instance_ids": [INSTANCE]}))["data"]


async def dispatch(center, token, workflow, host, fingerprint):
    async with httpx.AsyncClient(base_url=center.base_url, timeout=25, trust_env=False,
                                 headers={"Authorization": f"Bearer {token}"}) as client:
        async with client.stream("POST", f"{OC}/role-execution/execute", json={
            "psop_id": workflow, "scope": SCOPE, "authorized_instance_ids": [INSTANCE],
            "target_agent": host, "confirm_fingerprint": fingerprint, "user_intent": "Measure my circuit",
        }) as response:
            assert response.status_code == 200
            return [json.loads(line[5:]) async for line in response.aiter_lines() if line.startswith("data:")]


def records(editor, workflow_id):
    rows = response_json(editor.get(f"{OC}/execution-records"))["data"]
    return [row for row in rows if row["psop_id"] == workflow_id]


def remove_fixtures(editor, workflow_id):
    for row in records(editor, workflow_id):
        response_json(editor.delete(f"{OC}/execution-records/{row['execution_id']}"))
    result = editor.delete(f"{OC}/workflows/{workflow_id}")
    assert result.status_code in (200, 404)


@case("FIT-orchestration-center-role-execution-001")
async def test_stale_role_preview_is_rejected_before_live_dispatch(tmp_path):
    """FIT-orchestration-center-role-execution-001: Confirm a fresh role snapshot after rejecting an outdated digest."""
    async with role_center(tmp_path, "file", "pilot", "testing") as (center, editor, token, host, peer):
        psop = role_definition(host.name)
        identity = psop["id"]
        route = f"{OC}/workflows"
        response_json(editor.post(route, json={"psop": psop}), 201)
        try:
            old = preview(editor, identity)
            assert old["can_execute"] and old["resolution_fingerprint"] and old["units"]
            assert not records(editor, identity) and not host.requests
            psop["name"] = "FIT Role Circuit Changed"
            response_json(editor.post(route, json={"psop": psop}), 201)
            rejected = await dispatch(center, token, identity, host.name, old["resolution_fingerprint"])
            assert any(item.get("data", {}).get("code") == "RESOLUTION_MISMATCH" for item in rejected)
            assert not host.requests and not peer.requests
            old_record, = records(editor, identity)
            assert old_record["status"] == "failed"
            old_detail = response_json(editor.get(f"{OC}/execution-records/{old_record['execution_id']}"))["data"]
            assert old["resolution_fingerprint"] in json.dumps(old_detail)
            fresh = preview(editor, identity)
            assert fresh["can_execute"] and fresh["resolution_fingerprint"] != old["resolution_fingerprint"]
            events = await dispatch(center, token, identity, host.name, fresh["resolution_fingerprint"])
            assert any(item["type"] == "complete" for item in events), events
            assert len(host.requests) == len(peer.requests) == 1
            complete, = [row for row in records(editor, identity) if row["status"] == "success"]
            detail = response_json(editor.get(f"{OC}/execution-records/{complete['execution_id']}"))["data"]
            assert INSTANCE in json.dumps(detail) and f"{peer.name} artifact" in json.dumps(detail)
        finally:
            remove_fixtures(editor, identity)


@case("FIT-orchestration-center-feature-configuration-003")
@pytest.mark.parametrize(("mode", "execution_mode", "environment", "code"), [
    ("file", "disabled", "testing", "MODE_DISABLED"),
    ("postgresql", "pilot", "production", "ENVIRONMENT_NOT_PERMITTED"),
    ("mysql", "pilot", "testing", None),
    ("file", "disabled", "testing", "CATALOG_VERSION_UNAVAILABLE"),
])
async def test_role_authoring_and_execution_follow_profile(mode, execution_mode, environment, code, tmp_path):
    """FIT-orchestration-center-feature-configuration-003: Gate role execution independently from role authoring."""
    no_catalog = code == "CATALOG_VERSION_UNAVAILABLE"
    async with role_center(tmp_path, mode, execution_mode, environment, catalog=not no_catalog) as (
        center, editor, token, host, peer,
    ):
        role_workflow = role_definition(host.name)
        instance_workflow = definition(fixture_id("fit-plain"))
        instances = [role_workflow["id"], instance_workflow["id"]]
        path = f"{OC}/workflows"
        try:
            response_json(editor.post(path, json={"psop": instance_workflow}), 201)
            save = editor.post(path, json={"psop": role_workflow})
            if no_catalog:
                assert code in json.dumps(response_json(save, 422))
                assert editor.get(f"{path}/{role_workflow['id']}").status_code == 404
                before = response_json(editor.get(path))["data"]
                generation = editor.post(f"{OC}/generate-psop", json={
                    "source": "intent", "input": "Measure a circuit", "binding": "role",
                    "catalog_version": VERSION,
                })
                assert code in json.dumps(response_json(generation, 422))
                assert response_json(editor.get(path))["data"] == before
            else:
                response_json(save, 201)
                result = preview(editor, role_workflow["id"])
                assert result["can_execute"] is (code is None)
                if code:
                    # Resolution remains available for diagnosis while admission is closed.
                    assert len(result["resolution_fingerprint"]) == 64
                    assert code in json.dumps(result)
                    reply = await dispatch(center, token, role_workflow["id"], host.name, "0" * 64)
                    assert code in json.dumps(reply)
                else:
                    assert result["resolution_fingerprint"]
                    reply = await dispatch(center, token, role_workflow["id"], host.name, result["resolution_fingerprint"])
                    assert any(event["type"] == "complete" for event in reply), reply
            count = int(code is None)
            assert len(host.requests) == len(peer.requests) == count
        finally:
            for identity in instances:
                remove_fixtures(editor, identity)
