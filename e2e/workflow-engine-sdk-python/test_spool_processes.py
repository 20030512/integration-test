"""Durable reporting queue ownership across real host and Center processes."""
import asyncio
import json
import os
import subprocess
import sys
from contextlib import ExitStack
from time import monotonic

from workflow_engine import ExecutionReporter
from workflow_engine.observation_spool import SpoolInUseError

from _support.marks import case
from framework.center_deployment import LocalCenter, snapshot
from framework.live import OC, response_json
from test_sdk_reporting_boundaries import LocalResult, ReportingRun, local_workflow

_PROBE = """
import os
from workflow_engine import ExecutionReporter
from workflow_engine.observation_spool import SpoolInUseError
try:
    reporter = ExecutionReporter(os.environ["FIT_SPOOL_ENDPOINT"], os.environ["FIT_SPOOL_TOKEN"],
                                 os.environ["FIT_SPOOL_SOURCE"])
except SpoolInUseError:
    print("lease: owned")
else:
    print("lease: acquired")
    assert reporter.close(timeout=5)
"""


async def wait_for(predicate, *, timeout=15):
    deadline = monotonic() + timeout
    while not predicate():
        assert monotonic() < deadline, "reporting fixture did not reach its expected state"
        await asyncio.sleep(.05)


@case("FIT-workflow-engine-sdk-state-sync-011", priority="P1", execution="full",
      components="orchestration-center", environment="with-workload-cluster")
async def test_only_one_process_holds_the_spool_and_replays_after_restart(case_dir, monkeypatch):
    """FIT-workflow-engine-sdk-state-sync-011: Lease queue ownership per instance and replay unacknowledged runs after restart."""
    root = case_dir / "default-spool"
    monkeypatch.setenv("OPENAN_EXECUTION_SPOOL", str(root))
    monkeypatch.setenv("OPENAN_EXECUTION_INSTANCE", "instance-a")
    with ExitStack() as cleanup:
        center = LocalCenter(snapshot(case_dir), case_dir / "center", "file")
        cleanup.callback(center.stop)
        center.start()
        center.wait_ready()
        session = cleanup.enter_context(center.connect())
        token = center.log_in(session)
        # The helper accepts a connection already owning a session. Use its ordinary login path
        # for the fixture after setting the test-only account credential.
        monkeypatch.setenv("ORCHESTRATION_CENTER_URL", center.base_url)
        monkeypatch.setenv("ORCH_ACCESS_PASSWORD", center.admin_secret)
        run = ReportingRun(session, cleanup, root)
        workflow = await run.publish(local_workflow())
        source = workflow.reporting_source
        endpoint = center.base_url + "/api/v1/execution-events"
        primary = ExecutionReporter(endpoint, token, source)
        cleanup.callback(primary.close, timeout=1)

        async def probe(instance):
            env = dict(os.environ, OPENAN_EXECUTION_INSTANCE=instance, FIT_SPOOL_TOKEN=token,
                       FIT_SPOOL_ENDPOINT=endpoint, FIT_SPOOL_SOURCE=source)
            result = await asyncio.to_thread(
                subprocess.run, [sys.executable, "-c", _PROBE],
                env=env, capture_output=True, text=True, timeout=12, check=True,
            )
            return result.stdout.strip()

        assert await probe("instance-a") == "lease: owned"
        assert await probe("instance-b") == "lease: acquired"
        lock_paths = list(root.rglob("owner.lock"))
        assert len(lock_paths) == 2
        assert {path.relative_to(root).parts[0] for path in lock_paths} == {"instance-a", "instance-b"}

        center.stop()
        execution_ids = []
        for message in ("persist first", "persist second"):
            identity, _, result = await run.execute(workflow, LocalResult(message), primary)
            assert result.success
            execution_ids.append(identity)
        stored = {}

        def complete_queue_on_disk():
            for identity in execution_ids:
                rows = sorted((root / "instance-a").glob(f"*/{identity}/*.json"))
                if not rows:
                    return False
                events = [json.loads(path.read_text(encoding="utf-8")) for path in rows]
                if not events[-1]["type"].endswith(".execution.finished.v1"):
                    return False
                stored[identity] = events
            return True

        await wait_for(complete_queue_on_disk)
        assert not await asyncio.to_thread(primary.close, .1)
        center.start()
        center.wait_ready()
        session.headers.pop("Authorization", None)
        token = center.log_in(session)
        session.headers["Authorization"] = f"Bearer {token}"

        replacement = None

        def try_lease():
            nonlocal replacement
            try:
                replacement = ExecutionReporter(endpoint, token, source)
                return True
            except SpoolInUseError:
                return False

        await wait_for(try_lease)
        cleanup.callback(replacement.close)
        for identity in execution_ids:
            assert await asyncio.to_thread(replacement.await_delivery, identity, 20)
            by_cursor = response_json(session.get(f"{OC}/executions/{identity}/events"))["events"]
            events = [row["event"] for row in by_cursor]
            assert events == stored[identity]
            assert len({event["id"] for event in events}) == len(events)
        assert replacement.close()
        assert not list(root.rglob("*.json"))
        assert session.get("/health").status_code == 200
