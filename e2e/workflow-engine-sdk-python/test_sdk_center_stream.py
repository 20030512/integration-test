"""Dispatch a live PSOP to a test-owned SDK host and observe the center stream."""
import json
import ssl
from contextlib import ExitStack

import httpx

from _support.marks import case
from framework.live import OC, REGISTRY, fixture_id, oc_client, oc_login, registry_client, required, response_json, setting
from framework.registry_fixtures import register_peer
from framework.wire_agents import StreamingSDKHost, TaskPeer, serve_peers
from test_sdk_wire_lifecycle import TaskControl


def remove_center_state(center, path):
    assert center.delete(path).status_code in (200, 404)


@case("FIT-workflow-engine-sdk-state-sync-004", priority="P1", execution="full",
      components="orchestration-center,registry-center,mockagent", environment="with-workload-cluster")
async def test_real_host_sends_sdk_events_on_one_a2a_task_and_center_replays_nodes():
    """FIT-workflow-engine-sdk-state-sync-004: Forward one live SDK host task stream into one Center execution record."""
    worker = TaskPeer(fixture_id("fit-stream-node"))
    organization = fixture_id("fit-a2a-stream")
    workflow_id = fixture_id("fit-sdk-stream")
    with oc_client() as center, registry_client(required("REGISTRY_ACCESS_TOKEN")) as registry, ExitStack() as cleanup:
        token = oc_login(center)
        host = StreamingSDKHost(fixture_id("fit-stream-host"), TaskControl())
        async with serve_peers(host, worker) as cards:
            host.cards = cards[1:]
            for card in cards:
                register_peer(registry, cleanup, REGISTRY, card, organization)
            psop = {
                "id": workflow_id, "name": workflow_id, "workflow_host": host.name,
                "steps": [{"name": "diagnose", "subtasks": [{
                    "agent": worker.name, "skill": "analysis-eval", "description": "Summarize a live fault",
                }], "next": [{"step": "endNode", "condition": ""}]}],
            }
            workflow_path = f"{OC}/workflows/{workflow_id}"
            response_json(center.post(f"{OC}/workflows", json={"psop": psop}), 201)
            cleanup.callback(remove_center_state, center, workflow_path)

            def records():
                return [row for row in response_json(center.get(f"{OC}/execution-records"))["data"]
                        if row["psop_id"] == workflow_id]

            def cleanup_records():
                for row in records():
                    remove_center_state(center, f"{OC}/execution-records/{row['execution_id']}")

            cleanup.callback(cleanup_records)
            tls = ssl.create_default_context(cafile=setting("OC_CA_CERT") or None)
            async with httpx.AsyncClient(base_url=required("ORCHESTRATION_CENTER_URL"), verify=tls,
                                         trust_env=False, timeout=25,
                                         headers={"Authorization": f"Bearer {token}"}) as caller:
                async with caller.stream("GET", f"{OC}/execute", params={
                    "psop_id": workflow_id, "user_intent": "Diagnose the test circuit",
                    "target_agent": host.name, "lang": "en",
                }) as stream:
                    assert stream.status_code == 200
                    forwarded = [json.loads(line[5:].lstrip()) async for line in stream.aiter_lines()
                                 if line.startswith("data:")]
            assert len(host.requests) == len(worker.requests) == 1, forwarded
            assert len({identity for identity, _ in host.updates}) == 1
            assert all(set(meta) == {"__sdk_event__"} for _, meta in host.updates)
            events = [json.loads(meta["__sdk_event__"]) for _, meta in host.updates]
            assert events[-1]["type"] == "complete"
            assert all(isinstance(event["data"], dict) for event in events)
            identities = {event["data"].get("execution_id") for event in events if event["type"] in (
                "start", "step_start", "task_response", "step_complete", "workflow_complete",
            )}
            assert len(identities) == 1 and None not in identities
            assert any(event["type"] == "task_response" and event["data"]["agent"] == worker.name for event in forwarded)
            assert sum(event["type"] == "complete" for event in forwarded) == 1
            record, = records()
            assert record["status"] == "success"
            path = f"{OC}/execution-records/{record['execution_id']}"
            detail = response_json(center.get(path))["data"]
            assert f"{worker.name} artifact" in json.dumps(detail)
            assert response_json(center.delete(path))["data"]["deleted"] == record["execution_id"]
            assert not records()
