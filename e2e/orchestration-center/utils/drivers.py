"""Subprocess lifecycle for the ``drivers/`` modules (stdlib only).

The pytest process stays dependency-free: drivers run under
``OC_DRIVER_PYTHON`` (an interpreter with the orchestration-center dependency
set) as subprocesses, and the test talks to them over plain HTTP through the
same curl transport used for every other call.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import time
from pathlib import Path

from utils.http import HttpResult, request

DRIVERS_DIR = Path(__file__).resolve().parent.parent / "drivers"
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


class DriverError(RuntimeError):
    """A driver subprocess could not be started, polled or stopped."""


def free_port() -> int:
    """One loopback port the OS currently hands out (bound then released)."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def _popen(command: list[str], *, log_path: Path, env: dict[str, str]) -> subprocess.Popen:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    handle = log_path.open("w", encoding="utf-8")
    try:
        return subprocess.Popen(
            command,
            stdout=handle,
            stderr=subprocess.STDOUT,
            cwd=str(DRIVERS_DIR),
            env=env,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=CREATE_NO_WINDOW,
        )
    except OSError as exc:
        handle.close()
        raise DriverError(f"cannot start driver {command[0]!r}: {exc}") from exc


def driver_env(oc_env, **overrides) -> dict[str, str]:
    """The driver subprocess environment: the test env plus explicit values."""
    env = {key: value for key, value in os.environ.items() if value is not None}
    env["PYTHONIOENCODING"] = "utf-8"
    for key, value in overrides.items():
        if value is None:
            env.pop(key, None)
        else:
            env[key] = str(value)
    return env


class HostDriver:
    """One running ``drivers/host_server.py`` process (the dispatch target)."""

    def __init__(self, python: str, *, host_name: str, port: int,
                 claims_path: Path, records_path: Path, state_path: Path,
                 log_path: Path, env: dict[str, str],
                 center_url: str = "", registry_url: str = "", spool_dir: str = ""):
        self.port = port
        self.base_url = f"http://127.0.0.1:{port}"
        command = [
            python,
            str(DRIVERS_DIR / "host_server.py"),
            "--port", str(port),
            "--host-name", host_name,
            "--claims", str(claims_path),
            "--records", str(records_path),
            "--state-output", str(state_path),
        ]
        if center_url:
            command += ["--center-url", center_url]
        if registry_url:
            command += ["--registry-url", registry_url]
        if spool_dir:
            command += ["--spool", spool_dir]
        self._process = _popen(command, log_path=log_path, env=env)
        self.log_path = log_path
        self.state_path = state_path
        self.records_path = records_path

    def wait_healthy(self, timeout: float = 30.0, interval: float = 0.5) -> None:
        deadline = time.monotonic() + timeout
        last = ""
        while time.monotonic() < deadline:
            if self._process.poll() is not None:
                raise DriverError(
                    f"host driver exited with code {self._process.returncode} "
                    f"before becoming healthy; log: {self._tail()}")
            try:
                res = request("GET", f"{self.base_url}/__e2e/health", timeout=5)
                last = f"HTTP {res.status}: {res.body[:200]}"
                if res.status == 200 and (res.json or {}).get("ok") is True:
                    return
            except Exception as exc:  # noqa: BLE001 - poll until the deadline
                last = str(exc)
            time.sleep(interval)
        raise DriverError(f"host driver not healthy after {timeout}s ({last})")

    def records(self) -> dict:
        res = request("GET", f"{self.base_url}/__e2e/records", timeout=15)
        if res.status != 200:
            raise DriverError(f"GET /__e2e/records -> HTTP {res.status}: {res.body[:200]}")
        payload = res.json
        if not isinstance(payload, dict):
            raise DriverError(f"/__e2e/records returned no object: {res.body[:200]}")
        return payload

    def post_jsonrpc(self, body: dict, timeout: int = 90) -> HttpResult:
        """Replay a captured A2A JSONRPC envelope against the live driver.

        Carries the ``A2A-Version`` header the a2a dispatcher requires: without
        it the request is treated as protocol 0.3 and rejected with
        VERSION_NOT_SUPPORTED before the host executor runs.
        """
        return request(
            "POST", f"{self.base_url}/a2a", json_body=body, timeout=timeout,
            headers=["A2A-Version: 1.0"],
        )

    def shutdown(self, timeout: float = 20.0) -> list[str]:
        """Graceful stop via /__e2e/shutdown; hard kill as the failure path."""
        problems = []
        try:
            request("POST", f"{self.base_url}/__e2e/shutdown", timeout=10)
        except Exception as exc:  # noqa: BLE001 - fall through to terminate
            problems.append(f"shutdown call failed ({exc})")
        try:
            self._process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self._process.terminate()
            try:
                self._process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self._process.kill()
                problems.append("driver had to be killed")
        return problems

    def _tail(self, limit: int = 1200) -> str:
        try:
            return self.log_path.read_text(encoding="utf-8", errors="replace")[-limit:]
        except OSError:
            return f"(log {self.log_path} unreadable)"


def run_sdk_driver(python: str, *, args: list[str], log_path: Path,
                   output_path: Path, env: dict[str, str],
                   timeout: float = 240.0) -> dict:
    """Run ``drivers/sdk_runner.py`` once to completion; return its outcome JSON."""
    command = [python, str(DRIVERS_DIR / "sdk_runner.py"), *args]
    log_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        proc = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            cwd=str(DRIVERS_DIR),
            env=env,
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired as exc:
        raise DriverError(f"sdk driver timed out after {timeout}s: {exc}") from exc
    except OSError as exc:
        raise DriverError(f"cannot start sdk driver: {exc}") from exc
    log_path.write_text(
        (proc.stdout or "") + "\n--- stderr ---\n" + (proc.stderr or ""),
        encoding="utf-8")
    if proc.returncode != 0:
        raise DriverError(
            f"sdk driver exited {proc.returncode}: {(proc.stderr or proc.stdout or '')[-800:]}")
    try:
        return json.loads(output_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise DriverError(
            f"sdk driver outcome unreadable ({exc}): {(proc.stdout or '')[-800:]}") from exc
