"""Replay captured orchestration-center records in the deployed portal."""

import json
import re
from functools import partial
from pathlib import Path

from framework.live import fit, setting

case = partial(fit, "openan-portal")
RECORD_FIXTURE = Path(__file__).with_name("fixtures") / "execution_records.json"
PARTIAL_HISTORY = re.compile(r"(partial|incomplete|truncated|gapped).*(history|events|timeline)|"
                             r"(history|events|timeline).*(partial|incomplete|truncated|gapped)|"
                             "历史不完整|事件缺失|事件已截断", re.IGNORECASE)


def _open_record(page, record, expect):
    path = f"/execution-records/{record['execution_id']}"
    with page.expect_response(lambda response: response.url.endswith(path)):
        page.get_by_text(record["psop_name"], exact=True).first.click()
    step = record["final_psop"]["steps"][0]["name"]
    expect(page.locator(".react-flow__node").get_by_text(step, exact=True)).to_be_visible()


@case("FIT-openan-portal-execution-replay-001")
def test_replays_task_results_and_clears_partial_history(portal_page):
    """FIT-openan-portal-execution-replay-001: Replay frozen task results and flag incomplete records."""
    base, page, expect = portal_page
    records_path = Path(setting("E2E_PORTAL_REPLAY_RECORDS") or RECORD_FIXTURE)
    records = json.loads(records_path.read_text(encoding="utf-8"))
    complete, partial, empty = (records[key] for key in ("complete", "partial", "empty"))
    assert len({record["execution_id"] for record in records.values()}) == 3
    assert len({record["psop_name"] for record in records.values()}) == 3
    assert len({record["final_psop"]["steps"][0]["name"] for record in records.values()}) == 3
    assert complete["event_coverage"] == "complete" and not complete["events_truncated"]
    assert empty["status"] == "success" and empty.get("event_coverage", "complete") == "complete"
    assert not empty["events"]
    assert partial["event_coverage"] in ("gapped", "expired_incomplete") or partial["events_truncated"]

    tasks = complete["final_psop"]["steps"][0]["subtasks"]
    first, second = complete["execution_history"]
    assert len(tasks) == 2 and tasks[0]["agent"] == tasks[1]["agent"]
    assert [item["task_ref"] for item in (first, second)] == ["s0/t0", "s0/t1"]
    terminal = [item["data"] for item in complete["events"] if item["type"] == "task_response"]
    assert [item["task_ref"] for item in terminal] == ["s0/t1", "s0/t0"]
    assert any(not any(
        item["data"].get("task_ref") == task["task_ref"] and item["data"].get("summary")
        for item in complete["events"] if item["type"] != "task_response"
    ) for task in (first, second))
    summaries = [item["attempts"]["1"]["result"]["summary"] for item in (first, second)]
    assert len(set(summaries)) == 2

    page.route("**/execution-records", lambda route: route.fulfill(json={
        "status": "success", "data": [complete, partial, empty],
    }))
    details = {record["execution_id"]: record for record in records.values()}

    def get_detail(route):
        execution_id = route.request.url.rsplit("/", 1)[-1]
        route.fulfill(json={"status": "success", "data": details[execution_id]})

    page.route("**/execution-records/*", get_detail)
    page.goto(base + "/execution")
    page.get_by_role("button", name="History", exact=True).click()
    _open_record(page, complete, expect)
    timeline = page.get_by_role("heading", name="Interaction", exact=True).locator("../../../..")
    step_name = complete["final_psop"]["steps"][0]["name"]
    timeline.get_by_text(step_name, exact=True).click()

    errors = []

    def check(assertion):
        try:
            assertion()
        except AssertionError as error:
            errors.append(str(error).split("\n\nAria snapshot:", 1)[0])

    for index, (task, summary) in enumerate(zip(tasks, summaries, strict=True)):
        task_result = timeline.get_by_text(task["description"], exact=True).locator("..")
        check(lambda: expect(task_result.get_by_text(task["agent"], exact=True)).to_be_visible(timeout=1500))
        check(lambda: expect(task_result.get_by_text("Attempt 1", exact=True)).to_be_visible(timeout=1500))
        check(lambda: expect(task_result.get_by_text(summary, exact=True)).to_be_visible(timeout=1500))
        check(lambda: expect(task_result.get_by_text(summaries[1 - index], exact=True)).to_have_count(0))
    partial_indicator = timeline.get_by_text(PARTIAL_HISTORY)
    check(lambda: expect(partial_indicator).to_have_count(0))
    _open_record(page, partial, expect)
    check(lambda: expect(partial_indicator.first).to_be_visible(timeout=1500))
    _open_record(page, empty, expect)
    check(lambda: expect(partial_indicator).to_have_count(0))
    check(lambda: expect(timeline.get_by_text(re.compile(r"等待执行|Waiting for execution")).first)
          .to_be_visible(timeout=1500))
    assert not errors, "\n\n".join(errors)
