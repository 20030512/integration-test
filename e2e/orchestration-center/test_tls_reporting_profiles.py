"""Real TLS, account and independently scoped reporting profiles."""
import json
import secrets
from contextlib import ExitStack, contextmanager
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from uuid import uuid4

import httpx
import pytest

from framework.center_deployment import LocalCenter, snapshot, storage
from framework.live import OC, client, fit, response_json
from framework.tls_fixture import CertificateAuthority
from oc_support.observation import BATCH_CONTENT_TYPE, INGEST_PATH, complete_run_batch
from test_ranked_retrieval import definition, store

case = partial(fit, "orchestration-center")
PSOPS = "/api/v1/orchestrate/psop"
SOURCE = "urn:openan:host:fit-isolated-report"
ORIGIN = "https://portal.fixture.invalid"


def body_for(workflow, identity, source):
    return complete_run_batch(identity, workflow["id"], workflow["revision"], source=source,
                              reply_text="FIT scoped terminal reply")


def report(session, body, authorization=None):
    headers = {"Content-Type": BATCH_CONTENT_TYPE}
    if authorization:
        headers["Authorization"] = f"Bearer {authorization}"
    return session.post(INGEST_PATH, json=body, headers=headers)


def remove_record(session, identity):
    response = session.delete(f"{OC}/execution-records/{identity}")
    assert response.status_code in (200, 404)


def tls_material(root, profile):
    if profile not in ("mtls", "https"):
        return {}
    ca = CertificateAuthority(root / "certs")
    return {"ssl_ca": ca.trust, "ssl_leaf": ca.leaf("center-fixture", server=True),
            "ssl_client": ca.leaf("fit-caller") if profile == "mtls" else None}


@case("FIT-orchestration-center-feature-configuration-004")
@pytest.mark.parametrize(("mode", "auth", "allowlisted"), [
    ("file", "user", False),
    ("postgresql", "bearer", False), ("postgresql", "bearer", True),
    ("mysql", "mtls", False), ("mysql", "mtls", True),
])
def test_legacy_psop_auth_and_reporting_identity_are_gated_independently(mode, auth, allowlisted, tmp_path):
    """FIT-orchestration-center-feature-configuration-004: Admit reporting only from account or explicitly scoped hosts."""
    workflow = definition("FIT observation identity")
    grants = {SOURCE: {"token_env": "FIT_OBS_TOKEN", "psop_ids": [workflow["id"]]}}
    external = secrets.token_urlsafe(32)
    observation = secrets.token_urlsafe(32)
    with ExitStack() as cleanup:
        backend = cleanup.enter_context(storage(mode))
        center = LocalCenter(snapshot(tmp_path), tmp_path / "runtime", mode, backend,
                             ORCH_EXTERNAL_AUTH_MODE=auth, ORCH_API_TOKEN=external,
                             OPENAN_EXECUTION_HOSTS=json.dumps(grants) if allowlisted else "",
                             FIT_OBS_TOKEN=observation, **tls_material(tmp_path, auth))
        cleanup.callback(center.stop)
        center.start()
        center.wait_ready()
        editor, reader = [cleanup.enter_context(center.connect()) for _ in range(2)]
        center.log_in(editor)
        if auth == "user":
            center.log_in(reader, external=True)
        elif auth == "bearer":
            reader.headers["Authorization"] = f"Bearer {external}"
        store(editor, cleanup, [workflow])
        published = response_json(reader.get(f"{PSOPS}/{workflow['id']}"))["data"]
        actual_source = published.get("execution_reporting_source")
        assert bool(actual_source) is (auth == "user")
        identity = str(uuid4())
        events_path = f"{OC}/executions/{identity}/events"

        if not (auth == "user" or allowlisted):
            assert "revision" not in published
            # Legacy retrieval does not issue an observation revision when reporting is disabled.
            published = published | {"revision": "a" * 64}
        if auth != "user":
            denied = report(reader, body_for(published, identity, SOURCE))
            assert denied.status_code == 403 and denied.json()["code"] == "INVALID_HOST_CREDENTIAL"
        if auth == "user" or allowlisted:
            batch = body_for(published, identity, actual_source or SOURCE)
            accepted = report(reader, batch, observation if allowlisted else None)
            assert response_json(accepted)["accepted"] == len(batch)
            cleanup.callback(remove_record, editor, identity)
            assert [row["event"] for row in response_json(editor.get(events_path))["events"]] == batch
            result = response_json(editor.get(f"{OC}/execution-records/{identity}"))["data"]
            assert result["status"] == "success" and result["psop_id"] == workflow["id"]
        else:
            denied = report(reader, body_for(published, identity, SOURCE), observation)
            assert denied.status_code in (401, 403) and denied.json()["code"] == "INVALID_HOST_CREDENTIAL"
            assert editor.get(events_path).status_code == 404
            assert editor.get(f"{OC}/executions/{identity}/stream").status_code == 404


@contextmanager
def terminate_tls(upstream, leaf):
    class Handler(BaseHTTPRequestHandler):
        def flow(self):
            permitted = {"authorization", "origin", "cookie", "content-type", "access-control-request-headers",
                         "access-control-request-method"}
            headers = {name: value for name, value in self.headers.items() if name.lower() in permitted}
            headers.update({"X-Forwarded-Proto": "https", "X-Forwarded-For": "192.0.2.28"})
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            with client(upstream) as backend:
                result = backend.request(self.command, self.path, headers=headers, content=body)
            self.send_response(result.status_code)
            for name, value in result.headers.multi_items():
                if name.startswith("access-control-") or name in {"content-type", "set-cookie", "vary"}:
                    self.send_header(name, value)
            self.send_header("Content-Length", str(len(result.content)))
            self.end_headers()
            self.wfile.write(result.content)

        do_OPTIONS = do_GET = do_POST = flow

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.socket = leaf.server_context().wrap_socket(server.socket, server_side=True)
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": .05})
        worker.start()
        try:
            yield f"https://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            worker.join(timeout=3)
            assert not worker.is_alive()


@case("FIT-orchestration-center-feature-configuration-006")
@pytest.mark.parametrize(("profile", "mode"), [("http", "file"), ("https", "postgresql"),
                                                ("mtls", "mysql"), ("proxy", "file")])
def test_authentication_transport_and_browser_cookie_security(profile, mode, tmp_path):
    """FIT-orchestration-center-feature-configuration-006: Exercise direct HTTPS, mutual TLS and trusted TLS termination."""
    workflow = definition("FIT TLS accepted workflow")
    with ExitStack() as cleanup:
        database = cleanup.enter_context(storage(mode))
        settings = {"ORCH_EXTERNAL_AUTH_MODE": "mtls" if profile == "mtls" else "user"}
        if profile == "proxy":
            settings.update(ORCH_PUBLIC_SCHEME="https", ORCH_FORWARDED_ALLOW_IPS="127.0.0.1", CORS_ORIGINS=ORIGIN)
        mounts = tls_material(tmp_path, profile)
        center = LocalCenter(snapshot(tmp_path), tmp_path / "runtime", mode, database, **(settings | mounts))
        cleanup.callback(center.stop)
        center.start()
        center.wait_ready()
        editor = cleanup.enter_context(center.connect())
        center.log_in(editor)
        if profile == "proxy":
            assert "session_token" in editor.cookies, "test login must produce a session"
            editor.headers["Authorization"] = "Bearer " + editor.cookies["session_token"]
        store(editor, cleanup, [workflow])
        endpoint = f"{PSOPS}/{workflow['id']}"

        if profile == "mtls":
            assert response_json(editor.get(endpoint))["data"]["id"] == workflow["id"]
            no_cert = cleanup.enter_context(client(center.base_url, ca=str(mounts["ssl_ca"])))
            with pytest.raises(httpx.TransportError):
                no_cert.get(endpoint)
            other_ca = CertificateAuthority(tmp_path / "foreign")
            foreign = cleanup.enter_context(client(center.base_url, ca=str(mounts["ssl_ca"]),
                                                   cert=other_ca.leaf("unknown").client_pair()))
            with pytest.raises(httpx.TransportError):
                foreign.get(endpoint)
            return

        if profile != "proxy":
            program = cleanup.enter_context(center.connect())
            assert program.get(endpoint).status_code == 401
            center.log_in(program, external=True)
            assert response_json(program.get(endpoint))["data"]["id"] == workflow["id"]
            login = editor.post(f"{OC}/auth/login", json={"username": "admin", "password": center.admin_secret})
            cookie = login.headers["set-cookie"].lower()
            assert "httponly" in cookie and "samesite=lax" in cookie
            assert ("secure" in cookie) is (profile == "https")
            return

        ca = CertificateAuthority(tmp_path / "proxy-ca")
        gateway = cleanup.enter_context(terminate_tls(center.base_url, ca.leaf("fit-tls-proxy", server=True)))
        browser = cleanup.enter_context(client(gateway, ca=str(ca.trust)))
        preflight = browser.options(f"{OC}/auth/login", headers={
            "Origin": ORIGIN, "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        })
        assert preflight.status_code == 200 and preflight.headers["access-control-allow-origin"] == ORIGIN
        login = browser.post(f"{OC}/auth/login", headers={"Origin": ORIGIN},
                             json={"username": "admin", "password": center.admin_secret})
        assert response_json(login)["data"]["role"] == "admin"
        cookie = login.headers["set-cookie"].lower()
        assert all(item in cookie for item in ("httponly", "secure", "samesite=lax"))
        assert response_json(browser.get(f"{OC}/workflows/{workflow['id']}",
                                         headers={"Origin": ORIGIN}))["data"]["id"] == workflow["id"]
        token = response_json(browser.post("/api/v1/auth/token", json={
            "username": "admin", "password": center.admin_secret,
        }))["access_token"]
        browser.headers["Authorization"] = f"Bearer {token}"
        published = response_json(browser.get(endpoint))["data"]
        identity = str(uuid4())
        events = body_for(published, identity, published["execution_reporting_source"])
        transport = httpx.HTTPTransport(local_address="127.0.0.2", trust_env=False)
        with httpx.Client(base_url=center.base_url, transport=transport, timeout=5) as plain:
            refused = report(plain, events, token)
        assert refused.status_code == 403 and refused.json()["code"] == "HTTPS_REQUIRED"
        assert response_json(report(browser, events))["accepted"] == len(events)
        cleanup.callback(remove_record, editor, identity)
        stored = response_json(browser.get(f"{OC}/execution-records/{identity}"))["data"]
        assert stored["status"] == "success"
