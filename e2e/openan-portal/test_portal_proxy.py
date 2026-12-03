"""Exercise the served Portal through its production Nginx proxy template."""
import json
import shutil
import socket
import subprocess
from contextlib import ExitStack
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from time import monotonic
from urllib.parse import urlsplit

import httpx
import pytest

from framework.live import OC, REGISTRY, client, fit, required, setting
from test_portal_shell import enter

case = partial(fit, "openan-portal")
TRACE_ROUTE = "/rest/v1/observe/traces"


def free_port():
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        return server.getsockname()[1]


def stop_process(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def upstream(name):
    value = required(name).rstrip("/")
    url = urlsplit(value)
    assert url.scheme == "http" and url.hostname == "127.0.0.1" and url.port and not url.path, name
    return value


def nginx_gateway(stack, scratch, site, observation_port):
    nginx = setting("E2E_PORTAL_NGINX_EXECUTABLE") or shutil.which("nginx")
    if not nginx:
        pytest.skip("requires Nginx on the E2E controller and a completed Portal distribution")
    distribution = Path(required("E2E_PORTAL_DIST")).resolve()
    assert (distribution / "index.html").is_file()
    ports = [free_port(), free_port()]
    assert ports[0] != ports[1]
    source = (site / "scripts/openan-portal.nginx.conf").read_text(encoding="utf-8")
    for key, value in (
        ("listen __PORT1__", f"listen 127.0.0.1:{ports[0]}"),
        ("listen __PORT2__", f"listen 127.0.0.1:{ports[1]}"),
        ("__WEB_ROOT__", distribution.as_posix()),
        ("http://127.0.0.1:5000", upstream("REGISTRY_CENTER_URL")),
        ("http://127.0.0.1:5001", upstream("ORCHESTRATION_CENTER_URL")),
        ("http://127.0.0.1:5002", f"http://127.0.0.1:{observation_port}"),
    ):
        assert key in source, key
        source = source.replace(key, value)
    conf = scratch / "nginx.conf"
    (scratch / "logs").mkdir()
    (scratch / "logs/error.log").touch()
    (scratch / "temp").mkdir()
    conf.write_text(
        "worker_processes 1;\npid nginx.pid;\nerror_log stderr;\n"
        "events { worker_connections 64; }\nhttp {\n"
        'types { text/html html; text/css css; application/javascript js; application/json json; }\n'
        + source + "\n}\n", encoding="utf-8",
    )
    log_path = scratch / "nginx.log"
    logs = stack.enter_context(log_path.open("w", encoding="utf-8"))
    command = [nginx, "-p", scratch.as_posix() + "/", "-c", conf.as_posix()]
    process = subprocess.Popen([*command, "-g", "daemon off;"],
                               stdout=logs, stderr=subprocess.STDOUT)

    def shutdown():
        if process.poll() is not None:
            return
        try:
            subprocess.run([*command, "-s", "quit"], stdout=logs, stderr=subprocess.STDOUT, timeout=5, check=True)
            process.wait(timeout=5)
        except (OSError, subprocess.SubprocessError):
            stop_process(process)

    stack.callback(shutdown)
    base = f"http://127.0.0.1:{ports[0]}"
    deadline = monotonic() + 5
    with client(base) as probe:
        while process.poll() is None and monotonic() < deadline:
            try:
                if probe.get("/", timeout=.5).status_code == 200:
                    return base
            except httpx.TransportError:
                pass
            Event().wait(.1)
    pytest.fail(f"disposable Portal gateway could not serve its entry, see {log_path}")


def recovered_observation(stack, port, calls):
    class TraceHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            calls.append(self.path)
            if self.path != TRACE_ROUTE:
                self.send_error(404)
                return
            body = json.dumps({"code": 200, "status": "success", "data": [
                {"session_id": "fit-observation-restored", "psop_name": "Restored Trace", "status": "success"},
            ]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_):
            pass

    listener = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", port), TraceHandler))
    runner = Thread(target=listener.serve_forever, kwargs={"poll_interval": .05})
    runner.start()

    def stop():
        listener.shutdown()
        runner.join(timeout=2)
        assert not runner.is_alive()

    stack.callback(stop)


@case("FIT-openan-portal-subapp-mount-013")
def test_observation_upstream_outage_and_recovery_keep_portal_available(browser_page):
    """FIT-openan-portal-subapp-mount-013: Route around an unavailable observation backend and recover without Portal restart."""
    _, page, expect = browser_page
    site = Path(required("E2E_PORTAL_SOURCE"))
    observation_port = free_port()
    workspace = Path(__file__).resolve().parents[1] / ".test-output"
    workspace.mkdir(exist_ok=True)
    with ExitStack() as cleanup:
        scratch = Path(cleanup.enter_context(TemporaryDirectory(prefix="portal-nginx-", dir=workspace)))
        base = nginx_gateway(cleanup, scratch, site, observation_port)
        assert page.goto(base).status == 200
        enter(page, expect)
        nav = page.get_by_role("navigation")
        expect(nav).to_be_visible()
        obs = f"{base}/api/observe{TRACE_ROUTE}"
        assert page.request.get(obs).status == 502
        expect(nav).to_be_visible()
        expect(page.get_by_role("button", name="Enter", exact=True)).to_have_count(0)
        assert page.request.get(f"{base}/api/orchestrate{OC}/workflows").status == 200
        assert page.request.get(f"{base}/api/registry-center{REGISTRY}/agent-cards").status == 200

        calls = []
        recovered_observation(cleanup, observation_port, calls)
        response = page.request.get(obs)
        assert response.status == 200 and calls == [TRACE_ROUTE]
        assert response.json()["data"][0]["session_id"] == "fit-observation-restored"
        assert page.request.get(base).status == 200
        expect(nav).to_be_visible()
