"""Account-bound reporting sessions against two independent live Centers."""
from contextlib import ExitStack

import pytest
from workflow_engine import CenterExecutionReporting, OrchestrationAccountAuth, Workflow, load_psop

from _support.marks import case
from framework.center_deployment import LocalCenter, password, snapshot, storage
from framework.live import OC, fixture_id, response_json
from test_sdk_reporting_boundaries import LocalResult, ReportingRun, local_workflow


@case("FIT-workflow-engine-sdk-state-sync-013", priority="P1", execution="full",
      components="orchestration-center", environment="with-workload-cluster")
async def test_account_reporter_rejects_cross_center_credentials_and_reuses_one_identity(case_dir, monkeypatch):
    """FIT-workflow-engine-sdk-state-sync-013: Scope account reporting to one Center and reuse its queue across PSOPs."""
    source = snapshot(case_dir)
    config = source / "etc/conf/server.properties"
    with config.open("a", encoding="utf-8") as stream:
        stream.write("\nauth.register.enabled=true\nflowcontrol.ratelimit.login=100\n")
    with ExitStack() as clean:
        other_db = clean.enter_context(storage("postgresql"))
        center_a = LocalCenter(source, case_dir / "center-a", "file")
        center_b = LocalCenter(source, case_dir / "center-b", "postgresql", other_db)
        for center in (center_a, center_b):
            clean.callback(center.stop)
            center.start()
            center.wait_ready()
        session_a = clean.enter_context(center_a.connect())
        center_a.log_in(session_a)
        session_b = clean.enter_context(center_b.connect())
        center_b.log_in(session_b)
        user = {"username": fixture_id("fit-other-account"), "password": password()}
        assert response_json(session_b.post(f"{OC}/auth/register", json=user))["code"] == 201
        clean.callback(session_b.delete, f"{OC}/auth/users/{user['username']}")

        account_a = OrchestrationAccountAuth(center_a.base_url, "admin", center_a.admin_secret)
        account_b = OrchestrationAccountAuth(center_b.base_url, user["username"], user["password"])
        before_b = center_b._log.read_text(encoding="utf-8")
        with pytest.raises(ValueError, match="scope|credential"):
            CenterExecutionReporting(center_b.base_url, account_a, spool=case_dir / "wrong-center")
        assert center_b._log.read_text(encoding="utf-8") == before_b

        monkeypatch.setenv("ORCHESTRATION_CENTER_URL", center_a.base_url)
        monkeypatch.setenv("ORCH_ACCESS_PASSWORD", center_a.admin_secret)
        run_a = ReportingRun(session_a, clean, case_dir)
        first = await run_a.publish(local_workflow())
        second = await run_a.publish(local_workflow())
        plain = response_json(session_a.get(f"{OC}/workflows/{first.id}"))["data"]
        assert "execution_reporting_source" not in plain
        bridge_a = CenterExecutionReporting(center_a.base_url, account_a, spool=case_dir / "spool-a")
        clean.callback(bridge_a.close)
        without_source = Workflow.from_dict(plain)
        assert bridge_a.for_psop(without_source) is None and not bridge_a.is_enabled()
        no_reporting, _, local = await run_a.execute(without_source, LocalResult("Unreported result"))
        assert local.success and session_a.get(f"{OC}/execution-records/{no_reporting}").status_code == 404

        reporter_a = bridge_a.for_psop(first)
        assert reporter_a is not None and bridge_a.for_psop(second) is reporter_a
        seen = {}
        for item in (first, second):
            identity, _, result = await run_a.execute(item, LocalResult("A-only result"), reporter_a)
            assert result.success
            events = await run_a.events(reporter_a, identity)
            assert len({event["id"] for event in events}) == len(events)
            assert {event["source"] for event in events} == {first.reporting_source}
            seen[identity] = item.id
        assert len(seen) == len(set(seen.values())) == 2
        bridge_a.close()
        assert not bridge_a.is_enabled() and bridge_a.for_psop(first) is None

        monkeypatch.setenv("ORCHESTRATION_CENTER_URL", center_b.base_url)
        monkeypatch.setenv("ORCH_ACCESS_PASSWORD", center_b.admin_secret)
        run_b = ReportingRun(session_b, clean, case_dir)
        published = await run_b.publish(local_workflow())
        loaded_b = await load_psop(center_b.base_url, published.id, auth_provider=account_b)
        assert loaded_b.reporting_source != first.reporting_source
        bridge_b = CenterExecutionReporting(center_b.base_url, account_b, spool=case_dir / "spool-b")
        clean.callback(bridge_b.close)
        reporter_b = bridge_b.for_psop(loaded_b)
        assert reporter_b is not None and reporter_b is not reporter_a
        id_b, _, result_b = await run_b.execute(loaded_b, LocalResult("B-only result"), reporter_b)
        assert result_b.success
        events_b = await run_b.events(reporter_b, id_b)
        assert {event["source"] for event in events_b} == {loaded_b.reporting_source}
        assert not any(event["subject"] in seen for event in events_b)
        for identity in seen:
            assert session_b.get(f"{OC}/execution-records/{identity}").status_code == 404
        assert session_a.get(f"{OC}/execution-records/{id_b}").status_code == 404
        bridge_b.close()
        assert not list((case_dir / "spool-a").rglob("*.json"))
        assert not list((case_dir / "spool-b").rglob("*.json"))
