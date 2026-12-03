"""Idempotent execution and replay across independently started SQL Center replicas."""
import asyncio
import json
from contextlib import ExitStack
from functools import partial

import httpx
import pytest
from workflow_engine import ControlPoint, TaskResult

from framework.center_deployment import LocalCenter, snapshot, storage
from framework.live import OC, REGISTRY, fit, fixture_id, registry_client, required, response_json
from framework.registry_fixtures import register_peer
from framework.wire_agents import StreamingSDKHost, serve_peers
from test_ranked_retrieval import definition, store

case = partial(fit, "orchestration-center")


class LocalControl(ControlPoint):
    async def on_self_task(self, request):
        return TaskResult.succeeded(["shared cluster result"])


async def read_frames(stream, limit=None):
    cursor = ""
    frames = []
    async for line in stream.aiter_lines():
        if line.startswith("id:"):
            cursor = line[3:].strip()
        elif line.startswith("data:"):
            event = json.loads(line[5:])
            if not cursor and event["type"] == "execution_accepted":
                continue
            assert cursor, line
            frames.append((cursor, event))
            cursor = ""
            if limit is not None and len(frames) >= limit:
                break
    return frames


@case("FIT-orchestration-center-storage-deployment-002")
@pytest.mark.parametrize("mode", ["postgresql", "mysql"])
async def test_two_replicas_share_session_job_and_exclusive_run_cursor(mode, tmp_path):
    """FIT-orchestration-center-storage-deployment-002: Resume the same authorized job across live SQL replicas."""
    registry_url = required("REGISTRY_CENTER_URL")
    registry_token = required("REGISTRY_ACCESS_TOKEN")
    entered, release = asyncio.Event(), asyncio.Event()

    async def pause(_):
        entered.set()
        await asyncio.wait_for(release.wait(), timeout=15)

    host = StreamingSDKHost(fixture_id("fit-cluster-host"), LocalControl(), before_reply=pause)
    with ExitStack() as cleanup:
        database = cleanup.enter_context(storage(mode))
        source = snapshot(tmp_path)
        settings = {"AGENT_REGISTRY_URL": registry_url}
        for key in ("AGENT_REGISTRY_ACCESS_TOKEN", "REGISTRY_ACCESS_TOKEN"):
            settings[key] = registry_token
        bootstrap = LocalCenter(source, tmp_path / "bootstrap", mode, database, **settings)
        cleanup.callback(bootstrap.stop)
        bootstrap.start()
        bootstrap.wait_ready()
        with bootstrap.connect() as admin:
            bootstrap.log_in(admin)
        bootstrap.stop()

        replicas = [LocalCenter(source, tmp_path / key, mode, database,
                                ORCH_DEPLOYMENT_MODE="cluster", **settings) for key in ("replica-a", "replica-b")]
        for replica in replicas:
            replica.admin_secret = bootstrap.admin_secret
            cleanup.callback(replica.stop)
            replica.start()
            replica.wait_ready()
        first, second = replicas
        a, b = [cleanup.enter_context(center.connect()) for center in replicas]
        token = first.log_in(a)
        b.headers["Authorization"] = f"Bearer {token}"
        assert response_json(b.get(f"{OC}/auth/check"))["data"]["authenticated"] is True

        workflow = definition(fixture_id("fit-cluster-workflow"))
        workflow["workflow_host"] = host.name
        workflow["steps"][0]["subtasks"][0]["agent"] = host.name
        store(a, cleanup, [workflow])
        detail_url = f"{OC}/workflows/{workflow['id']}"
        assert response_json(b.get(detail_url))["data"] == response_json(a.get(detail_url))["data"]
        registry = cleanup.enter_context(registry_client(registry_token))
        async with serve_peers(host) as peers:
            register_peer(registry, cleanup, REGISTRY, peers[0], fixture_id("fit-cluster-org"))
            params = {"psop_id": workflow["id"], "target_agent": host.name, "user_intent": "Resolve the cluster fixture"}
            route = f"{OC}/execute"
            assert a.get(route, params=params).status_code == 428
            assert not host.requests
            job = None
            headers = {"Authorization": f"Bearer {token}", "Idempotency-Key": fixture_id("fit-cluster-run")}
            async with httpx.AsyncClient(timeout=30, trust_env=False) as caller:
                try:
                    async with caller.stream("GET", first.base_url + route, params=params, headers=headers) as initial:
                        assert initial.status_code == 200
                        assert initial.headers["X-Execution-Lifecycle"] == "durable"
                        job = initial.headers["X-Execution-ID"]
                        prefix = await read_frames(initial, 1)
                        assert prefix[0][0] == f"{job}:1"
                        await asyncio.wait_for(entered.wait(), timeout=10)
                    conflicting = params | {"user_intent": "A different request cannot reuse this key"}
                    async with caller.stream("GET", second.base_url + route, params=conflicting,
                                             headers=headers) as conflict:
                        assert conflict.status_code == 409
                        assert not conflict.headers.get("X-Execution-ID")
                    assert len(host.requests) == 1
                    resumed_headers = headers | {"Last-Event-ID": prefix[-1][0]}
                    async with caller.stream("GET", second.base_url + route, params=params,
                                             headers=resumed_headers) as resumed:
                        assert resumed.status_code == 200 and resumed.headers["X-Execution-ID"] == job
                        release.set()
                        tail = await read_frames(resumed)
                    combined = prefix + tail
                    assert [cursor for cursor, _ in combined] == [
                        f"{job}:{seq}" for seq in range(1, len(combined) + 1)
                    ]
                    terminal = [event for _, event in combined if event["type"] in {
                        "complete", "error", "run_status", "cancelled",
                    }]
                    assert sum(event["type"] == "complete" for event in terminal) == 1, terminal
                    assert sum(event["type"] == "task_response" for _, event in combined) == 1
                    async with caller.stream("GET", second.base_url + route, params=params, headers=headers) as retry:
                        assert retry.status_code == 200 and retry.headers["X-Execution-ID"] == job
                        assert await read_frames(retry) == combined
                    assert len(host.requests) == 1
                    record_path = f"{OC}/execution-records/{job}"
                    record = response_json(b.get(record_path))["data"]
                    assert record["psop_id"] == workflow["id"] and record["status"] == "success"
                    assert "shared cluster result" in json.dumps(record)
                    assert response_json(a.delete(record_path))["data"]["deleted"] == job
                    assert b.get(record_path).status_code == 404
                    job = None
                    response_json(b.post(f"{OC}/auth/logout"))
                    with first.connect() as revoked:
                        assert revoked.get(detail_url, headers={"Authorization": f"Bearer {token}"}).status_code == 401
                    first.log_in(a)
                finally:
                    release.set()
                    if job:
                        a.delete(f"{OC}/execution-records/{job}")


@case("FIT-orchestration-center-storage-deployment-003")
@pytest.mark.parametrize("mode", ["postgresql", "mysql"])
async def test_lost_dispatch_owner_requires_reconciliation_without_redispatch(mode, tmp_path):
    """FIT-orchestration-center-storage-deployment-003: Fence a lost replica after the host received the task."""
    registry_url = required("REGISTRY_CENTER_URL")
    registry_token = required("REGISTRY_ACCESS_TOKEN")
    entered, release = asyncio.Event(), asyncio.Event()

    async def pause(_):
        entered.set()
        await asyncio.wait_for(release.wait(), timeout=30)

    host = StreamingSDKHost(fixture_id("fit-reconcile-host"), LocalControl(), before_reply=pause)
    with ExitStack() as cleanup:
        database = cleanup.enter_context(storage(mode))
        source = snapshot(tmp_path)
        with (source / "etc/conf/server.properties").open("a", encoding="utf-8") as configuration:
            configuration.write("\nexecution_lease_seconds=3\n")
        settings = {"AGENT_REGISTRY_URL": registry_url, "REGISTRY_ACCESS_TOKEN": registry_token}
        owner = LocalCenter(source, tmp_path / "owner", mode, database, **settings)
        cleanup.callback(owner.stop)
        owner.start()
        owner.wait_ready()
        session = cleanup.enter_context(owner.connect())
        token = owner.log_in(session)
        owner.stop()
        owner.configuration["ORCH_DEPLOYMENT_MODE"] = "cluster"
        owner.start()
        owner.wait_ready()
        survivor = LocalCenter(source, tmp_path / "survivor", mode, database,
                               ORCH_DEPLOYMENT_MODE="cluster", **settings)
        survivor.admin_secret = owner.admin_secret
        cleanup.callback(survivor.stop)
        reader = cleanup.enter_context(survivor.connect())
        reader.headers["Authorization"] = f"Bearer {token}"
        workflow = definition(fixture_id("fit-reconcile-flow"))
        workflow["workflow_host"] = host.name
        workflow["steps"][0]["subtasks"][0]["agent"] = host.name
        response_json(session.post(f"{OC}/workflows", json={"psop": workflow}), 201)
        registry = cleanup.enter_context(registry_client(registry_token))
        async with serve_peers(host) as peers:
            register_peer(registry, cleanup, REGISTRY, peers[0], fixture_id("fit-reconcile-org"))
            endpoint = f"{OC}/execute"
            request = {"psop_id": workflow["id"], "target_agent": host.name,
                       "user_intent": "Check interrupted circuit measurement"}
            headers = {"Authorization": f"Bearer {token}", "Idempotency-Key": fixture_id("fit-reconcile-key")}
            record_path = None
            try:
                async with httpx.AsyncClient(timeout=20, trust_env=False) as caller:
                    async with caller.stream("GET", owner.base_url + endpoint,
                                             params=request, headers=headers) as initial:
                        assert initial.status_code == 200
                        job = initial.headers["X-Execution-ID"]
                        record_path = f"{OC}/execution-records/{job}"
                        [(cursor, _)] = await read_frames(initial, 1)
                        await asyncio.wait_for(entered.wait(), 10)
                    assert len(host.requests) == 1
                    # Kill only the process this fixture owns. A graceful shutdown
                    # would exercise cancellation instead of lease recovery.
                    assert owner.process.poll() is None
                    owner.process.kill()
                    await asyncio.to_thread(owner.process.wait, 5)
                    survivor.start()
                    survivor.wait_ready()
                    async with caller.stream("GET", survivor.base_url + endpoint, params=request,
                                             headers=headers | {"Last-Event-ID": cursor}) as stream:
                        assert stream.status_code == 200 and stream.headers["X-Execution-ID"] == job
                        replayed = await read_frames(stream)
                assert replayed[-1][1]["data"]["status"] == "reconciliation_required"
                assert all(event["type"] != "complete" for _, event in replayed)
                assert len(host.requests) == 1
                assert response_json(reader.get(record_path))["data"]["status"] == "stopped"
            finally:
                release.set()
                if survivor.process and survivor.process.poll() is None:
                    if record_path:
                        assert reader.delete(record_path).status_code in (200, 404)
                    assert reader.delete(f"{OC}/workflows/{workflow['id']}").status_code in (200, 404)
