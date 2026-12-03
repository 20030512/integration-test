"""Isolated live Orchestration Center processes and disposable databases."""

import os
import secrets
import select
import socket
import socketserver
import subprocess
import sys
from threading import Event, Lock, Thread
from time import monotonic

import bcrypt
import httpx
import pytest

from framework.live import OC, client, required, response_json, setting
from framework.sources import repository_snapshot
from framework.sql_databases import sql_storage


SUPPORTED_MODES = ("file", "postgresql", "mysql")


def password():
    return "aA9!" + secrets.token_urlsafe(24)


def snapshot(workspace):
    return repository_snapshot(required("OC_REPO_PATH"), setting("E2E_OC_REVISION") or "HEAD", workspace / "source")


def _free_port():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def storage(mode):
    return sql_storage(mode, "oc")


class LocalCenter:
    def __init__(self, source, root, mode, database=None, *, ssl_ca=None, ssl_leaf=None, ssl_client=None,
                 **configuration):
        self.source = source
        self.root = root
        self.root.mkdir()
        scheme = "https" if ssl_leaf else "http"
        self.base_url = f"{scheme}://127.0.0.1:{_free_port()}"
        self.ssl_ca = ssl_ca
        self.ssl_client = ssl_client
        self.mode = mode
        self.database = database
        self.bootstrap_secret = password()
        self.admin_secret = self.bootstrap_secret
        self.configuration = configuration
        if ssl_leaf:
            assert ssl_ca
            self.configuration.update(
                ORCH_ENABLE_HTTPS="true", ORCH_VERIFY_CLIENT=str(ssl_client is not None).lower(),
                ORCH_SSL_CERTFILE=ssl_leaf.certificate.as_posix(), ORCH_SSL_KEYFILE=ssl_leaf.key.as_posix(),
                ORCH_SSL_KEYFILE_PASSWORD=ssl_leaf.password_file.as_posix(), ORCH_SSL_CA_CERTS=ssl_ca.as_posix(),
            )
        self.process = None
        self._log = self.root / "server.log"

    def _environment(self):
        digest = bcrypt.hashpw(self.bootstrap_secret.encode(), bcrypt.gensalt(rounds=4)).decode()
        env = dict(os.environ,
                   ORCH_IP="127.0.0.1", ORCH_PORT=self.base_url.rsplit(":", 1)[1],
                   PORT=self.base_url.rsplit(":", 1)[1], ORCH_ENABLE_HTTPS="false",
                   ORCH_DATA_DIR=str(self.root), ORCH_ACCESS_PASSWORD=digest,
                   OC_ADMIN_INITIAL_PASSWORD=self.bootstrap_secret,
                   ORCH_DEPLOYMENT_MODE="single", PERSISTENCE_MODE=self.mode,
                   ORCH_EXTERNAL_AUTH_MODE="user", PYTHONPATH=str(self.source),
                   DATABASE_CONFIG_DIR=str(self.root / "db-profile"), PYTHONIOENCODING="utf-8",
                   )
        if self.database:
            env.update(self.database.environment())
        env.update(self.configuration)
        return env

    def start(self):
        assert self.process is None
        with self._log.open("w", encoding="utf-8") as logs:
            self.process = subprocess.Popen(
                [setting("OC_DRIVER_PYTHON") or sys.executable, "-m", "orchestrate.start"],
                cwd=self.source, env=self._environment(), stdout=logs, stderr=subprocess.STDOUT,
            )

    def wait_ready(self):
        deadline = monotonic() + 40
        with self.connect() as probe:
            while monotonic() < deadline and self.process.poll() is None:
                try:
                    if probe.get("/health", timeout=1).status_code == 200:
                        return
                except httpx.TransportError:
                    pass
                Event().wait(0.15)
        raise AssertionError(f"center did not become ready on {self.mode}; see {self._log}")

    def expect_startup_failure(self):
        assert self.process is not None
        assert self.process.wait(timeout=30) != 0
        with self.connect() as probe:
            with pytest.raises(httpx.TransportError):
                probe.get("/health", timeout=1)
        return self._log.read_text(encoding="utf-8", errors="replace")

    def stop(self):
        if self.process is None:
            return
        try:
            if self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait(timeout=8)
        finally:
            self.process = None

    def connect(self):
        return client(self.base_url, ca=str(self.ssl_ca) if self.ssl_ca else "",
                      cert=self.ssl_client.client_pair() if self.ssl_client else None)

    def log_in(self, session, *, external=False):
        route = "/api/v1/auth/token" if external else f"{OC}/auth/login"
        data = response_json(session.post(route, json={"username": "admin", "password": self.admin_secret}))
        if external:
            token = data["access_token"]
            session.headers["Authorization"] = f"Bearer {token}"
            return token

        if data["data"].get("must_change_password"):
            replacement = password()
            response_json(session.post(f"{OC}/auth/change-password", json={
                "old_password": self.admin_secret, "new_password": replacement,
            }))
            self.admin_secret = replacement
            self.log_in(session)
        return session.cookies.get("session_token")


class DatabaseGate:
    """Loopback forwarder for a single disposable database connection profile."""

    def __init__(self, target):
        self.target = target
        self._active = set()
        self._lock = Lock()
        self._open = True
        gate = self

        class Handler(socketserver.BaseRequestHandler):
            def handle(self):
                gate._forward(self.request)

        self._server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.port = self._server.server_address[1]
        self._worker = Thread(target=self._server.serve_forever, daemon=True)

    def _forward(self, downstream):
        try:
            with socket.create_connection(self.target, timeout=3) as upstream:
                endpoints = (downstream, upstream)
                with self._lock:
                    if not self._open:
                        return
                    self._active.update(endpoints)
                try:
                    while True:
                        ready, _, _ = select.select(endpoints, (), (), 1)
                        for endpoint in ready:
                            data = endpoint.recv(65536)
                            if not data:
                                return
                            peer = downstream if endpoint is upstream else upstream
                            peer.sendall(data)
                finally:
                    with self._lock:
                        self._active.difference_update(endpoints)
        except OSError:
            return

    def cut(self):
        with self._lock:
            self._open = False
            for connection in self._active:
                try:
                    connection.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def restore(self):
        with self._lock:
            self._open = True

    def __enter__(self):
        self._worker.start()
        return self

    def __exit__(self, *_exception):
        self.cut()
        self._server.shutdown()
        self._server.server_close()
        self._worker.join(timeout=5)
