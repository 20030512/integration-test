"""Restart and configuration tests against the real Center startup entry point."""

import asyncio
import sqlite3
from contextlib import ExitStack, aclosing, closing
from functools import partial
from types import SimpleNamespace

import httpx
import pytest

from framework.live import OC, REGISTRY, fit, fixture_id, registry_client, required, response_json, setting, sse_data
from framework.center_deployment import DatabaseGate, LocalCenter, SUPPORTED_MODES, password, snapshot, storage

case = partial(fit, "orchestration-center")
INGEST = "/api/v1/execution-events"
BATCH = "application/cloudevents-batch+json"


@pytest.fixture
def center_source(tmp_path):
    return snapshot(tmp_path)


def save_draft(session, workflow_id, agent):
    draft = {"id": workflow_id, "name": workflow_id, "steps": [{
        "name": "diagnose", "type": "AllSuccess",
        "subtasks": [{"agent": agent, "skill": "analysis-eval", "description": "Read status"}],
        "next": [{"step": "endNode", "condition": ""}],
    }]}
    return response_json(session.post(f"{OC}/workflows", json={"psop": draft}), 201)


def assert_observation_storage(center, execution_id, event_count):
    query = "SELECT COUNT(*) FROM observation_events WHERE run_id = "
    if center.database is None:
        databases = list(center.root.rglob("execution_observation.sqlite3"))
        assert len(databases) == 1
        with closing(sqlite3.connect(databases[0].as_uri() + "?mode=ro", uri=True)) as database:
            count, = database.execute(query + "?", (execution_id,)).fetchone()
    else:
        assert not list(center.root.rglob("execution_observation.sqlite3"))
        (count,), = center.database.query(query + "%s", (execution_id,))
    assert count == event_count


@case("FIT-orchestration-center-storage-backend-002")
@pytest.mark.parametrize("mode", SUPPORTED_MODES)
async def test_observation_survives_restart_and_deduplicates(mode, center_source, tmp_path, monkeypatch):
    """FIT-orchestration-center-storage-backend-002: Replay the same SDK run after restart."""
    from workflow_engine import BearerAuth, CenterExecutionReporting, ControlPoint, RegistryClient, execute_psop, load_psop
    from workflow_engine import observation

    from framework.wire_agents import TaskPeer, serve_peers, task_t_content

    class Control(ControlPoint):
        async def on_task(self, request):
            return task_t_content(request.instruction)

    accepted_batches = []

    class RecordingClient(httpx.Client):
        def post(self, url, *, json, headers, **kwargs):
            result = super().post(url, json=json, headers=headers, **kwargs)
            if result.is_success:
                accepted_batches.append(json)
            return result

    monkeypatch.setattr(observation, "httpx", SimpleNamespace(
        Client=RecordingClient, AsyncClient=httpx.AsyncClient, HTTPError=httpx.HTTPError, URL=httpx.URL,
    ))
    workflow_id, org = fixture_id("fit-restart"), fixture_id("fit-restart")
    worker = TaskPeer(fixture_id("fit-task"))
    registry_url = required("REGISTRY_CENTER_URL")
    registry_token = required("REGISTRY_ACCESS_TOKEN")

    with storage(mode) as backend, ExitStack() as cleanup, registry_client(registry_token) as registry:
        center = LocalCenter(center_source, tmp_path / "deployment", mode, backend)
        cleanup.callback(center.stop)
        center.start()
        center.wait_ready()
        async with serve_peers(worker) as cards:
            card, = cards
            card["provider"] = {"organization": org, "url": "https://example.invalid/"}
            card_path = f"{REGISTRY}/agent-cards/{org}/{worker.name}"
            response_json(registry.post(f"{REGISTRY}/agent-cards", json={"agentCards": [card]}), 201)
            try:
                if not response_json(registry.get(card_path))["agentCards"]:
                    response_json(registry.post(f"{card_path}/publish", json={"remark": "FIT storage peer"}))
                candidate = await RegistryClient(
                    registry_url, access_token=registry_token,
                    ssl_verify=setting("REGISTRY_VERIFY_TLS", "true").lower() != "false",
                    ca_certs_path=setting("REGISTRY_CA_CERT") or None,
                    client_cert_path=setting("REGISTRY_CLIENT_CERT") or None,
                    client_key_path=setting("REGISTRY_CLIENT_KEY") or None,
                ).fetch_agent_card(worker.name, org)
                assert candidate is not None
                with center.connect() as admin, center.connect() as host:
                    center.log_in(admin)
                    token = center.log_in(host, external=True)
                    save_draft(admin, workflow_id, worker.name)
                    workflow = await load_psop(center.base_url, workflow_id, access_token=token)
                    reporting = CenterExecutionReporting(center.base_url, BearerAuth(token), spool=tmp_path / "spool")
                    try:
                        reporter = reporting.for_psop(workflow)
                        assert reporter is not None and workflow.revision
                        async with aclosing(execute_psop(workflow, [candidate], Control(), reporter=reporter)) as stream:
                            result = [event async for event in stream]
                        execution_id = result[0]["data"]["execution_id"]
                        assert result[-2]["type"] == "complete" and len(worker.requests) == 1
                        assert await asyncio.to_thread(reporter.await_delivery, execution_id, 20)
                    finally:
                        reporting.close()

                    record_url = f"{OC}/execution-records/{execution_id}"
                    detail = response_json(admin.get(record_url))["data"]
                    assert detail["psop_revision"] == workflow.revision and detail["status"] == "success"
                    assert f"{worker.name} artifact" in detail["execution_history"][0]["result"]["summary"]
                    event_url = f"/api/v1/executions/{execution_id}/events"
                    raw = response_json(host.get(event_url))
                    saved = response_json(host.get(event_url, params={"limit": 2}))
                    assert len(saved["events"]) == 2
                    assert_observation_storage(center, execution_id, len(raw["events"]))

                center.stop()
                center.start()
                center.wait_ready()
                with center.connect() as admin, center.connect() as host:
                    center.log_in(admin)
                    center.log_in(host, external=True)
                    replay_url = f"{OC}/executions/{execution_id}/stream"
                    after = saved["next_cursor"]
                    with admin.stream("GET", replay_url, headers={"Last-Event-ID": str(after)}) as response:
                        assert list(sse_data(response)) == [row["event"] for row in raw["events"][2:]]
                    for batch in accepted_batches:
                        ack = response_json(host.post(INGEST, json=batch, headers={"Content-Type": BATCH}))
                        assert ack["accepted"] == 0 and ack["duplicates"] == len(batch)
                    assert response_json(host.get(event_url)) == raw
                    assert response_json(admin.get(record_url))["data"] == detail
                    for kind in ("started", "finished"):
                        assert sum(item["event"]["type"].endswith(f".execution.{kind}.v1")
                                   for item in raw["events"]) == 1
                    response_json(admin.delete(record_url))
                    response_json(admin.delete(f"{OC}/workflows/{workflow_id}"))
                    assert admin.get(record_url).status_code == 404
                    assert host.get(f"/api/v1/orchestrate/psop/{workflow_id}").status_code == 404
            finally:
                response_json(registry.delete(card_path))


@case("FIT-orchestration-center-feature-configuration-005")
@pytest.mark.parametrize("mode", SUPPORTED_MODES)
@pytest.mark.parametrize("enabled", [False, True], ids=["off", "on"])
def test_registration_gate_requires_a_user_store(mode, enabled, center_source, tmp_path):
    """FIT-orchestration-center-feature-configuration-005: Gate registration on switch and storage."""
    properties = center_source / "etc/conf/server.properties"
    with properties.open("a", encoding="utf-8") as stream:
        stream.write(f"\nauth.register.enabled={str(enabled).lower()}\n")
    with storage(mode) as backend, ExitStack() as cleanup:
        center = LocalCenter(center_source, tmp_path / "deployment", mode, backend)
        cleanup.callback(center.stop)
        center.start()
        center.wait_ready()
        payload = {"username": fixture_id("fit-user"), "password": password()}
        can_register = enabled and mode != "file"
        auth_url = f"{OC}/auth"
        with center.connect() as admin, center.connect() as user:
            assert response_json(user.get(f"{auth_url}/check"))["data"]["registration_enabled"] is can_register
            assert center.log_in(admin)
            registration = user.post(f"{auth_url}/register", json=payload)
            if not can_register:
                assert response_json(registration, 403)["message"] == "Self-registration is disabled"
                return
            assert response_json(registration)["code"] == 201
            try:
                assert response_json(user.post(f"{auth_url}/login", json=payload))["data"]["role"] == "user"
                assert response_json(user.get(f"{auth_url}/check"))["data"]["username"] == payload["username"]
                assert user.post(f"{auth_url}/register", json=payload).status_code == 409
            finally:
                response_json(admin.delete(f"{auth_url}/users/{payload['username']}"))
            assert user.post(f"{auth_url}/login", json=payload).status_code == 401


@case("FIT-orchestration-center-storage-deployment-001")
@pytest.mark.parametrize("mode", ["unconfigured", *SUPPORTED_MODES])
def test_storage_startup_and_sql_outage_fail_closed(mode, center_source, tmp_path):
    """FIT-orchestration-center-storage-deployment-001: Reject invalid startup and show database outages."""
    with ExitStack() as cleanup:
        if mode in ("unconfigured", "file"):
            center = LocalCenter(center_source, tmp_path / "bad-startup", mode,
                                 ORCH_DEPLOYMENT_MODE="cluster")
            cleanup.callback(center.stop)
            center.start()
            log = center.expect_startup_failure().lower()
            if mode == "unconfigured":
                assert "persistence_mode" in log and "unconfigured" in log
            else:
                assert "cluster" in log and "file" in log
            assert not list((center.root / "workflow_storage").rglob("*.json"))
            return

        backend = cleanup.enter_context(storage(mode))
        empty = "public" if mode == "postgresql" else backend.db_name
        tables = "SELECT table_name FROM information_schema.tables WHERE table_schema=%s"
        assert not backend.query(tables, (empty,))
        uninitialized = LocalCenter(center_source, tmp_path / "uninitialized", mode, backend,
                                    ORCH_DEPLOYMENT_MODE="cluster")
        cleanup.callback(uninitialized.stop)
        uninitialized.start()
        assert "run the storage migration before cluster startup" in uninitialized.expect_startup_failure().lower()
        assert not backend.query(tables, (empty,))
        uninitialized.stop()

        gate = cleanup.enter_context(DatabaseGate((backend.host, backend.port)))
        prefix = "POSTGRES" if mode == "postgresql" else "MYSQL"
        center = LocalCenter(center_source, tmp_path / "single", mode, backend,
                             **{f"{prefix}_HOST": "127.0.0.1", f"{prefix}_PORT": str(gate.port)})
        cleanup.callback(center.stop)
        center.start()
        center.wait_ready()
        workflow_id = fixture_id("fit-outage")
        path = f"{OC}/workflows/{workflow_id}"
        with center.connect() as session:
            center.log_in(session)
            save_draft(session, workflow_id, "fit-worker")
            before = response_json(session.get(path))["data"]
            assert before["id"] == workflow_id
            gate.cut()
            try:
                response = session.get(path, timeout=12)
                body = response_json(response, 503)
                assert body["message"]
            finally:
                gate.restore()
            assert response_json(session.get(path))["data"] == before
            response_json(session.delete(path))
            assert session.get(path).status_code == 404
