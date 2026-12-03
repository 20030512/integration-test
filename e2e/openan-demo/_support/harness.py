# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""Self-contained mockagent deployment harness.

The additional openan-demo cases (scenario-lifecycle-003/004 and
registry-integration-001) drive a real mockagent engine, but never touch the
product repository working tree: a throwaway copy of ``<openan-demo>/mockagent``
(engine package + agent definitions + datasets + the live-assurance scenario)
is materialized under the pytest tmp directory, every declared port is
replaced by a dynamically allocated one, workDir values become absolute paths
inside the copy, and both the management console and the gateway are spawned
as child processes of the test interpreter.  The copy is deleted with the tmp
directory, so each case leaves zero residue on the product checkout.

Locating the openan-demo checkout (in precedence order):

1. the ``OPENAN_DEMO_REPO`` environment variable;
2. a sibling ``openan-demo`` directory next to ``integration-test``;
3. ``<integration-test>/openan-demo``.

The suite skips when no checkout is found, mirroring the env-gated style of
the existing deployment cases while staying zero-config on a standard
multi-repo workspace.

The test interpreter must provide the mockagent runtime dependencies
(fastapi / uvicorn / sqlalchemy / pyjwt / httpx / a2a-sdk / a2a-t-sdk /
workflow-exec-engine); the orchestration-center repository venv satisfies
them all.  Child processes reuse ``sys.executable``.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest

SUITE_DIR = Path(__file__).resolve().parents[1]           # e2e/openan-demo
INTEGRATION_ROOT = SUITE_DIR.parents[1]                   # integration-test

ADMIN_USER = "admin"
ADMIN_PASSWORD = "e2e-admin-password"
JWT_SECRET = "e2e-jwt-secret-0123456789abcdef0123456789"

COPY_IGNORE = shutil.ignore_patterns(
    "frontend", "tests", "__pycache__", "deploy", "tools", "registry_seed",
    "scripts", ".pytest_cache", "*.log", "instance.pid",
)

LIVE_ASSURANCE_AGENTS = [
    "an-l4-live-streaming-agent",
    "an-l4-assurance-agent",
    "an-l4-ran-agent",
]


def demo_repo() -> Path:
    """Locate the openan-demo checkout without touching it."""
    candidates = []
    override = os.environ.get("OPENAN_DEMO_REPO")
    if override:
        candidates.append(Path(override))
    candidates.append(INTEGRATION_ROOT.parent / "openan-demo")
    candidates.append(INTEGRATION_ROOT / "openan-demo")
    for candidate in candidates:
        if (candidate / "mockagent" / "mockagent_engine" / "gateway.py").is_file():
            return candidate
    pytest.skip("openan-demo checkout not found; set OPENAN_DEMO_REPO")


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def port_serving(port: int, timeout: float = 0.5) -> bool:
    try:
        response = httpx.get(f"http://127.0.0.1:{port}/health", timeout=timeout)
        return response.status_code == 200
    except Exception:
        return False


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            out = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}"],
                capture_output=True, text=True, timeout=15,
            ).stdout
            return str(pid) in out
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


ENGINE_REQUIREMENTS = [
    "sqlalchemy", "pyjwt", "fastapi", "uvicorn[standard]", "httpx",
    "python-multipart", "a2a-sdk[http-server]", "a2a-t-sdk",
]


def _importable(python: str, module: str) -> bool:
    probe = subprocess.run(
        [python, "-c", f"import {module}"],
        capture_output=True, timeout=60,
    )
    return probe.returncode == 0


def engine_python(base_python: str, dest: Path) -> str:
    """Provision (or reuse) an interpreter that can run the engine.

    Precedence: the ``OPENAN_DEMO_PYTHON`` environment variable, then any
    interpreter that already imports the full engine dependency set, and
    finally a throwaway venv under ``dest`` that installs the engine
    requirements from the package index plus an editable
    workflow-exec-engine from the sibling SDK checkout.  The venv lives in
    the pytest tmp tree and is removed with it; the test process itself
    gains no dependency.
    """
    override = os.environ.get("OPENAN_DEMO_PYTHON")
    if override:
        return override
    candidates = [sys.executable, base_python]
    for candidate in candidates:
        if all(_importable(candidate, module) for module in ENGINE_PROBE):
            return candidate
    venv = dest / "engine-venv"
    python = str(venv / "Scripts" / "python.exe")
    if not (venv / "pyvenv.cfg").exists():
        # build with the base interpreter, never with a venv python: a
        # venv-from-venv launcher re-execs itself, so the Popen pid and the
        # child's os.getpid() diverge and process management by pid breaks
        base_python = str(Path(sys.base_prefix) / "python.exe")
        creator = base_python if Path(base_python).exists() else sys.executable
        subprocess.run(
            [creator, "-m", "venv", str(venv)],
            check=True, capture_output=True, timeout=300,
        )
        install = subprocess.run(
            [python, "-m", "pip", "install", "--quiet",
             "--disable-pip-version-check", *ENGINE_REQUIREMENTS],
            capture_output=True, text=True, timeout=900,
        )
        if install.returncode != 0:
            pytest.skip(
                "cannot provision the engine venv from the package index; "
                f"set OPENAN_DEMO_PYTHON. pip said: {install.stderr[-500:]}"
            )
        sdk = INTEGRATION_ROOT.parent / "workflow-engine-sdk-python"
        if (sdk / "pyproject.toml").is_file():
            editable = subprocess.run(
                [python, "-m", "pip", "install", "--quiet",
                 "--disable-pip-version-check", "-e", str(sdk)],
                capture_output=True, text=True, timeout=900,
            )
            if editable.returncode != 0:
                pytest.skip(
                    "cannot install workflow-exec-engine into the engine venv; "
                    f"set OPENAN_DEMO_PYTHON. pip said: {editable.stderr[-500:]}"
                )
    return python


ENGINE_PROBE = ["sqlalchemy", "jwt", "fastapi", "uvicorn", "multipart", "dotenv"]


class ChildProcess:
    """A managed engine child process (console or gateway).

    stdout/stderr are redirected to a log file under the project copy so the
    assertion messages can show the engine output without blocking pipes.
    """

    def __init__(self, args: list[str], cwd: Path, env: dict[str, str],
                 port: int, log_path: Path):
        self.args = args
        self.cwd = cwd
        self.env = env
        self.port = port
        self.log_path = log_path
        self.proc: subprocess.Popen | None = None

    def start(self) -> None:
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        log = open(self.log_path, "ab")
        try:
            self.proc = subprocess.Popen(
                self.args, cwd=str(self.cwd), env=self.env,
                stdout=log, stderr=subprocess.STDOUT,
            )
        except Exception:
            log.close()
            raise

    def wait_endpoint(self, path: str, *, timeout: float = 60) -> httpx.Response:
        deadline = time.monotonic() + timeout
        last_error: Exception | None = None
        url = f"http://127.0.0.1:{self.port}{path}"
        while time.monotonic() < deadline:
            if self.proc is not None and self.proc.poll() is not None:
                raise AssertionError(
                    f"engine process exited with code {self.proc.returncode} "
                    f"before serving {url}\n{self.output()}"
                )
            try:
                response = httpx.get(url, timeout=2)
                if response.status_code == 200:
                    return response
                last_error = RuntimeError(f"HTTP {response.status_code}")
            except Exception as error:  # connection refused while booting
                last_error = error
            time.sleep(0.25)
        raise AssertionError(
            f"engine did not serve {url} within {timeout}s: {last_error}\n{self.output()}"
        )

    def output(self, lines: int = 60) -> str:
        if not self.log_path.exists():
            return ""
        text = self.log_path.read_text(encoding="utf-8", errors="replace")
        return "\n".join(text.splitlines()[-lines:])

    def stop(self) -> None:
        if self.proc is None:
            return
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=10)
        self.proc = None


def engine_env(project: Path, *, heartbeat: str = "off",
               registry_url: str | None = None,
               heartbeat_interval: int | None = None) -> dict[str, str]:
    """Environment for engine child processes rooted at the project copy."""
    env = os.environ.copy()
    env.update({
        "MOCK_AGENT_HOST": "127.0.0.1",
        "MOCK_AGENT_JWT_SECRET": JWT_SECRET,
        "MOCK_AGENT_ADMIN_PASSWORD": ADMIN_PASSWORD,
        "MOCK_AGENT_DB_PATH": str(project / "data" / "mockagent.db"),
        "MOCK_AGENT_AGENTS_DIR": str(project / "agents"),
        # copy_project() places the scenario assets next to the project copy
        "MOCK_AGENT_SCENARIOS_DIR": str(project.parent / "scenarios"),
        # keep dotenv away from any developer .env file in the source repo
        "MOCK_AGENT_ENV": str(project / "not-present.env"),
        "MOCK_AGENT_STUB_FALLBACK": "on",
        "MOCK_AGENT_DATASET_SEARCH": "on",
        "MOCK_AGENT_HEARTBEAT_ENABLED": heartbeat,
    })
    if registry_url is not None:
        env["MOCK_AGENT_REGISTRY_URL"] = registry_url
    if heartbeat_interval is not None:
        env["MOCK_AGENT_HEARTBEAT_INTERVAL"] = str(heartbeat_interval)
    return env


def copy_project(root: Path, agent_ids: list[str]) -> dict[str, dict]:
    """Materialize the throwaway mockagent copy under ``root``.

    Only the engine package, the requested agent directories (plus the shared
    baseline), the datasets and the live-assurance scenario assets are
    copied.  Each agent.json gets a dynamically allocated port and an
    absolute workDir inside the copy; returns ``{agent_id: {port, workDir}}``.
    """
    source = demo_repo() / "mockagent"
    project = root / "mockagent"
    shutil.copytree(source, project, ignore=COPY_IGNORE)
    agents = project / "agents"
    for entry in agents.iterdir():
        if entry.is_dir() and entry.name not in agent_ids:
            shutil.rmtree(entry)
    scenario = root / "scenarios"
    scenario.mkdir(parents=True, exist_ok=True)
    shutil.copytree(demo_repo() / "live-assurance-demo", scenario / "live-assurance-demo")
    allocations: dict[str, dict] = {}
    for agent_id in agent_ids:
        config_path = agents / agent_id / "agent.json"
        config = json.loads(config_path.read_text(encoding="utf-8"))
        port = free_port()
        work_dir = project / "work" / agent_id
        config["port"] = port
        config["workDir"] = str(work_dir)
        config_path.write_text(
            json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        allocations[agent_id] = {"port": port, "workDir": work_dir}
    return allocations


class Console:
    """The mockagent management console (``mockagent_engine.main``)."""

    def __init__(self, python: str, root: Path, env: dict[str, str], port: int):
        self.base = f"http://127.0.0.1:{port}"
        self.child = ChildProcess(
            [python, "-m", "uvicorn", "--factory",
             "mockagent_engine.main:create_app",
             "--host", "127.0.0.1", "--port", str(port)],
            cwd=root / "mockagent", env=env, port=port,
            log_path=root / "logs" / "console.log",
        )

    def start(self) -> "Console":
        self.child.start()
        self.child.wait_endpoint("/readyz")
        return self

    def login(self) -> str:
        response = httpx.post(
            f"{self.base}/api/v1/auth/login",
            json={"username": ADMIN_USER, "password": ADMIN_PASSWORD},
            timeout=30,
        )
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["role"] == "admin"
        return body["token"]

    def request(self, method: str, path: str, token: str, **kwargs) -> httpx.Response:
        headers = kwargs.pop("headers", {})
        headers["Authorization"] = f"Bearer {token}"
        return httpx.request(method, f"{self.base}{path}", headers=headers,
                             timeout=kwargs.pop("timeout", 120), **kwargs)

    def stop(self) -> None:
        self.child.stop()


class Gateway:
    """The single-port mockagent gateway (``mockagent_engine.gateway``)."""

    def __init__(self, python: str, root: Path, env: dict[str, str], port: int,
                 agent_ids: list[str]):
        self.base = f"http://127.0.0.1:{port}"
        self.child = ChildProcess(
            [python, "-m", "mockagent_engine.gateway",
             "--port", str(port), "--agents", ",".join(agent_ids)],
            cwd=root / "mockagent", env=env, port=port,
            log_path=root / "logs" / "gateway.log",
        )

    def start(self) -> "Gateway":
        self.child.start()
        self.response = self.child.wait_endpoint("/health")
        return self

    def health(self) -> dict:
        return httpx.get(f"{self.base}/health", timeout=10).json()

    def card(self, agent_id: str) -> dict:
        response = httpx.get(
            f"{self.base}/agents/{agent_id}/.well-known/agent-card.json",
            timeout=10,
        )
        assert response.status_code == 200, response.text
        return response.json()

    def stop(self) -> None:
        self.child.stop()


class _HeartbeatHandler(BaseHTTPRequestHandler):
    """Stub registry heartbeat endpoint; records every POST it receives."""

    def do_POST(self):  # noqa: N802 - BaseHTTPRequestHandler naming
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        parts = self.path.rstrip("/").split("/")
        # .../agent-cards/{org}/{name}/heartbeat -> the card name
        name = parts[-2] if len(parts) >= 2 and parts[-1] == "heartbeat" else parts[-1]
        with self.server.lock:
            self.server.beats.append({
                "path": self.path,
                "name": name,
                "dn": self.headers.get("X-SSL-Client-DN", ""),
                "at": time.monotonic(),
            })
        body = json.dumps({"interval": self.server.interval}).encode("utf-8")
        self.send_response(self.server.status_for(name))
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):  # silence the default stderr spam
        pass


class StubRegistry(ThreadingHTTPServer):
    """A stdlib stub of the registry heartbeat endpoint on an ephemeral port."""

    def __init__(self, *, interval: int = 1,
                 reject_names: set[str] | None = None):
        self.interval = interval
        self.reject_names = reject_names or set()
        self.beats: list[dict] = []
        self.lock = threading.Lock()
        self._serve_thread: threading.Thread | None = None
        super().__init__(("127.0.0.1", 0), _HeartbeatHandler)

    def start(self) -> "StubRegistry":
        """Begin accepting heartbeat requests on a daemon thread."""
        self._serve_thread = threading.Thread(
            target=self.serve_forever, name="stub-registry", daemon=True
        )
        self._serve_thread.start()
        return self

    @property
    def url(self) -> str:
        host, port = self.server_address[:2]
        return f"http://{host}:{port}"

    def status_for(self, name: str) -> int:
        return 404 if name in self.reject_names else 200

    def beats_for(self, name: str) -> list[dict]:
        with self.lock:
            return [beat for beat in self.beats if beat["name"] == name]

    def all_beats(self) -> list[dict]:
        with self.lock:
            return list(self.beats)
