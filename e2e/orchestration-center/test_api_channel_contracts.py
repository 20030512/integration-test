
"""Mounted API contract cases from testcases-orchestration-center.csv."""

import json
from contextlib import ExitStack
from functools import partial
from uuid import uuid4

import pytest

from framework.live import OC, fit, fixture_id, oc_credentials, oc_login, required, response_json, setting
from framework.live import oc_client as new_client

case = partial(fit, "orchestration-center")
PUBLIC = "/api/v1"


@case("FIT-orchestration-center-api-channel-005")
def test_card_management_uses_admin_session_and_preserves_registry_key():
    """FIT-orchestration-center-api-channel-005: Enforce admin mutations before forwarding to the real registry."""
    from framework.live import REGISTRY, registry_client
    from framework.registry_fixtures import _card, _change, _remove, _resource
    from framework.center_deployment import password

    auth = f"{OC}/auth"
    registry_token = required("REGISTRY_ACCESS_TOKEN")
    with new_client() as admin, new_client() as ordinary, registry_client(registry_token) as registry, ExitStack() as cleanup:
        oc_login(admin)
        flags = response_json(ordinary.get(f"{auth}/check"))["data"]
        if flags["single_account"] or not flags["registration_enabled"]:
            pytest.skip("requires a disposable SQL Center with normal account self-registration")
        user = {"username": fixture_id("fit-card-user"), "password": password()}
        registered = response_json(ordinary.post(f"{auth}/register", json=user))
        assert registered["code"] == 201
        cleanup.callback(lambda: response_json(admin.delete(f"{auth}/users/{user['username']}")))
        response_json(ordinary.post(f"{auth}/login", json=user))
        assert response_json(ordinary.get(f"{auth}/check"))["data"]["role"] == "user"

        organization = fixture_id("fit-center-cards")
        target = _card(fixture_id("fit-managed"), organization=organization)
        control = _card(fixture_id("fit-control"), organization=organization)
        for item in (target, control):
            path = _resource(REGISTRY, item)
            response_json(registry.post(f"{REGISTRY}/agent-cards", json={"agentCards": [item]}), 201)
            cleanup.callback(_remove, registry, path)
            if not response_json(registry.get(path))["agentCards"]:
                _change(registry, path, "publish", "center card fixture")
        control_path = _resource(REGISTRY, control)
        registry_path = _resource(REGISTRY, target)
        center_path = _resource(OC, target)
        center_cards = response_json(ordinary.get(f"{OC}/agent-cards"))["data"]
        assert {target["name"], control["name"]} <= {card["name"] for card in center_cards}
        original, = response_json(registry.get(registry_path))["agentCards"]
        revised = target | {"description": "updated through the orchestration admin channel"}
        assert ordinary.put(center_path, json=revised).status_code == 403
        assert ordinary.delete(center_path).status_code == 403
        assert response_json(registry.get(registry_path))["agentCards"] == [original]
        wrong_key = target | {"name": fixture_id("fit-mismatched")}
        rejected = response_json(admin.put(center_path, json=wrong_key), 400)
        assert "must match the URL path" in rejected["message"]
        assert response_json(registry.get(registry_path))["agentCards"] == [original]
        assert not response_json(registry.get(_resource(REGISTRY, wrong_key)))["agentCards"]

        assert response_json(admin.put(center_path, json=revised))["data"]["updated"] is True
        updated, = response_json(registry.get(registry_path))["agentCards"]
        assert updated["description"] == revised["description"]
        assert response_json(admin.delete(center_path))["data"]["deleted"] is True
        assert not response_json(registry.get(registry_path))["agentCards"]
        assert response_json(registry.get(control_path))["agentCards"]


def _delete(session, workflow_id):
    response = session.delete(f"{OC}/workflows/{workflow_id}")
    assert response.status_code in (200, 404)


def _use_oc_session(session, oc_client):
    if oc_client.token:
        session.cookies.set("session_token", oc_client.token)


@case("FIT-orchestration-center-workflow-template-001")
def test_imported_template_becomes_visible_only_after_save(oc_client, external_token):
    """FIT-orchestration-center-workflow-template-001: Import a template and save the PSOP draft."""
    template_id = "template_spn_cross_city_diagnosis"
    with new_client() as session, ExitStack() as cleanup:
        _use_oc_session(session, oc_client)
        external_headers = {"Authorization": f"Bearer {external_token}"}
        templates = response_json(session.get(f"{OC}/templates"))["data"]
        metadata = next(template for template in templates if template["id"] == template_id)
        assert metadata["step_count"] > 0

        def import_template():
            result = response_json(session.post(f"{OC}/templates/{template_id}/import"), 201)["data"]
            assert len(result["steps"]) == metadata["step_count"]
            return result

        first, second = import_template(), import_template()
        first_id = first["id"]
        assert first_id != second["id"]
        for draft in (first, second):
            assert session.get(f"{PUBLIC}/orchestrate/psop/{draft['id']}", headers=external_headers).status_code == 404
        revised = first
        revised["name"] = f"E2E template {first_id}"
        revised["steps"][0]["subtasks"][0]["description"] = "E2E revised task"
        result = session.post(f"{OC}/workflows", json={"psop": revised})
        if result.status_code == 201:
            cleanup.callback(_delete, session, first_id)
        assert response_json(result, 201)["data"]["workflow_id"] == first_id

        public_path = f"{PUBLIC}/orchestrate/psop/{first_id}"
        stored = response_json(session.get(public_path, headers=external_headers))["data"]
        revision = stored["revision"]
        assert len(revision) == 64 and int(revision, 16) >= 0
        frozen = response_json(session.get(public_path, params={"revision": revision}, headers=external_headers))["data"]
        for actual in (stored, frozen):
            assert actual["name"] == revised["name"]
            assert actual["steps"][0]["subtasks"][0]["description"] == "E2E revised task"
            assert [step["next"] for step in actual["steps"]] == [step["next"] for step in revised["steps"]]
        assert session.get(f"{PUBLIC}/orchestrate/psop/{second['id']}", headers=external_headers).status_code == 404
        original = import_template()
        assert original["name"] == second["name"]
        assert original["steps"] == second["steps"]

        response_json(session.delete(f"{OC}/workflows/{first_id}"))
        assert session.get(public_path, headers=external_headers).status_code == 404
        assert any(template["id"] == template_id for template in response_json(session.get(f"{OC}/templates"))["data"])


@case("FIT-orchestration-center-api-channel-004")
def test_cookie_and_programmatic_bearer_revocation():
    """FIT-orchestration-center-api-channel-004: Verify cookie and Bearer session boundaries."""
    with new_client() as web, new_client() as program, ExitStack() as cleanup:
        web_token = oc_login(web)
        check = f"{OC}/auth/check"
        workflow_id = fixture_id("channel-auth")
        public_workflow = f"{PUBLIC}/orchestrate/psop/{workflow_id}"
        assert response_json(web.get(check))["data"]["authenticated"]
        workflow = {
            "id": workflow_id, "name": workflow_id, "steps": [
                {"name": "probe", "type": "SelfLoop",
                 "subtasks": [{"agent": "e2e", "skill": "echo", "description": "test"}],
                 "next": [{"step": "endNode", "condition": ""}]}
            ]
        }
        cleanup.callback(_delete, web, workflow_id)
        response_json(web.post(f"{OC}/workflows", json={"psop": workflow}), 201)
        assert response_json(web.get(f"{OC}/workflows/{workflow_id}"))["data"]["id"] == workflow_id
        assert web.get(public_workflow).status_code == 401
        assert response_json(web.get(public_workflow, headers={
            "Authorization": f"Bearer {web_token}",
        }))["data"]["id"] == workflow_id

        issued = program.post(f"{PUBLIC}/auth/token", json=oc_credentials())
        data = response_json(issued)
        assert issued.headers["cache-control"] == "no-store"
        assert data["token_type"] == "Bearer" and data["expires_in"] > 0
        program.headers["Authorization"] = f"Bearer {data['access_token']}"
        assert response_json(program.get(public_workflow))["data"]["id"] == workflow_id
        identity = response_json(program.get(check))["data"]
        assert identity["authenticated"] and identity["username"] == oc_credentials()["username"]

        assert response_json(program.post(f"{PUBLIC}/auth/logout"))["revoked"]
        assert program.get(public_workflow).status_code == 401
        assert not response_json(program.get(check))["data"]["authenticated"]
        assert response_json(web.get(check))["data"]["authenticated"]
        cleanup.close()
        response_json(web.post(f"{OC}/auth/logout"))
        assert not response_json(web.get(check))["data"]["authenticated"]


@case("FIT-orchestration-center-execution-observation-004")
def test_scoped_ingest_dedup_and_psop_isolation(oc_client, external_token):
    """FIT-orchestration-center-execution-observation-004: Scope ingestion and isolate execution records."""
    from oc_support.observation import complete_run_batch, start_event

    # Scoped host authorizations are configured on the running center.
    sources = [(required(f"E2E_OBSERVATION_{key}_PSOP"),
                required(f"E2E_OBSERVATION_{key}_SOURCE"),
                required(f"E2E_OBSERVATION_{key}_TOKEN")) for key in ("A", "B")]
    assert sources[0][0] != sources[1][0] and sources[0][1] != sources[1][1]
    with new_client() as session, ExitStack() as cleanup:
        _use_oc_session(session, oc_client)

        def delete_record(run_id):
            path = f"{OC}/execution-records/{run_id}"
            assert session.delete(path).status_code in (200, 404)
            assert session.get(path).status_code == 404

        def send(host_token, batch, status=200):
            headers = {"Authorization": f"Bearer {host_token}",
                       "Content-Type": "application/cloudevents-batch+json"}
            return response_json(session.post(f"{PUBLIC}/execution-events", json=batch, headers=headers), status)

        results = []
        for psop_id, source, credential in sources:
            path = f"{PUBLIC}/orchestrate/psop/{psop_id}"
            revision = response_json(session.get(path, headers={
                "Authorization": f"Bearer {external_token}",
            }))["data"]["revision"]
            run_id = str(uuid4())
            reply = fixture_id("scoped-reply")
            batch = complete_run_batch(run_id, psop_id, revision, source=source, reply_text=reply)
            cleanup.callback(delete_record, run_id)
            submitted = send(credential, batch)
            assert submitted["execution_id"] == run_id and submitted["accepted"] == len(batch)
            detail_url = f"{OC}/execution-records/{run_id}"
            detail = response_json(session.get(detail_url))["data"]
            assert detail["execution_id"] == run_id and detail["psop_revision"] == revision
            assert reply in json.dumps(detail)
            results.append((credential, batch, detail_url, detail, reply))

        denied = str(uuid4())
        cleanup.callback(delete_record, denied)
        other_source, other_token = sources[1][1:]
        psop_id = sources[0][0]
        revision = results[0][3]["psop_revision"]
        error = send(other_token, [start_event(denied, psop_id, revision, source=other_source)], 403)
        assert error["code"] == "PSOP_FORBIDDEN"
        assert session.get(f"{OC}/execution-records/{denied}").status_code == 404
        for item, other in zip(results, reversed(results), strict=True):
            credential, batch, url, current, _ = item
            assert other[-1] not in json.dumps(current)
            replay = send(credential, batch)
            assert replay["accepted"] == 0 and replay["duplicates"] == len(batch)
            assert response_json(session.get(url))["data"] == current



@case("FIT-orchestration-center-api-channel-003")
@pytest.mark.asyncio
async def test_sdk_history_matches_across_channels(oc_client, external_token):
    """FIT-orchestration-center-api-channel-003: Read one execution through both history APIs."""
    import asyncio
    import ssl
    import tempfile
    from contextlib import aclosing

    pytest.importorskip("workflow_engine")
    from workflow_engine import BearerAuth, CenterExecutionReporting, ControlPoint, TaskResult, execute_psop, load_psop

    marker = fixture_id("fixed-node-reply")
    workflow_id = fixture_id("public-record")
    workflow = {
        "id": workflow_id, "name": workflow_id, "workflow_host": "e2e-host",
        "steps": [{"name": "report", "type": "SelfLoop",
                   "subtasks": [{"agent": "e2e-host", "skill": "echo", "description": "history fixture"}],
                   "next": [{"step": "endNode", "condition": ""}]}],
    }

    class HostControl(ControlPoint):
        async def on_self_task(self, request):
            return TaskResult.succeeded([marker])

    with new_client() as browser, new_client() as public, tempfile.TemporaryDirectory() as spool, ExitStack() as cleanup:
        _use_oc_session(browser, oc_client)
        public.headers["Authorization"] = f"Bearer {external_token}"
        cleanup.callback(_delete, browser, workflow_id)
        response_json(browser.post(f"{OC}/workflows", json={"psop": workflow}), 201)
        base = required("ORCHESTRATION_CENTER_URL")
        ca = setting("OC_CA_CERT") or None
        loaded = await load_psop(base, workflow_id, access_token=external_token, ca_certs_path=ca)
        reporting = CenterExecutionReporting(base, BearerAuth(external_token), spool=spool,
                                              verify=ssl.create_default_context(cafile=ca))
        execution_id = None
        try:
            reporter = reporting.for_psop(loaded)
            assert reporter is not None
            async with aclosing(execute_psop(loaded, [], HostControl(), reporter=reporter)) as events:
                async for event in events:
                    if event["type"] == "start":
                        execution_id = event["data"]["execution_id"]
                        cleanup.callback(_delete_record, browser, execution_id)
            assert execution_id and await asyncio.to_thread(reporter.await_delivery, execution_id, 20)
        finally:
            reporting.close()

        internal = f"{OC}/execution-records"
        external = f"{PUBLIC}/executions"

        def read_history(session, prefix):
            listing = response_json(session.get(prefix))["data"]
            assert sum(item["execution_id"] == execution_id for item in listing) == 1
            detail = response_json(session.get(f"{prefix}/{execution_id}"))["data"]
            assert detail["execution_id"] == execution_id and detail["psop_revision"] == loaded.revision
            assert detail["status"] == "success"
            assert marker in json.dumps(detail)
            return detail

        assert read_history(browser, internal) == read_history(public, external)
        internal_events = f"{OC}/executions/{execution_id}/events"
        external_events = f"{external}/{execution_id}/events"
        after = "0"
        terminal = 0
        while True:
            params = {"limit": 2, "after_cursor": after}
            left = response_json(browser.get(internal_events, params=params))
            right = response_json(public.get(external_events, params=params))
            assert left == right
            terminal += sum(row["event"]["type"].endswith(".execution.finished.v1") for row in left["events"])
            if not left["events"]:
                break
            assert int(left["next_cursor"]) > int(after)
            after = left["next_cursor"]
        assert terminal == 1
        for path in (external, f"{external}/{execution_id}", external_events):
            assert browser.get(path).status_code == 401
        unknown = str(uuid4())
        assert public.get(f"{external}/{unknown}").status_code == 404
        assert public.get(f"{external}/{unknown}/events").status_code == 404
        _delete_record(browser, execution_id)
        for session, prefix in ((browser, internal), (public, external)):
            assert session.get(f"{prefix}/{execution_id}").status_code == 404
            assert not any(item["execution_id"] == execution_id for item in response_json(session.get(prefix))["data"])


def _delete_record(session, run_id):
    path = f"{OC}/execution-records/{run_id}"
    assert session.delete(path).status_code in (200, 404)
    assert session.get(path).status_code == 404
