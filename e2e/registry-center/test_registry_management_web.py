"""Registry management workflows exercised against the served frontend and real Registry."""
import json
import re
from contextlib import ExitStack
from datetime import datetime
from functools import partial
from urllib.parse import parse_qs, urlsplit

import pytest

from framework.live import REGISTRY, fit, fixture_id, registry_client, required, response_json, setting
from framework.registry_fixtures import _card, _change, _remove, _resource
from test_registry_heartbeat import HEALTH, _heartbeat, _profile, _wait_for_offline

case = partial(fit, "registry-center")
MANAGE = f"**{REGISTRY}/agent-cards/manage*"
STAT_LABELS = ("Total Agents", "Service Layer", "Network Layer", "Organizations")


@pytest.fixture
def management():
    web = required("REGISTRY_WEB_URL")
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runtime, ExitStack() as stack:
        browser = runtime.chromium.launch()
        stack.callback(browser.close)
        context = browser.new_context(locale="en-US", timezone_id="UTC")
        stack.callback(context.close)
        page = context.new_page()
        page.set_default_timeout(12000)
        page.add_init_script("localStorage.setItem('lang', 'en'); localStorage.setItem('i18nextLng', 'en')")
        if setting("REGISTRY_WEB_VIA_PORTAL").lower() == "true":
            from framework.live import OC, oc_credentials

            login = page.request.post(f"{urlsplit(web).scheme}://{urlsplit(web).netloc}/api/orchestrate{OC}/auth/login",
                                      data=oc_credentials())
            assert login.ok and not login.json()["data"].get("must_change_password")
        session = stack.enter_context(registry_client(required("REGISTRY_ACCESS_TOKEN")))
        with ExitStack() as cleanup:
            yield web, page, playwright.expect, session, cleanup


def seed(session, cleanup, organization, name, *, publish=True, layer=None, approved=True):
    card = _card(name, organization=organization, description=f"Management fixture {name}")
    path = _resource(REGISTRY, card)
    payload = card if layer is None else {"agentCard": card, "layer": layer}
    result = session.post(f"{REGISTRY}/agent-cards", json={"agentCards": [payload]})
    if result.status_code == 201:
        cleanup.callback(_remove, session, path)
    item, = response_json(result, 201)["results"]
    if approved:
        assert item["status"] == "registered", "run against a Registry with AgentCard review enabled"
        if publish:
            _change(session, path, "publish", "FIT initial approval")
    return card, path


def load(web, page, expect):
    with page.expect_response(MANAGE) as managed:
        page.goto(web)
    assert managed.value.ok
    for label in STAT_LABELS:
        expect(page.get_by_text(label, exact=True).first).to_be_visible()


def row(page, card):
    return page.get_by_role("row").filter(has=page.get_by_text(card["name"], exact=True))


def card_name(page, card):
    return page.get_by_text(re.compile(rf"^{re.escape(card['name'])}$", re.I))


def mode(page, name):
    page.get_by_role("button", name=name, exact=True).click()


def search(page, query):
    page.get_by_placeholder(re.compile(r"Search by agent name")).fill(query)


def remove_all(session, paths):
    for path in paths:
        assert response_json(session.delete(path))["deleted"] is True


@case("FIT-registry-center-mgmt-frontend-001")
def test_management_lists_published_and_pending_cards(management):
    """FIT-registry-center-mgmt-frontend-001: Filter one organization consistently across cards and table."""
    web, page, expect, session, cleanup = management
    org = fixture_id("fit-web")
    prefix = fixture_id("fit-vendor")
    first, first_path = seed(session, cleanup, org, f"{prefix}-published", layer="service")
    second, second_path = seed(session, cleanup, org, f"{prefix}-pending", layer="network", publish=False)
    other, _ = seed(session, cleanup, fixture_id("fit-other"), fixture_id("fit-control"), layer="service")
    load(web, page, expect)
    expect(row(page, first).get_by_text("Published", exact=True)).to_be_visible()
    expect(row(page, second).get_by_text("Pending Review", exact=True)).to_be_visible()
    page.get_by_role("button", name=re.compile(r"^Vendor")).click()
    search(page, prefix)
    for view in ("Cards", "Table"):
        mode(page, view)
        if view == "Cards":
            expect(page.get_by_role("heading", name=org, exact=True)).to_be_visible()
        expect(card_name(page, first)).to_have_count(1)
        expect(card_name(page, second)).to_have_count(1)
        expect(card_name(page, other)).to_have_count(0)
    remove_all(session, (first_path, second_path))
    load(web, page, expect)
    expect(card_name(page, first)).to_have_count(0)
    expect(card_name(page, second)).to_have_count(0)
    expect(card_name(page, other)).to_have_count(1)


@case("FIT-registry-center-mgmt-frontend-002")
def test_reviewer_publishes_with_required_remark(management):
    """FIT-registry-center-mgmt-frontend-002: Publish from the UI only when the reviewer has entered a remark."""
    web, page, expect, session, cleanup = management
    card, path = seed(session, cleanup, fixture_id("fit-web"), fixture_id("fit-review"), publish=False)
    load(web, page, expect)
    target = row(page, card)
    expect(target.get_by_text("Pending Review", exact=True)).to_be_visible()
    target.get_by_role("button", name="Publish Review", exact=True).click()
    approve = page.get_by_role("button", name="Confirm & Publish", exact=True)
    expect(approve).to_be_disabled()
    assert response_json(session.get(path))["agentCards"] == []
    reason = "FIT approved through the management UI"
    page.get_by_placeholder("Enter the reason for approving this agent...").fill(reason)
    with page.expect_response(f"**{path}/publish") as accepted:
        approve.click()
    assert accepted.value.status == 200
    assert accepted.value.request.post_data_json["remark"] == reason
    expect(target.get_by_text("Published", exact=True)).to_be_visible()
    load(web, page, expect)
    expect(target.get_by_text("Published", exact=True)).to_be_visible()
    assert len(response_json(session.get(path))["agentCards"]) == 1
    remove_all(session, [path])
    load(web, page, expect)
    expect(row(page, card)).to_have_count(0)


@case("FIT-registry-center-mgmt-frontend-004")
def test_review_trail_shows_real_reasons_in_reverse_transition_order(management):
    """FIT-registry-center-mgmt-frontend-004: Read review transitions without mutating their trail."""
    web, page, expect, session, cleanup = management
    card, path = seed(session, cleanup, fixture_id("fit-web"), fixture_id("fit-trail"), publish=False)
    _change(session, path, "publish", "FIT first approval")
    _change(session, path, "deprecate", "FIT policy removal")
    endpoint = f"{path}/review-status"
    before = response_json(session.get(endpoint))
    load(web, page, expect)
    target = row(page, card)
    with page.expect_response(f"**{endpoint}") as audit:
        target.get_by_title("View review trail").click()
    assert audit.value.ok and audit.value.json() == before
    expect(page.get_by_role("heading", name="Review Trail", exact=True)).to_be_visible()
    expect(page.get_by_text("Current status", exact=True)).to_be_visible()
    prior, recent = (page.get_by_text(f"Reason: {reason}", exact=True)
                     for reason in ("FIT first approval", "FIT policy removal"))
    expect(prior).to_be_visible()
    expect(recent).to_be_visible()
    assert recent.bounding_box()["y"] < prior.bounding_box()["y"]
    assert response_json(session.get(endpoint)) == before
    remove_all(session, [path])
    assert session.get(endpoint).status_code == 404


@case("FIT-registry-center-mgmt-frontend-005")
def test_search_layer_filters_and_card_table_modes_agree(management):
    """FIT-registry-center-mgmt-frontend-005: Preserve the filtered set across table and card rendering."""
    web, page, expect, session, cleanup = management
    first, second = fixture_id("fit-web"), fixture_id("fit-web")
    prefix = fixture_id("fit-search")
    data = [seed(session, cleanup, org, f"{prefix if index < 3 else first}-{index}", layer=layer)
            for index, (org, layer) in enumerate([(first, "service"), (first, "network"),
                                                  (second, "service"), (second, "network"), (first, "service")])]
    load(web, page, expect)

    def visible_cards():
        return {card["name"] for card, _ in data if card_name(page, card).is_visible()}

    search(page, prefix)
    expected = {card["name"] for card, _ in data[:3]}
    assert visible_cards() == expected
    mode(page, "Cards")
    assert visible_cards() == expected
    mode(page, "Table")
    assert visible_cards() == expected
    page.get_by_role("button", name=re.compile(r"^Service Layer")).click()
    assert visible_cards() == {data[index][0]["name"] for index in (0, 2)}
    page.get_by_role("button", name=re.compile(r"^All\b")).click()
    search(page, "")
    assert visible_cards() == {card["name"] for card, _ in data}
    remove_all(session, [path for _, path in data])
    load(web, page, expect)
    assert not visible_cards()


@case("FIT-registry-center-mgmt-frontend-007")
def test_management_has_two_views_and_no_operation_log_dashboard(management):
    """FIT-registry-center-mgmt-frontend-007: Keep the missing dashboard separate from the available audit API."""
    web, page, expect, session, cleanup = management
    card, path = seed(session, cleanup, fixture_id("fit-web"), fixture_id("fit-audit"))
    response = response_json(session.get(f"{REGISTRY}/operation-logs"))
    assert response
    requests = []
    page.on("request", lambda request: requests.append(urlsplit(request.url).path))
    load(web, page, expect)
    for view in ("Heartbeat Monitor", "Agent Registry"):
        mode(page, view)
        expect(page.get_by_role("button", name=view, exact=True)).to_be_visible()
    for label in ("Operations Metrics", "Operation Logs", "Audit Dashboard"):
        expect(page.get_by_role("button", name=label, exact=True)).to_have_count(0)
        expect(page.get_by_role("heading", name=label, exact=True)).to_have_count(0)
    assert f"{REGISTRY}/operation-logs" not in requests
    remove_all(session, [path])
    load(web, page, expect)
    expect(card_name(page, card)).to_have_count(0)


@case("FIT-registry-center-mgmt-frontend-003")
def test_monitor_reflects_live_liveness_and_detection_threshold(management):
    """FIT-registry-center-mgmt-frontend-003: Show real state transitions and the configured heartbeat threshold."""
    _profile("enabled")
    web, page, expect, session, cleanup = management
    org = fixture_id("fit-monitor")
    first, first_path = seed(session, cleanup, org, fixture_id("fit-monitored"))
    second, second_path = seed(session, cleanup, org, fixture_id("fit-monitored"))
    load(web, page, expect)
    ack = _heartbeat(session, first_path)
    _heartbeat(session, second_path)
    assert (ack["interval"], ack["failure_threshold"], ack["grace_period"]) == (5, 2, 0)
    with page.expect_response(lambda response: urlsplit(response.url).path == HEALTH) as sampled:
        mode(page, "Heartbeat Monitor")
    config = sampled.value.json()["config"]
    assert (config["interval"], config["failure_threshold"], config["grace_period"]) == (5, 2, 0)
    expect(row(page, first).get_by_text(re.compile(r"^(Healthy|Online)$", re.I))).to_be_visible()
    configuration = page.locator("span.cursor-help").filter(has_text="Config info")
    configuration.hover()
    expect(configuration.get_by_text("Threshold: 2", exact=True)).to_be_visible()
    expect(configuration.get_by_text("Sweep: 1s", exact=True)).to_be_visible()
    expect(page.get_by_text("Live (SSE)", exact=True)).to_have_count(0)
    expect(page.get_by_text("Polling", exact=True)).to_have_count(0)
    transitions = _wait_for_offline(session, (first["name"], org))
    assert ("healthy", "suspect") in transitions and ("suspect", "offline") in transitions
    expect(row(page, first).get_by_text("Offline", exact=True)).to_be_visible(timeout=12000)
    row(page, first).get_by_role("button", name="View history", exact=True).click()
    expect(page.get_by_text("Chronological left to right, up to 10 events", exact=True)).to_be_visible()
    _heartbeat(session, second_path)
    remove_all(session, [first_path, second_path])


@case("FIT-registry-center-mgmt-frontend-006")
def test_connection_settings_restore_the_registry_after_a_gateway_outage(management):
    """FIT-registry-center-mgmt-frontend-006: Exercise the built app's saved gateway, error and recovery."""
    if setting("REGISTRY_WEB_VIA_PORTAL").lower() == "true":
        pytest.skip("requires the standalone Registry Center web build")
    web, page, expect, session, cleanup = management
    source = setting("REGISTRY_WEB_GATEWAY", "")
    card, path = seed(session, cleanup, fixture_id("fit-web"), fixture_id("fit-connection"))
    load(web, page, expect)
    expect(row(page, card)).to_be_visible()
    unavailable = "/fit-tmp-unavailable-registry"
    fault = f"**{unavailable}{REGISTRY}/agent-cards/manage*"
    page.route(fault, lambda route: route.abort("connectionrefused"))

    def select_gateway(endpoint):
        page.get_by_title("Settings").click()
        page.get_by_role("button", name="Nginx Gateway", exact=True).click()
        page.locator("input").filter(visible=True).last.fill(endpoint)
        with page.expect_navigation():
            page.get_by_role("button", name="Save", exact=True).click()

    with page.expect_event("requestfailed", predicate=lambda request: unavailable in request.url):
        select_gateway(unavailable)
    expect(page.get_by_text("Failed to load agents.", exact=True)).to_be_visible()
    expect(row(page, card)).to_have_count(0)
    select_gateway(source)
    expect(row(page, card)).to_be_visible()
    stored = json.loads(page.evaluate("localStorage.getItem('server_config')"))
    assert stored["nginxUrl"] == source
    assert response_json(session.get(path))["agentCards"]


@case("FIT-registry-center-mgmt-frontend-008")
def test_heartbeat_view_keeps_pending_agents_and_shared_filters(management):
    """FIT-registry-center-mgmt-frontend-008: Display health and review status independently for the same registry cards."""
    web, page, expect, session, cleanup = management
    org, prefix = fixture_id("fit-web"), fixture_id("fit-heartbeat")
    public, path = seed(session, cleanup, org, prefix + "-reporting", layer="service")
    pending, pending_path = seed(session, cleanup, org, prefix + "-pending", publish=False, layer="network")
    silent, silent_path = seed(session, cleanup, org, prefix + "-silent", layer="service")
    _heartbeat(session, path)
    load(web, page, expect)
    expect(row(page, pending).get_by_text("Pending Review", exact=True)).to_be_visible()
    with page.expect_response(f"**{HEALTH}*") as health:
        mode(page, "Heartbeat Monitor")
    assert health.value.ok
    expect(row(page, public).get_by_text(re.compile(r"^(Healthy|Online)$", re.I))).to_be_visible()
    for card in (pending, silent):
        expect(row(page, card).get_by_text("Offline", exact=True)).to_be_visible()
    search(page, pending["name"])
    expect(row(page, public)).to_have_count(0)
    mode(page, "Cards")
    expect(card_name(page, pending)).to_have_count(1)
    expect(card_name(page, silent)).to_have_count(0)
    mode(page, "Table")
    search(page, "")
    mode(page, "Agent Registry")
    expect(row(page, pending).get_by_text("Pending Review", exact=True)).to_be_visible()
    remove_all(session, [path, pending_path, silent_path])
    load(web, page, expect)
    mode(page, "Heartbeat Monitor")
    for card in (public, pending, silent):
        expect(card_name(page, card)).to_have_count(0)


@case("FIT-registry-center-mgmt-frontend-009")
def test_health_history_expands_ten_most_recent_transitions_in_order(management):
    """FIT-registry-center-mgmt-frontend-009: Read more than ten real transitions and check inline ordering."""
    _profile("expiry")
    web, page, expect, session, cleanup = management
    card, path = seed(session, cleanup, fixture_id("fit-web"), fixture_id("fit-history"))
    org, name = card["provider"]["organization"], card["name"]
    for _ in range(4):
        ack = _heartbeat(session, path)
        _wait_for_offline(session, (name, org), after=datetime.fromisoformat(ack["server_time"]))
    params = {"name": name, "organization": org, "limit": 50}
    history = response_json(session.get(f"{HEALTH}/history", params=params))["history"]
    assert len(history) > 10
    load(web, page, expect)
    mode(page, "Heartbeat Monitor")
    action = row(page, card).get_by_role("button", name="View history", exact=True)
    with page.expect_response(f"**{HEALTH}/history?*") as requested:
        action.click()
    assert requested.value.ok
    assert parse_qs(urlsplit(requested.value.url).query) == {key: [str(value)] for key, value in params.items()}
    hint = page.get_by_text("Chronological left to right, up to 10 events", exact=True)
    expect(hint).to_be_visible()
    timeline = hint.locator("xpath=..").locator("div.min-w-max > div")
    expect(timeline).to_have_count(10)
    timestamps = [event["changed_at"] for event in reversed(requested.value.json()["history"][:10])]
    expected = page.evaluate("stamps => stamps.map(value => new Date(value).toLocaleString())", timestamps)
    assert timeline.locator(":scope > div:first-child").all_inner_texts() == expected
    action.click()
    expect(hint).to_have_count(0)
    mode(page, "Cards")
    expect(card_name(page, card)).to_have_count(1)
    expect(page.get_by_role("button", name="View history", exact=True)).to_have_count(0)
    remove_all(session, [path])
    load(web, page, expect)
    mode(page, "Heartbeat Monitor")
    expect(card_name(page, card)).to_have_count(0)
