
"""Browser integration checks for Execution Center statistics."""

from functools import partial

from framework.live import fit

case = partial(fit, "openan-portal")


def _record(sequence, name, status, month):
    return {
        "execution_id": f"fit-record-{sequence}",
        "psop_id": f"fit-psop-{name}",
        "psop_name": name,
        "status": status,
        "started_at": f"2025-{month:02d}-12T12:00:00Z",
    }


def _records(page, records):
    page.unroute("**/execution-records")
    page.route("**/execution-records", lambda request: request.fulfill(
        json={"status": "success", "data": records},
    ))


def _open_statistics(base, page):
    page.goto(base)
    page.get_by_role("button", name="Execution Center", exact=True).click()
    with page.expect_response(lambda response: response.url.endswith("/execution-records")):
        page.get_by_role("navigation").get_by_role("button", name="Execution Statistics", exact=True).click()
    page.wait_for_url("**/execution-stats")


def _stat(page, expect, label, value):
    item = page.get_by_text(label, exact=True).first.locator("..")
    expect(item.get_by_text(value, exact=True)).to_be_visible()


@case("FIT-openan-portal-execution-statistics-001")
def test_execution_statistics_and_workflow_trends(portal_page):
    """FIT-openan-portal-execution-statistics-001: Show totals and per-workflow trends."""
    base, page, expect = portal_page
    records = [
        _record(1, "Alpha", "success", 1), _record(2, "Alpha", "success", 1),
        _record(3, "Alpha", "failed", 2), _record(4, "Beta", "success", 2),
        _record(5, "Beta", "running", 2),
    ]
    _records(page, records)
    _open_statistics(base, page)
    _stat(page, expect, "Total Executions", "5")
    _stat(page, expect, "Success Rate", "60.0%")
    ranking = page.get_by_role("table").filter(has=page.get_by_role("row").filter(has_text="Alpha"))
    expect(ranking.get_by_role("row").filter(has_text="Alpha").get_by_role("cell").nth(2)).to_have_text("3")
    expect(ranking.get_by_role("row").filter(has_text="Beta").get_by_role("cell").nth(2)).to_have_text("2")
    for label, count in (("Success", "3"), ("Failed", "1"), ("Running", "1")):
        _stat(page, expect, label, count)

    picker = page.get_by_role("combobox")
    picker.select_option("Alpha")
    trend = page.get_by_role("table").filter(has=page.get_by_role("row").filter(has_text="2025-02"))
    expect(trend.get_by_role("row").filter(has_text="2025-01").get_by_role("cell").last).to_have_text("2")
    expect(trend.get_by_role("row").filter(has_text="2025-02").get_by_role("cell").last).to_have_text("1")
    picker.select_option("Beta")
    expect(trend.get_by_role("row").filter(has_text="2025-01")).to_have_count(0)
    expect(trend.get_by_role("row").filter(has_text="2025-02").get_by_role("cell").last).to_have_text("2")
    _stat(page, expect, "Total Executions", "5")

    _records(page, [])
    _open_statistics(base, page)
    _stat(page, expect, "Total Executions", "0")
    _stat(page, expect, "Success Rate", "0.0%")
    expect(page.get_by_role("row").filter(has_text="Alpha")).to_have_count(0)


@case("FIT-openan-portal-execution-statistics-002")
def test_stopped_executions_are_not_successes(portal_page):
    """FIT-openan-portal-execution-statistics-002: Exclude stopped executions from the success rate."""
    base, page, expect = portal_page
    _records(page, [_record(1, "Alpha", "success", 1), _record(2, "Alpha", "failed", 1),
                    _record(3, "Alpha", "stopped", 1)])
    _open_statistics(base, page)
    _stat(page, expect, "Total Executions", "3")
    success_rate = page.get_by_text("Success Rate", exact=True).first.locator("..").inner_text()
    _records(page, [])
    _open_statistics(base, page)
    _stat(page, expect, "Total Executions", "0")
    _stat(page, expect, "Success Rate", "0.0%")
    assert "33.3%" in success_rate.split(), f"stopped execution affected success rate: {success_rate!r}"
