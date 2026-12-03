"""Mounted plugin routes, API scope and lifecycle in the Portal shell."""

import re
from contextlib import ExitStack, contextmanager
from functools import partial
from hashlib import sha256
from urllib.parse import urlsplit

from framework.live import REGISTRY, fit, fixture_id, registry_client, required, response_json
from framework.registry_fixtures import _card, _change, _remove, _resource
from test_portal_shell import enter, leave, session_cookie, whoami

case = partial(fit, "openan-portal")
MANAGE = "**/api/registry-center/rest/v1/registry-center/agent-cards/manage*"
WORKFLOWS = "**/rest/v1/orchestrate/workflows*"
TEMPLATES = "**/rest/v1/orchestrate/templates*"
DESIGNER = re.compile(r"Build Workflow|orchestration\.build_workflow")


def navigate(page, item, pathname):
    page.get_by_role("navigation").get_by_role("button", name=item, exact=True).click()
    page.wait_for_url(f"**{pathname}")


def open_registry(page, base, expect, *, by_menu=False):
    with page.expect_response(MANAGE) as result:
        if by_menu:
            navigate(page, "Registry Center", "/registry")
        else:
            page.goto(f"{base}/registry")
    assert result.value.status == 200
    expect(page.get_by_text("Total Agents", exact=True).first).to_be_visible()
    return result.value


def open_designer(page, base, expect, *, by_menu=False):
    with page.expect_response(WORKFLOWS) as listing, page.expect_response(TEMPLATES) as templates:
        if by_menu:
            navigate(page, "Orchestration Center", "/orchestration")
        else:
            page.goto(f"{base}/orchestration")
    assert listing.value.status == templates.value.status == 200
    expect(page.get_by_role("main").get_by_text(DESIGNER).first).to_be_visible()
    return listing.value


def no_plugin_failure(page, expect):
    expect(page.get_by_text("Plugin Error", exact=True)).to_have_count(0)
    expect(page.get_by_role("alert")).to_have_count(0)


@contextmanager
def registry_card():
    card = _card(fixture_id("fit-portal"), organization=fixture_id("fit-portal-org"))
    path = _resource(REGISTRY, card)
    with registry_client(required("REGISTRY_ACCESS_TOKEN")) as registry, ExitStack() as cleanup:
        created = registry.post(f"{REGISTRY}/agent-cards", json={"agentCards": [card]})
        if created.status_code == 201:
            cleanup.callback(_remove, registry, path)
        response_json(created, 201)
        if not response_json(registry.get(path))["agentCards"]:
            _change(registry, path, "publish", "Portal route fixture")
        assert len(response_json(registry.get(path))["agentCards"]) == 1
        yield card
        assert response_json(registry.delete(path))["deleted"] is True
        assert response_json(registry.get(path))["agentCards"] == []


@case("FIT-openan-portal-subapp-mount-001")
def test_registry_plugin_renders_published_card_and_health(portal_page):
    """FIT-openan-portal-subapp-mount-001: Mount the registry and render a published fixture."""
    base, page, expect = portal_page
    with registry_card() as card, page.expect_response("**/api/registry-center/**/agents/health") as health:
        open_registry(page, base, expect)
        assert health.value.status == 200
        assert urlsplit(page.url).path == "/registry"
        expect(page.get_by_role("main").get_by_text(re.compile(rf"^{re.escape(card['name'])}$", re.I))).to_be_visible()
        no_plugin_failure(page, expect)


@case("FIT-openan-portal-subapp-mount-002")
def test_designer_mounts_lists_and_templates_each_time(portal_page):
    """FIT-openan-portal-subapp-mount-002: Mount the orchestration designer and fetch its data."""
    base, page, expect = portal_page
    open_designer(page, base, expect)
    expect(page.get_by_text("Total Agents", exact=True)).to_have_count(0)
    no_plugin_failure(page, expect)
    open_registry(page, base, expect, by_menu=True)

@case("FIT-openan-portal-subapp-mount-008")
def test_active_registry_theme_and_subapp_locales_follow_host(portal_page):
    """FIT-openan-portal-subapp-mount-008: Propagate theme and locale across mounted component routes."""
    base, page, expect = portal_page
    open_registry(page, base, expect)
    nav = page.get_by_role("navigation")
    total = page.get_by_text("Total Agents", exact=True).first
    stats = total.locator("xpath=ancestor::*[contains(@style, 'background')][1]")
    root = page.locator("html")
    expect(root).to_have_class(re.compile(r"\bdark\b"))
    expect(stats).to_have_css("background-color", "rgb(24, 24, 27)")
    nav.locator("button").filter(has=page.locator("svg.lucide-sun")).click()
    expect(root).to_have_css("color-scheme", "light")
    expect(stats).to_have_css("background-color", "rgb(255, 255, 255)")
    open_designer(page, base, expect, by_menu=True)
    nav.get_by_role("button", name="中", exact=True).click()
    expect(page.get_by_role("main").get_by_text("构建工作流", exact=True).first).to_be_visible()
    page.wait_for_url("**/orchestration")
    page.goto(f"{base}/registry")
    expect(page.get_by_text("Agent 总数", exact=True).first).to_be_visible()
    nav.get_by_role("button", name="EN", exact=True).click()
    nav.locator("button").filter(has=page.locator("svg.lucide-moon")).click()
    expect(total).to_be_visible()
    expect(root).to_have_css("color-scheme", "dark")
    assert page.evaluate("localStorage.getItem('i18nextLng')") == "en"


@case("FIT-openan-portal-subapp-mount-011")
def test_observation_named_export_shares_bundle_without_duplicate_roots(portal_page):
    """FIT-openan-portal-subapp-mount-011: Swap a named UMD component and the default component in the same document."""
    base, page, expect = portal_page
    bundle_requests = []
    page.on("request", lambda request: bundle_requests.append(request.url)
            if urlsplit(request.url).path == "/plugins/observation-center/index.js" else None)
    page.goto(f"{base}/observation/third-party")
    from test_portal_plugins import choose_child

    root = page.get_by_role("main").locator(".obs-plugin-root, .openan-integration")
    third_party = page.get_by_role("main").get_by_text(
        re.compile(r"^(Third-party Observability|三方可观测)")
    ).first
    expect(third_party).to_be_visible()
    expect(root).to_have_count(1)
    expect(page.locator('[aria-label="Breadcrumb"]')).to_contain_text("Third-party Observability")
    expect(page.get_by_text("Plugin Error", exact=True)).to_have_count(0)
    choose_child(page, "Observation Center", "Observation Center", "/observation")
    expect(root).to_have_count(1)
    expect(third_party).to_be_hidden()
    choose_child(page, "Observation Center", "Third-party Observability", "/observation/third-party")
    expect(root).to_have_count(1)
    expect(third_party).to_be_visible()
    assert len(bundle_requests) == 1
    open_registry(page, base, expect, by_menu=True)
    expect(root).to_have_count(0)
    no_plugin_failure(page, expect)


@case("FIT-openan-portal-subapp-mount-012")
def test_scenario_launcher_reuses_named_popup_and_falls_back(portal_page):
    """FIT-openan-portal-subapp-mount-012: Launch one named scenario window and exercise the blocked-popup fallback."""
    from urllib.parse import parse_qs

    base, page, expect = portal_page
    rendered = f"{base}/fit-scenario-launch-target"
    page.context.route("**/fit-scenario-launch-target?*", lambda route: route.fulfill(
        status=200, content_type="text/html", body="<h1>Scenario launch fixture</h1>",
    ))

    def local_scenario(route):
        response = route.fetch()
        body = response.json()
        card = next(card for card in body["cards"] if card.get("launch", {}).get("type") == "scenario-framework")
        card["url"] = rendered
        body["cards"] = [card]
        route.fulfill(response=response, json=body)

    page.route("**/plugins/virtual-showroom/cards.json*", local_scenario)
    page.goto(f"{base}/showroom")
    launch_dialog = page.get_by_role("dialog", name="Launch options")

    def launch():
        page.get_by_text("Major-event Live Broadcast Emergency Assurance Demo", exact=True).click()
        expect(launch_dialog).to_be_visible()
        launch_dialog.get_by_role("button", name="Launch", exact=True).click()

    popup = None
    try:
        with page.expect_popup() as event:
            launch()
        popup = event.value
        expect(popup.get_by_role("heading", name="Scenario launch fixture")).to_be_visible()
        assert popup.evaluate("window.name") == "openan-scenario-live-assurance"
        query = parse_qs(urlsplit(popup.url).query)
        assert query["case"] == ["live-assurance"] and query["lang"] == ["en"]
        assert query["src"] == ["showroom"]
        launch()
        assert page.context.pages == [page, popup]
        popup.close()
        popup = None
        page.evaluate("window.open = () => null")
        with page.expect_popup() as fallback:
            launch()
        popup = fallback.value
        expect(popup.get_by_role("heading", name="Scenario launch fixture")).to_be_visible()
        assert parse_qs(urlsplit(popup.url).query) == query
    finally:
        if popup is not None:
            popup.close()
    page.wait_for_url("**/showroom")
    no_plugin_failure(page, expect)
    open_designer(page, base, expect, by_menu=True)
    expect(page.get_by_role("main").get_by_text(DESIGNER)).to_have_count(1)
    expect(page.get_by_text("Total Agents", exact=True)).to_have_count(0)


@case("FIT-openan-portal-subapp-mount-003")
def test_one_cookie_is_shared_by_registry_and_orchestration(browser_page):
    """FIT-openan-portal-subapp-mount-003: Keep the same authenticated session across both routes."""
    base, page, expect = browser_page
    page.goto(base)
    enter(page, expect)
    credential = session_cookie(page)
    assert credential["httpOnly"] and whoami(base, page)["authenticated"] is True
    try:
        first = open_registry(page, base, expect)
        second = open_designer(page, base, expect, by_menu=True)
        third = open_registry(page, base, expect, by_menu=True)
        for response in (first, second, third):
            cookies = response.request.header_value("cookie") or ""
            assert any(sha256(value.strip().encode()).digest() == sha256(
                f"session_token={credential['value']}".encode()
            ).digest() for value in cookies.split(";"))
        expect(page.get_by_role("button", name="Enter", exact=True)).to_have_count(0)
    finally:
        leave(page, expect)
    requests = []
    page.on("request", lambda request: requests.append(urlsplit(request.url).path))
    page.goto(f"{base}/registry")
    expect(page.get_by_role("button", name="Enter", exact=True)).to_be_visible()
    assert whoami(base, page)["authenticated"] is False
    assert not any(path.startswith("/api/registry-center/") for path in requests)


@case("FIT-openan-portal-subapp-mount-004")
def test_bookmarked_designer_boots_without_a_login_transition(portal_page):
    """FIT-openan-portal-subapp-mount-004: Load a protected bookmark with an existing cookie."""
    base, page, expect = portal_page
    page.add_init_script("""window.fitPaintedLogin = false;
        new MutationObserver(() => {
            if (document.querySelector('input[type=password]')) window.fitPaintedLogin = true;
        }).observe(document, {childList: true, subtree: true});
    """)
    responses = []
    page.on("response", lambda response: responses.append(urlsplit(response.url).path))
    open_designer(page, base, expect)
    assert urlsplit(page.url).path == "/orchestration"
    assert not page.evaluate("window.fitPaintedLogin")
    check = next(i for i, path in enumerate(responses) if path.endswith("/auth/check"))
    first_data = next(i for i, path in enumerate(responses) if path.endswith("/workflows"))
    assert check < first_data
    open_registry(page, base, expect, by_menu=True)
    leave(page, expect)
    page.goto(f"{base}/orchestration")
    expect(page.get_by_role("button", name="Enter", exact=True)).to_be_visible()
    assert whoami(base, page)["authenticated"] is False


@case("FIT-openan-portal-subapp-mount-005")
def test_unknown_route_replaces_history_with_first_plugin(portal_page):
    """FIT-openan-portal-subapp-mount-005: Replace an unknown URL with the first registered route."""
    base, page, expect = portal_page
    open_designer(page, base, expect)
    with page.expect_response(MANAGE) as result:
        page.goto(f"{base}/fit-unknown-route")
    assert result.value.status == 200
    page.wait_for_url("**/registry")
    page.go_back()
    page.wait_for_url("**/orchestration")
    with page.expect_response(MANAGE) as root:
        page.goto(base)
    assert root.value.status == 200
    page.wait_for_url("**/registry")
    expect(page.get_by_text("Total Agents", exact=True).first).to_be_visible()


@case("FIT-openan-portal-subapp-mount-006")
def test_registry_api_unauthorized_keeps_portal_session(portal_page):
    """FIT-openan-portal-subapp-mount-006: Isolate an unauthorized component response."""
    base, page, expect = portal_page
    page.route(MANAGE, lambda route: route.fulfill(status=401, json={"message": "fixture unauthorized"}))
    with page.expect_response(MANAGE) as rejection:
        page.goto(f"{base}/registry")
    assert rejection.value.status == 401
    expect(page.get_by_role("button", name="Logout", exact=True)).to_be_visible()
    expect(page.get_by_role("button", name="Enter", exact=True)).to_have_count(0)
    assert urlsplit(page.url).path == "/registry"
    assert whoami(base, page)["authenticated"] is True
    page.unroute(MANAGE)
    open_registry(page, base, expect)


@case("FIT-openan-portal-subapp-mount-007")
def test_subapp_failures_do_not_expire_host_session(portal_page):
    """FIT-openan-portal-subapp-mount-007: Keep Portal usable across a registry 500 and designer timeout."""
    base, page, expect = portal_page
    cookie = session_cookie(page)["value"]
    page.route(MANAGE, lambda route: route.fulfill(status=500, json={"message": "fixture service failure"}))
    with page.expect_response(MANAGE) as failed:
        page.goto(f"{base}/registry")
    assert failed.value.status == 500
    expect(page.get_by_role("alert").get_by_text("Failed to load agents.", exact=True)).to_be_visible()
    assert urlsplit(page.url).path == "/registry"
    expect(page.get_by_role("button", name="Logout", exact=True)).to_be_visible()
    expect(page.get_by_text("Plugin Error", exact=True)).to_have_count(0)
    page.unroute(MANAGE)
    page.route(WORKFLOWS, lambda route: route.abort("timedout"))
    with page.expect_event("requestfailed", predicate=lambda request: "/workflows" in request.url) as request:
        navigate(page, "Orchestration Center", "/orchestration")
    assert request.value.failure
    expect(page.get_by_role("navigation")).to_be_visible()
    expect(page.get_by_role("button", name="Logout", exact=True)).to_be_visible()
    expect(page.get_by_role("button", name="Enter", exact=True)).to_have_count(0)
    page.unroute(WORKFLOWS)
    open_registry(page, base, expect, by_menu=True)
    assert session_cookie(page)["value"] == cookie and whoami(base, page)["authenticated"] is True
    no_plugin_failure(page, expect)


@case("FIT-openan-portal-subapp-mount-009")
def test_route_changes_unmount_the_previous_registry_instance(portal_page):
    """FIT-openan-portal-subapp-mount-009: Release and remount the registry plugin."""
    base, page, expect = portal_page
    with registry_card() as card:
        open_registry(page, base, expect)
        heading = page.get_by_role("main").get_by_text(re.compile(rf"^{re.escape(card['name'])}$", re.I))
        expect(heading).to_have_count(1)
        open_designer(page, base, expect, by_menu=True)
        expect(heading).to_have_count(0)
        expect(page.get_by_text("Total Agents", exact=True)).to_have_count(0)
        open_registry(page, base, expect, by_menu=True)
        expect(heading).to_have_count(1)
        expect(page.get_by_role("main").get_by_text(DESIGNER)).to_have_count(0)


@case("FIT-openan-portal-subapp-mount-010")
def test_execution_and_statistics_routes_mount_without_fallback(portal_page):
    """FIT-openan-portal-subapp-mount-010: Mount both execution routes and keep the stats deep link."""
    base, page, expect = portal_page
    history_tab = page.get_by_role("button", name="History", exact=True)
    stats = page.get_by_role("heading", name="Execution Statistics", exact=True)
    page.goto(f"{base}/execution")
    expect(history_tab).to_have_count(1)
    no_plugin_failure(page, expect)
    page.get_by_role("navigation").get_by_role("button", name="Execution Center", exact=True).click()
    navigate(page, "Execution Statistics", "/execution-stats")
    expect(stats).to_have_count(1)
    expect(history_tab).to_have_count(0)
    page.reload()
    page.wait_for_url("**/execution-stats")
    expect(stats).to_have_count(1)
    open_registry(page, base, expect, by_menu=True)
    expect(stats).to_have_count(0)
    page.goto(f"{base}/execution-stats")
    expect(stats).to_have_count(1)
    expect(page.get_by_text("Total Agents", exact=True)).to_have_count(0)
    no_plugin_failure(page, expect)
    open_registry(page, base, expect, by_menu=True)
