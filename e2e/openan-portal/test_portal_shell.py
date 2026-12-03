"""Exercise the portal authentication gate through its deployed gateway."""

import json
import secrets
from functools import partial
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from framework.live import client, fit, fixture_id, oc_credentials, required

case = partial(fit, "openan-portal")
AUTH_CHECK = "**/api/orchestrate/rest/v1/orchestrate/auth/check"
AUTH = "/api/orchestrate/rest/v1/orchestrate/auth"


def session_cookie(page):
    return next((cookie for cookie in page.context.cookies() if cookie["name"] == "session_token"), None)


def enter(page, expect, credentials=None, role="admin"):
    values = credentials or oc_credentials()
    expect(page.get_by_role("button", name="Enter", exact=True)).to_be_visible()
    page.locator('input[autocomplete="username"]').fill(values["username"])
    page.locator('input[type="password"]').fill(values["password"])
    with page.expect_response(f"**{AUTH}/login") as intercepted:
        page.get_by_role("button", name="Enter", exact=True).click()
    response = intercepted.value
    assert response.status == 200
    account = response.json()["data"]
    assert account["username"] == values["username"] and account["role"] == role
    assert session_cookie(page)["httpOnly"]
    expect(page.get_by_role("navigation")).to_be_visible()


def leave(page, expect):
    with page.expect_response(f"**{AUTH}/logout") as intercepted:
        page.get_by_role("button", name="Logout", exact=True).click()
    assert intercepted.value.status == 200
    expect(page.get_by_role("button", name="Enter", exact=True)).to_be_visible()
    assert session_cookie(page) is None


def whoami(base, page):
    response = page.request.get(f"{base}{AUTH}/check")
    assert response.status == 200
    return response.json()["data"]


@case("FIT-openan-portal-portal-shell-001")
def test_shell_requires_login_for_fresh_browser(browser_page):
    """FIT-openan-portal-portal-shell-001: Load the shell and require login without a session."""
    base, page, expect = browser_page
    page.add_init_script("localStorage.setItem('i18nextLng', 'en')")

    def check_login(auth_response):
        assert auth_response.status == 200
        auth = auth_response.json()["data"]
        assert auth["auth_required"] is True and auth["authenticated"] is False
        expect(page.locator('input[autocomplete="username"]')).to_be_visible()
        expect(page.locator('input[type="password"]')).to_be_visible()
        expect(page.get_by_role("button", name="Enter", exact=True)).to_be_visible()
        expect(page.locator("#root > *").first).to_be_visible()
        expect(page.get_by_role("navigation")).to_have_count(0)
        expect(page.get_by_role("main")).to_have_count(0)

    with page.expect_response(AUTH_CHECK) as first_check:
        document = page.goto(base + "/")
    assert document.status == 200 and document.headers["content-type"].startswith("text/html")
    expect(page).to_have_title("OpenAN Portal")
    check_login(first_check.value)

    page.context.clear_cookies()
    page.evaluate("localStorage.clear()")
    with page.expect_response(AUTH_CHECK) as second_check:
        page.reload()
    check_login(second_check.value)
    assert not any(cookie["name"] == "session_token" for cookie in page.context.cookies())


@case("FIT-openan-portal-portal-shell-002")
def test_admin_sign_in_loads_enabled_bundle_manifests(browser_page):
    """FIT-openan-portal-portal-shell-002: Sign in and render navigation from enabled manifests."""
    base, page, expect = browser_page
    source = Path(required("E2E_PORTAL_SOURCE"))
    entries = json.loads((source / "portal/bundled-plugins.json").read_text(encoding="utf-8"))
    expected = {entry["id"] for entry in entries if entry.get("enabled", True)}
    responses = []

    def record(response):
        if urlsplit(response.url).path.endswith("/plugin.manifest.json"):
            responses.append(response)

    page.on("response", record)
    page.goto(base)
    try:
        enter(page, expect)
        nav = page.get_by_role("navigation")
        for name in ("Registry Center", "Orchestration Center", "AN Ontology"):
            expect(nav.get_by_role("button", name=name, exact=True)).to_be_visible()
        observed = set()
        for response in responses:
            plugin = urlsplit(response.url).path.split("/")[-2]
            assert response.status == 200
            data = response.json()
            assert data["id"] == plugin and data["version"]
            observed.add(plugin)
        assert observed == expected
        expect(page.get_by_role("button", name="Enter", exact=True)).to_have_count(0)
    finally:
        if session_cookie(page):
            leave(page, expect)
    assert whoami(base, page)["authenticated"] is False


@case("FIT-openan-portal-portal-shell-003")
def test_login_resumes_protected_orchestration_deep_link(browser_page):
    """FIT-openan-portal-portal-shell-003: Open a protected deep link after signing in."""
    base, page, expect = browser_page
    url = f"{base}/orchestration"
    workflow_list = "**/rest/v1/orchestrate/workflows*"
    assert page.goto(url).status == 200
    expect(page.get_by_role("button", name="Enter", exact=True)).to_be_visible()
    expect(page.get_by_role("main")).to_have_count(0)
    assert page.url == url
    try:
        with page.expect_response(workflow_list) as listing:
            enter(page, expect)
        assert listing.value.status == 200
        expect(page.get_by_role("main").locator("> *").first).to_be_visible()
        assert page.url == url
    finally:
        if session_cookie(page):
            leave(page, expect)
    requests = []
    page.on("request", lambda request: requests.append(urlsplit(request.url).path))
    page.reload()
    expect(page.get_by_role("button", name="Enter", exact=True)).to_be_visible()
    assert f"{AUTH.rsplit('/auth', 1)[0]}/workflows" not in requests


@case("FIT-openan-portal-portal-shell-004")
def test_logout_revokes_session_across_protected_navigation_and_reload(browser_page):
    """FIT-openan-portal-portal-shell-004: Clear the authenticated session when signing out."""
    base, page, expect = browser_page
    page.goto(base)
    enter(page, expect)
    assert session_cookie(page) and whoami(base, page)["authenticated"] is True
    leave(page, expect)
    requests = []
    page.on("request", lambda request: requests.append(urlsplit(request.url).path))
    page.goto(f"{base}/registry")
    expect(page.get_by_role("button", name="Enter", exact=True)).to_be_visible()
    assert urlsplit(page.url).path == "/registry"
    page.reload()
    expect(page.get_by_role("button", name="Enter", exact=True)).to_be_visible()
    expect(page.get_by_role("navigation")).to_have_count(0)
    assert whoami(base, page)["authenticated"] is False
    assert not any(path.startswith("/api/registry-center/") for path in requests)


@case("FIT-openan-portal-portal-shell-005")
def test_shell_language_round_trips_through_reload(portal_page):
    """FIT-openan-portal-portal-shell-005: Preserve language between page loads."""
    base, page, expect = portal_page
    page.goto(base)
    nav = page.get_by_role("navigation")

    def check_language(settings, subtitle, language):
        expect(nav.get_by_role("button", name=settings, exact=True)).to_be_visible()
        expect(nav.get_by_text(subtitle, exact=True)).to_be_visible()
        assert page.evaluate("localStorage.getItem('i18nextLng')").startswith(language)

    nav.get_by_role("button", name="EN", exact=True).click()
    check_language("Settings", "Open Autonomous Networks", "en")
    nav.get_by_role("button", name="中", exact=True).click()
    check_language("设置", "开放自治网络", "zh")
    page.reload()
    check_language("设置", "开放自治网络", "zh")
    nav.get_by_role("button", name="EN", exact=True).click()
    check_language("Settings", "Open Autonomous Networks", "en")


@case("FIT-openan-portal-portal-shell-006")
def test_shell_theme_updates_document_and_survives_reload(portal_page):
    """FIT-openan-portal-portal-shell-006: Persist portal theme and document color scheme."""
    base, page, expect = portal_page
    page.goto(base)
    nav = page.get_by_role("navigation")

    def check_theme(theme):
        page.wait_for_function(
            "theme => localStorage.getItem('theme') === theme && "
            "document.documentElement.style.colorScheme === theme", arg=theme,
        )
        assert page.locator("html").evaluate("element => element.classList.contains('dark')") is (theme == "dark")

    sun = nav.locator("button").filter(has=page.locator("svg.lucide-sun"))
    moon = nav.locator("button").filter(has=page.locator("svg.lucide-moon"))
    expect(sun).to_be_visible()
    check_theme("dark")
    sun.click()
    check_theme("light")
    page.reload()
    expect(moon).to_be_visible()
    check_theme("light")
    moon.click()
    check_theme("dark")


def support_multiple_accounts(base, page):
    auth = whoami(base, page)
    if auth["single_account"]:
        pytest.skip("requires an authenticated Portal backed by a Center SQL user store")
    return auth


def open_user_management(page, expect):
    page.get_by_role("button", name="Settings", exact=True).click()
    with page.expect_response(f"**{AUTH}/users") as result:
        page.get_by_role("button", name="User Management", exact=True).click()
    page.wait_for_url("**/users")
    return result.value


@case("FIT-openan-portal-portal-shell-007")
def test_admin_user_management_requires_existing_session(browser_page):
    """FIT-openan-portal-portal-shell-007: Open user management as an authenticated administrator."""
    base, page, expect = browser_page
    support_multiple_accounts(base, page)
    page.goto(base)
    enter(page, expect)
    try:
        assert open_user_management(page, expect).status == 200
        expect(page.get_by_role("heading", name="User Management", exact=True)).to_be_visible()
        expect(page.get_by_role("row").filter(
            has=page.get_by_role("cell", name=oc_credentials()["username"], exact=True)
        )).to_be_visible()
    finally:
        leave(page, expect)
    requests = []
    page.on("request", lambda request: requests.append(urlsplit(request.url).path))
    page.reload()
    page.wait_for_url("**/users")
    expect(page.get_by_role("button", name="Enter", exact=True)).to_be_visible()
    assert f"{AUTH}/users" not in requests


@case("FIT-openan-portal-portal-shell-008")
def test_non_admin_cannot_open_user_menu_route_or_api(browser_page):
    """FIT-openan-portal-portal-shell-008: Restrict user administration to administrators."""
    base, page, expect = browser_page
    if not support_multiple_accounts(base, page)["registration_enabled"]:
        pytest.skip("requires self-registration enabled for the disposable SQL Center")
    credentials = {"username": fixture_id("fit-user"), "password": "aA9!" + secrets.token_urlsafe(20)}
    with client(base) as admin:
        login = admin.post(f"{AUTH}/login", json=oc_credentials())
        assert login.status_code == 200
        assert not login.json()["data"].get("must_change_password")
        new_user = page.request.post(f"{base}{AUTH}/register", data=credentials)
        assert new_user.status == 200 and new_user.json()["code"] == 201
        try:
            page.goto(base)
            enter(page, expect, credentials, role="user")
            nav = page.get_by_role("navigation")
            nav.get_by_role("button", name="Settings", exact=True).click()
            for label in ("Change Password", "Plugin Management"):
                expect(nav.get_by_role("button", name=label, exact=True)).to_be_visible()
            expect(nav.get_by_role("button", name="User Management", exact=True)).to_have_count(0)
            expect(nav.get_by_text("Admin", exact=True)).to_have_count(0)
            requests = []
            page.on("request", lambda request: requests.append(urlsplit(request.url).path))
            with page.expect_response("**/api/registry-center/**/agent-cards/manage*") as listed:
                page.goto(f"{base}/users")
            assert listed.value.status == 200
            page.wait_for_url("**/registry")
            expect(page.get_by_role("heading", name="User Management", exact=True)).to_have_count(0)
            assert f"{AUTH}/users" not in requests
            forbidden = page.request.get(f"{base}{AUTH}/users")
            assert forbidden.status == 403 and forbidden.json()["message"] == "Admin role required"
        finally:
            if session_cookie(page):
                leave(page, expect)
            removed = admin.delete(f"{AUTH}/users/{credentials['username']}")
            assert removed.status_code == 200
            users = admin.get(f"{AUTH}/users")
            assert users.status_code == 200
            assert all(user["username"] != credentials["username"] for user in users.json()["data"])
            admin.post(f"{AUTH}/logout")


@case("FIT-openan-portal-portal-shell-009")
def test_revoked_cookie_cannot_restore_protected_routes(browser_page):
    """FIT-openan-portal-portal-shell-009: Drop an expired session in the mounted application."""
    base, page, expect = browser_page
    support_multiple_accounts(base, page)
    page.goto(base)
    enter(page, expect)
    assert whoami(base, page)["role"] == "admin"
    original = session_cookie(page)
    with client(base) as external:
        response = external.post(f"{AUTH}/logout", cookies={"session_token": original["value"]})
        assert response.status_code == 200
    assert session_cookie(page)["value"] == original["value"]
    assert whoami(base, page)["authenticated"] is False
    assert open_user_management(page, expect).status == 401
    expect(page.get_by_role("button", name="Enter", exact=True)).to_be_visible()
    requests = []
    page.on("request", lambda request: requests.append(urlsplit(request.url).path))
    page.goto(f"{base}/registry")
    expect(page.get_by_role("button", name="Enter", exact=True)).to_be_visible()
    assert whoami(base, page)["authenticated"] is False
    assert not any(path.startswith("/api/registry-center/") for path in requests)
    page.context.clear_cookies()
    page.reload()
    expect(page.get_by_role("button", name="Enter", exact=True)).to_be_visible()
    assert whoami(base, page)["authenticated"] is False
