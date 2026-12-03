import pytest

from framework.live import OC, oc_credentials, required


@pytest.fixture
def browser_page():
    base = required("OPENAN_PORTAL_URL")
    playwright = pytest.importorskip("playwright.sync_api")
    with playwright.sync_playwright() as runtime:
        browser = runtime.chromium.launch()
        context = browser.new_context(locale="en-US", timezone_id="UTC")
        try:
            page = context.new_page()
            page.set_default_timeout(10000)
            yield base.rstrip("/"), page, playwright.expect
        finally:
            context.close()
            browser.close()


@pytest.fixture
def portal_page(browser_page):
    base, page, _ = browser_page
    auth = f"{base}/api/orchestrate{OC}/auth"
    probe = page.request.get(f"{auth}/check")
    assert probe.ok, f"portal auth check returned HTTP {probe.status}"
    login_required = probe.json()["data"]["auth_required"]
    if login_required:
        login = page.request.post(f"{auth}/login", data=oc_credentials())
        assert login.ok, f"portal fixture login returned HTTP {login.status}"
        assert not login.json()["data"].get("must_change_password")
        assert any(cookie["name"] == "session_token" for cookie in page.context.cookies())
    try:
        yield browser_page
    finally:
        if login_required and any(cookie["name"] == "session_token" for cookie in page.context.cookies()):
            logout = page.request.post(f"{auth}/logout")
            assert logout.ok, f"portal fixture logout returned HTTP {logout.status}"
