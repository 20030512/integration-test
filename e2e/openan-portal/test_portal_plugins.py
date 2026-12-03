"""Verify plugin discovery, resource delivery, and route isolation through Portal."""
import json
import re
from functools import partial
from hashlib import sha256
from pathlib import Path
from time import monotonic
from urllib.parse import urljoin, urlsplit

import pytest

from framework.live import client, fit, fixture_id, oc_credentials, required, setting
from test_portal_shell import AUTH, enter, leave, support_multiple_accounts, whoami
from test_portal_subapps import (
    DESIGNER, MANAGE, WORKFLOWS, navigate, no_plugin_failure, open_designer, open_registry,
)

case = partial(fit, "openan-portal")
SHOWROOM = "**/plugins/virtual-showroom/plugin.manifest.json"
OBSERVATION = "**/plugins/observation-center/plugin.manifest.json"
SCENARIO = "**/plugins/scenario-showcase/plugin.manifest.json"
PREFERENCES = f"**{AUTH}/plugins"
DISABLED = "openan-disabled-plugins"
GROUPS = {
    "Execution Center": (("Execution Center", "/execution"), ("Execution Statistics", "/execution-stats")),
    "Observation Center": (("Observation Center", "/observation"), ("Third-party Observability", "/observation/third-party")),
    "AN Ontology": (("AN Ontology", "/an-ontology"),),
}
BUNDLE_LABELS = {
    "/registry": "Registry Center", "/orchestration": "Orchestration Center",
    "/showroom": "Demo Showcase", "/scenario-showcase": "Scenario Showcase",
    "/an-ontology": "AN Ontology", "/observation": "Observation Center",
    "/observation/third-party": "Third-party Observability",
}


@pytest.fixture
def bundles(browser_page):
    base, page, _ = browser_page
    config = Path(required("E2E_PORTAL_SOURCE")) / "portal/bundled-plugins.json"
    entries = [item for item in json.loads(config.read_text(encoding="utf-8")) if item["enabled"]]
    manifests = {}
    for item in entries:
        url = f"{base}{item['entry']}/plugin.manifest.json"
        response = page.request.get(url)
        assert response.ok, f"{url} returned {response.status}"
        assert "json" in response.headers["content-type"]
        manifests[item["id"]] = (url, response.json())
    assert manifests
    return manifests


def expected_navigation(bundles, excluded=()):
    entries = [
        (menu.get("order", 999), menu.get("group"), BUNDLE_LABELS[menu["route"]])
        for key, (_, manifest) in bundles.items() if key not in excluded
        for menu in manifest["menu"]
    ]
    entries.extend([
        (3, "Execution Center", "Execution Center"),
        (4, "Execution Center", "Execution Statistics"),
        (6, None, "Skill Center"),
    ])
    flat = [(order, label) for order, group, label in entries if not group]
    groups = {}
    for order, group, _ in sorted(entries, key=lambda entry: entry[0]):
        if group:
            groups.setdefault(group, order)
    return [label for _, label in sorted(flat + [(order, label) for label, order in groups.items()],
                                         key=lambda entry: entry[0])]


def nav_button(page, name):
    return page.get_by_role("navigation").get_by_role("button", name=name, exact=True).first


def check_nav(page, expect, labels):
    expect(nav_button(page, labels[0])).to_be_visible()
    expected = set(expected_label for group in GROUPS.values() for expected_label, _ in group)
    expected.update((*BUNDLE_LABELS.values(), "Skill Center"))
    actual = page.get_by_role("navigation").get_by_role("button").all_inner_texts()
    actual = [label.strip() for label in actual]
    actual = [label for label in actual if label in expected]
    assert actual == labels


def toggle_plugin(page, expect, plugin, turn_on, paths=()):
    nav_button(page, "Settings").click()
    page.get_by_role("navigation").get_by_role("button", name=re.compile(r"^Plugin Management")).click()
    expect(page.get_by_role("heading", name="Plugin Management", exact=True)).to_be_visible()
    row = page.locator("div.rounded-xl.border").filter(
        has=page.locator("code").get_by_text(plugin, exact=True)
    )
    expect(row).to_have_count(1)
    expect(row.get_by_text(re.compile(r"^v[0-9]\S*$"))).to_be_visible()
    for path in paths:
        expect(row.get_by_text(path, exact=False)).to_be_visible()
    row.get_by_role("button", name="Enable" if turn_on else "Disable", exact=True).click()
    expect(row.get_by_role("button", name="Disable" if turn_on else "Enable", exact=True)).to_be_visible()
    page.get_by_role("button", name="Close", exact=True).click()


def disabled(page):
    return page.evaluate("key => JSON.parse(localStorage.getItem(key) || '[]')", DISABLED)


def choose_child(page, group, label, path):
    nav_button(page, group).click()
    links = page.get_by_role("navigation").get_by_role("button", name=label, exact=True)
    links.last.click()
    page.wait_for_url(f"**{path}")


@case("FIT-openan-portal-plugin-registry-001")
def test_assets_have_valid_manifest_mime_and_distinct_routes(browser_page, bundles):
    """FIT-openan-portal-plugin-registry-001: Serve every enabled UMD bundle declared by the release."""
    base, page, _ = browser_page
    paths = []
    for key, (url, manifest) in bundles.items():
        assert manifest["id"] == key and manifest["version"]
        assert manifest["routes"]
        for route in manifest["routes"]:
            assert route["path"].startswith("/")
            paths.append(route["path"])
        for field, mime in (("entry", "javascript"), ("css", "text/css")):
            response = page.request.get(urljoin(url, manifest[field]))
            assert response.ok and response.body()
            assert mime in response.headers["content-type"]
            assert "no-cache" in response.headers.get("cache-control", "")
            if field == "entry":
                assert f"__OPENAN_PLUGIN__{key.replace('-', '_')}".encode() in response.body()
    assert len(paths) == len(set(paths))
    assert page.request.get(base).ok


@case("FIT-openan-portal-plugin-registry-002")
def test_header_orders_flat_and_grouped_manifest_entries(portal_page, bundles):
    """FIT-openan-portal-plugin-registry-002: Derive navigation from the active manifest menus."""
    base, page, expect = portal_page
    open_registry(page, base, expect)
    check_nav(page, expect, expected_navigation(bundles))
    choose_child(page, "AN Ontology", "AN Ontology", "/an-ontology")
    expect(page.locator('[aria-label="Breadcrumb"]')).to_be_visible()
    expect(page.get_by_role("navigation").get_by_role("button", name="AN Ontology", exact=True)).to_have_count(1)
    no_plugin_failure(page, expect)


@case("FIT-openan-portal-plugin-registry-003")
def test_skillhub_iframe_receives_language_changes(portal_page):
    """FIT-openan-portal-plugin-registry-003: Mount SkillHub and deliver both locale changes."""
    base, page, expect = portal_page
    page.add_init_script("""if (window !== window.top) {
        window.fitLanguages = [];
        addEventListener('message', ({data}) => {
            if (data?.type === 'openan-lang') window.fitLanguages.push(data.lang);
        });
    }""")
    page.goto(base)
    navigate(page, "Skill Center", "/skills")
    frame = page.locator('iframe[title="OpenAN SkillHub"]')
    expect(frame).to_have_attribute("src", re.compile(r"^/skillhub-app/\?lang=en$"))
    child = page.frame_locator('iframe[title="OpenAN SkillHub"]').locator("html")
    for button, locale in (("中", "zh"), ("EN", "en")):
        nav_button(page, button).click()
        assert child.evaluate("(_, lang) => new Promise(resolve => {"
            "if (window.fitLanguages.includes(lang)) return resolve(true);"
            "const timer = setTimeout(() => resolve(false), 4000);"
            "addEventListener('message', ({data}) => {"
            "if (data?.type === 'openan-lang' && data.lang === lang) {"
            "clearTimeout(timer); resolve(true);}}, {once: false});})", locale)
    expect(frame).to_have_attribute("src", re.compile(r"^/skillhub-app/\?lang=en$"))


@case("FIT-openan-portal-plugin-registry-004")
def test_disable_registry_replaces_active_route_and_can_restore(portal_page):
    """FIT-openan-portal-plugin-registry-004: Disable, reload, and restore the registry route."""
    base, page, expect = portal_page
    open_registry(page, base, expect)
    try:
        toggle_plugin(page, expect, "registry-center", False, ("/registry",))
        assert disabled(page) == ["registry-center"]
        expect(nav_button(page, "Registry Center")).to_have_count(0)
        requests = []
        page.on("request", lambda request: requests.append(urlsplit(request.url).path))
        page.goto(f"{base}/registry")
        page.wait_for_url("**/orchestration")
        expect(page.get_by_role("main").get_by_text(DESIGNER).first).to_be_visible()
        assert not any(path.startswith("/api/registry-center/") for path in requests)
    finally:
        if "registry-center" in disabled(page):
            toggle_plugin(page, expect, "registry-center", True, ("/registry",))
    assert disabled(page) == []
    open_registry(page, base, expect, by_menu=True)


@case("FIT-openan-portal-plugin-registry-005")
def test_bundle_failure_shows_affected_id_and_keeps_healthy_routes(portal_page, bundles):
    """FIT-openan-portal-plugin-registry-005: Degrade one bundle and recover without sticky errors."""
    base, page, expect = portal_page
    page.route(OBSERVATION, lambda route: route.fulfill(status=500, body="fixture manifest failure"))
    open_registry(page, base, expect)
    expect(page.get_by_role("alert")).to_contain_text("observation-center")
    expect(page.get_by_role("alert")).to_contain_text("500")
    check_nav(page, expect, expected_navigation(bundles, ["observation-center"]))
    open_designer(page, base, expect, by_menu=True)
    page.unroute(OBSERVATION)
    page.reload()
    check_nav(page, expect, expected_navigation(bundles))
    no_plugin_failure(page, expect)


@case("FIT-openan-portal-plugin-registry-006")
def test_local_plugin_preferences_survive_unavailable_sync(portal_page):
    """FIT-openan-portal-plugin-registry-006: Keep local disabling across an unavailable preference API."""
    base, page, expect = portal_page
    page.route(PREFERENCES, lambda route: route.fulfill(status=404, json={"message": "fixture unavailable"}))
    open_registry(page, base, expect)
    toggle_plugin(page, expect, "execution-center", False, ("/execution", "/execution-stats"))
    expect(nav_button(page, "Execution Center")).to_have_count(0)
    assert disabled(page) == ["execution-center"]
    page.reload()
    expect(nav_button(page, "Registry Center")).to_be_visible()
    expect(nav_button(page, "Execution Center")).to_have_count(0)
    assert disabled(page) == ["execution-center"]
    no_plugin_failure(page, expect)
    toggle_plugin(page, expect, "execution-center", True)
    expect(nav_button(page, "Execution Center")).to_be_visible()
    assert disabled(page) == []


def change_manifest(route, update):
    response = route.fetch()
    manifest = response.json()
    update(manifest)
    route.fulfill(response=response, json=manifest)


@case("FIT-openan-portal-plugin-registry-007")
def test_invalid_manifest_and_duplicate_route_are_isolated(portal_page, bundles):
    """FIT-openan-portal-plugin-registry-007: Keep the validated first owner when a later manifest conflicts."""
    base, page, expect = portal_page
    page.route(SHOWROOM, lambda route: change_manifest(route, lambda value: value.pop("version")))
    open_registry(page, base, expect)
    alert = page.get_by_role("alert")
    expect(alert).to_contain_text("virtual-showroom")
    expect(alert).to_contain_text("manifest.version")
    check_nav(page, expect, expected_navigation(bundles, ["virtual-showroom"]))
    open_designer(page, base, expect, by_menu=True)
    page.goto(f"{base}/showroom")
    page.wait_for_url("**/registry")
    page.unroute(SHOWROOM)

    def duplicate(value):
        value["routes"][0]["path"] = value["menu"][0]["route"] = "/registry"

    page.route(SCENARIO, lambda route: change_manifest(route, duplicate))
    open_registry(page, base, expect)
    expect(alert).to_contain_text("scenario-showcase")
    expect(alert).to_contain_text("Duplicate plugin id or route")
    check_nav(page, expect, expected_navigation(bundles, ["scenario-showcase"]))
    page.unroute(SCENARIO)
    open_registry(page, base, expect)
    check_nav(page, expect, expected_navigation(bundles))
    no_plugin_failure(page, expect)


@case("FIT-openan-portal-plugin-registry-008")
def test_disabled_route_is_absent_on_cold_start(portal_page):
    """FIT-openan-portal-plugin-registry-008: Keep serving artifacts for a disabled plugin without registering routes."""
    base, page, expect = portal_page
    open_registry(page, base, expect)
    try:
        toggle_plugin(page, expect, "virtual-showroom", False, ("/showroom",))
        with page.expect_response(SHOWROOM) as manifest, page.expect_response(MANAGE) as registry:
            page.goto(f"{base}/showroom")
        assert manifest.value.ok and registry.value.ok
        page.wait_for_url("**/registry")
        expect(nav_button(page, "Demo Showcase")).to_have_count(0)
        assert disabled(page) == ["virtual-showroom"]
    finally:
        if "virtual-showroom" in disabled(page):
            toggle_plugin(page, expect, "virtual-showroom", True)
    page.goto(f"{base}/showroom")
    expect(nav_button(page, "Demo Showcase")).to_be_visible()
    page.wait_for_url("**/showroom")
    assert disabled(page) == []


@case("FIT-openan-portal-plugin-registry-009")
def test_manifest_permission_guards_menu_and_direct_url(browser_page, bundles):
    """FIT-openan-portal-plugin-registry-009: Apply the same permission rule to navigation and routes."""
    base, page, expect = browser_page
    auth = support_multiple_accounts(base, page)
    if not auth["registration_enabled"]:
        pytest.skip("requires registration enabled on a disposable SQL Center")
    for _, manifest in bundles.values():
        assert all(not value.get("permissions") for value in manifest["routes"] + manifest["menu"])

    def require_admin(manifest):
        manifest["menu"][0]["permissions"] = ["portal:admin"]
        manifest["routes"][0]["permissions"] = ["portal:admin"]

    page.route(SHOWROOM, lambda route: change_manifest(route, require_admin))
    page.goto(f"{base}/showroom")
    enter(page, expect)
    try:
        expect(nav_button(page, "Demo Showcase")).to_be_visible()
        page.wait_for_url("**/showroom")
        no_plugin_failure(page, expect)
    finally:
        leave(page, expect)

    user = {"username": fixture_id("fit-permissions"), "password": f"aA9!{fixture_id('fit-password')}"}
    with client(base) as admin:
        assert admin.post(f"{AUTH}/login", json=oc_credentials()).status_code == 200
        created = page.request.post(f"{base}{AUTH}/register", data=user)
        assert created.status == 200 and created.json()["code"] == 201
        try:
            enter(page, expect, user, role="user")
            assert whoami(base, page)["role"] == "user"
            expect(nav_button(page, "Demo Showcase")).to_have_count(0)
            page.goto(f"{base}/showroom")
            page.wait_for_url("**/registry")
            page.unroute(SHOWROOM)
            page.goto(f"{base}/showroom")
            expect(nav_button(page, "Demo Showcase")).to_be_visible()
            page.wait_for_url("**/showroom")
            no_plugin_failure(page, expect)
        finally:
            leave(page, expect)
            assert admin.delete(f"{AUTH}/users/{user['username']}").status_code == 200
            admin.post(f"{AUTH}/logout")


@case("FIT-openan-portal-plugin-registry-010")
def test_reload_while_loading_and_switch_routes_without_stale_mounts(portal_page, bundles):
    """FIT-openan-portal-plugin-registry-010: Ignore cancelled startup and stale route loads."""
    base, page, expect = portal_page
    open_registry(page, base, expect)
    check_nav(page, expect, expected_navigation(bundles))
    pending = []
    page.route(SHOWROOM, lambda route: pending.append(route))
    for _ in range(2):
        with page.expect_request(SHOWROOM):
            document = page.reload(wait_until="domcontentloaded")
        assert document.ok
        expect(page.get_by_text("Loading...", exact=True)).to_be_visible()
        expect(page.get_by_role("navigation")).to_have_count(0)
        expect(page.get_by_role("main")).to_have_count(0)
    assert len(pending) == 2
    pending[-1].continue_()
    check_nav(page, expect, expected_navigation(bundles))
    no_plugin_failure(page, expect)
    page.unroute(SHOWROOM)
    workflows = []
    page.route(WORKFLOWS, lambda route: workflows.append(route))
    with page.expect_request(WORKFLOWS):
        navigate(page, "Orchestration Center", "/orchestration")
    open_registry(page, base, expect, by_menu=True)
    for route in workflows:
        route.continue_()
    expect(page.get_by_role("main").get_by_text(DESIGNER)).to_be_hidden()
    expect(page.get_by_text("Total Agents", exact=True)).to_have_count(1)
    no_plugin_failure(page, expect)
    page.unroute(WORKFLOWS)


@case("FIT-openan-portal-plugin-registry-011")
def test_breadcrumbs_follow_group_and_language(portal_page, bundles):
    """FIT-openan-portal-plugin-registry-011: Keep grouped routes, breadcrumbs, and locale in agreement."""
    base, page, expect = portal_page
    open_registry(page, base, expect)
    nav = page.get_by_role("navigation")
    breadcrumb = page.locator('[aria-label="Breadcrumb"]')
    check_nav(page, expect, expected_navigation(bundles))
    for group, items in GROUPS.items():
        for child, path in items:
            choose_child(page, group, child, path)
            expect(breadcrumb).to_have_count(1)
            expect(breadcrumb.get_by_role("button", name=group, exact=True)).to_be_visible()
            expect(breadcrumb.get_by_text(child, exact=True).last).to_be_visible()
            breadcrumb.get_by_role("button", name=group, exact=True).click()
            page.wait_for_url(f"**{items[0][1]}")
    open_registry(page, base, expect, by_menu=True)
    expect(breadcrumb).to_have_count(0)
    choose_child(page, "Observation Center", "Third-party Observability", "/observation/third-party")
    en = breadcrumb.text_content()
    nav.get_by_role("button", name="中", exact=True).click()
    expect(breadcrumb).not_to_have_text(en)
    expect(breadcrumb).not_to_contain_text("Third-party Observability")
    nav.get_by_role("button", name="EN", exact=True).click()
    expect(breadcrumb).to_have_text(en)
    assert page.evaluate("localStorage.getItem('i18nextLng')") == "en"


@case("FIT-openan-portal-plugin-registry-012")
def test_only_overdue_plugin_times_out_at_sixty_seconds(portal_page, bundles):
    """FIT-openan-portal-plugin-registry-012: Measure the plugin deadline without changing healthy bundle timing."""
    base, page, expect = portal_page
    page.route(SHOWROOM, lambda _route: None)
    with page.expect_request(SHOWROOM):
        page.goto(f"{base}/registry", wait_until="domcontentloaded")
    started = monotonic()
    alert = page.get_by_role("alert")
    expect(alert).to_have_count(0)
    expect(alert).to_contain_text("virtual-showroom: Plugin virtual-showroom timed out after 60000ms", timeout=67000)
    assert 59 <= monotonic() - started <= 65
    expect(alert).to_have_count(1)
    check_nav(page, expect, expected_navigation(bundles, ["virtual-showroom"]))
    open_designer(page, base, expect, by_menu=True)
    page.unroute(SHOWROOM)
    open_registry(page, base, expect)
    check_nav(page, expect, expected_navigation(bundles))
    no_plugin_failure(page, expect)


@case("FIT-openan-portal-plugin-registry-013")
def test_release_hashes_cover_served_manifests_and_assets(browser_page, bundles):
    """FIT-openan-portal-plugin-registry-013: Validate the deployed release index against the served bytes."""
    base, page, _ = browser_page
    release = page.request.get(f"{base}/plugins.release.json")
    enabled = page.request.get(f"{base}/plugins.enabled")
    assert release.ok and enabled.ok
    records = release.json()
    ids = enabled.text().splitlines()
    assert len(ids) == len(records) == len(bundles)
    assert set(ids) == {record["id"] for record in records} == set(bundles)
    for record in records:
        manifest_url, manifest = bundles[record["id"]]
        hashes = record["sha256"]
        assert record["version"] == manifest["version"]
        required_files = {"plugin.manifest.json", manifest["entry"], manifest.get("css")} - {None}
        assert required_files <= set(hashes)
        for relative, expected_digest in hashes.items():
            response = page.request.get(urljoin(manifest_url, relative))
            assert response.ok
            assert sha256(response.body()).hexdigest() == expected_digest
            assert "no-cache" in response.headers.get("cache-control", "")
    assert page.request.get(base).ok


@case("FIT-openan-portal-plugin-registry-014")
def test_observation_task_list_loads_its_configured_data(portal_page):
    """FIT-openan-portal-plugin-registry-014: Render task data from the live observation adapter."""
    base, page, expect = portal_page
    data_url = setting("E2E_PORTAL_OBSERVATION_DATA_URL")
    if data_url:
        page.add_init_script(f"window.__OPENAN_OBS_DATA_URL__ = {json.dumps(data_url)}")
    def is_data(response):
        route = urlsplit(response.url).path
        return (route.startswith("/api/observe/") or route.endswith("/mock-collab-tasks.json")
                or (data_url and route == urlsplit(data_url).path))

    with page.expect_response(is_data) as result:
        page.goto(f"{base}/observation")
    response = result.value
    assert response.ok
    assert "json" in response.headers["content-type"]
    payload = response.json()
    tasks = payload.get("tasks", payload.get("data"))
    assert isinstance(tasks, list) and tasks
    assert all(task.get("id") or task.get("session_id") for task in tasks)
    label = next(tasks[0][key] for key in ("psop_name", "title", "name", "id") if tasks[0].get(key))
    expect(page.get_by_role("main").get_by_text(label, exact=True).first).to_be_visible()
    no_plugin_failure(page, expect)
    assert page.request.get(base).ok


@case("FIT-openan-portal-plugin-registry-015")
def test_disable_removes_every_execution_center_route(portal_page):
    """FIT-openan-portal-plugin-registry-015: Apply one preference to both execution menu leaves."""
    base, page, expect = portal_page
    paths = [path for _, path in GROUPS["Execution Center"]]
    open_registry(page, base, expect)
    try:
        toggle_plugin(page, expect, "execution-center", False, paths)
        assert disabled(page) == ["execution-center"]
        expect(nav_button(page, "Execution Center")).to_have_count(0)
        for path in paths:
            with page.expect_response(MANAGE) as registry:
                page.goto(base + path)
            assert registry.value.ok
            page.wait_for_url("**/registry")
    finally:
        if "execution-center" in disabled(page):
            toggle_plugin(page, expect, "execution-center", True, paths)
    choose_child(page, "Execution Center", "Execution Center", "/execution")
    history = page.get_by_role("button", name="History", exact=True)
    stats = page.get_by_role("heading", name="Execution Statistics", exact=True)
    expect(history).to_have_count(1)
    choose_child(page, "Execution Center", "Execution Statistics", "/execution-stats")
    expect(history).to_have_count(0)
    expect(stats).to_have_count(1)
    assert disabled(page) == []
