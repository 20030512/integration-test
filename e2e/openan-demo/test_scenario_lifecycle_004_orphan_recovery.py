# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""FIT-openan-demo-scenario-lifecycle-004: orphan recovery after a console
restart.

The existing lifecycle case stops a scenario from the same console process
that started it.  In a real deployment the console can crash or be restarted
while the scenario agents keep running; the next console must still see them
(via the instance.pid files in each workDir) and its stop must reap the
orphaned processes.

1. start console A, init the scenario, wait for the three agents to be
   healthy and record their PIDs and ports;
2. kill console A only (the scenario is NOT stopped, so the agents are
   orphaned);
3. start console B with the same environment (same agents dir, scenario
   dir, database) and read the scenario status;
4. stop the scenario through console B.

Expected result: console B reports the agents as running with the original
PIDs, stop terminates the orphaned processes (verified against the OS
process table and the agent ports), and the instance.pid files are removed.
"""

from __future__ import annotations

import subprocess
import time

import pytest

from _support.harness import (
    LIVE_ASSURANCE_AGENTS,
    Console,
    _pid_alive,
    copy_project,
    demo_repo,
    engine_env,
    free_port,
    port_serving,
)

SCENARIO = "live-assurance-demo"


def _status(console: Console, token: str) -> dict:
    response = console.request("GET", f"/api/v1/scenarios/{SCENARIO}/status", token)
    assert response.status_code == 200, response.text
    return response.json()


def _init(console: Console, token: str) -> dict:
    response = console.request("POST", f"/api/v1/scenarios/{SCENARIO}/init", token)
    assert response.status_code == 200, response.text
    return response.json()


def _kill_pid(pid: int) -> None:
    """Best-effort cleanup for failure paths; the happy path never needs it."""
    if not _pid_alive(pid):
        return
    subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                   capture_output=True, timeout=30)


def test_orphaned_scenario_agents_are_reaped_by_restarted_console(tmp_path, engine_python):
    demo_repo()
    allocations = copy_project(tmp_path, LIVE_ASSURANCE_AGENTS)
    env = engine_env(tmp_path / "mockagent")
    pids: dict[str, int] = {}
    try:
        # 1. console A initializes the scenario and reports healthy agents
        console_a = Console(engine_python, tmp_path, env, port=free_port())
        console_a.start()
        try:
            token = console_a.login()
            initialized = _init(console_a, token)
            assert initialized["status"] == "ready", initialized
            deadline = time.monotonic() + 90
            status = _status(console_a, token)
            while time.monotonic() < deadline:
                if status["status"] == "ready" and all(
                    agent["healthy"] and agent["pid"] for agent in status["agents"]
                ):
                    break
                time.sleep(0.5)
                status = _status(console_a, token)
            assert status["status"] == "ready", status
            for agent in status["agents"]:
                assert agent["running"] and agent["healthy"] and agent["pid"], agent
            assert set(a["id"] for a in status["agents"]) == set(LIVE_ASSURANCE_AGENTS)

            # the standalone runners stamp their real pid into the workDir; on
            # Windows a venv python launcher re-execs, so the console's managed
            # Popen pid may differ from the runner's own pid. The pid file is
            # the durable identity across console restarts.
            stamp_deadline = time.monotonic() + 30
            for agent_id in LIVE_ASSURANCE_AGENTS:
                pid_file = allocations[agent_id]["workDir"] / "instance.pid"
                while not pid_file.exists() and time.monotonic() < stamp_deadline:
                    time.sleep(0.25)
                assert pid_file.exists(), f"{agent_id} never wrote its instance.pid"
                pids[agent_id] = int(pid_file.read_text(encoding="utf-8").strip())
        finally:
            # 2. console A dies without stopping the scenario (agents orphaned)
            console_a.stop()

        # the agents survived the console crash
        for agent_id, pid in pids.items():
            assert _pid_alive(pid), f"{agent_id} died with the console"
            assert port_serving(allocations[agent_id]["port"])

        # 3. console B (fresh process, same environment) sees the orphans
        console_b = Console(engine_python, tmp_path, env, port=free_port())
        console_b.start()
        try:
            token_b = console_b.login()
            status = _status(console_b, token_b)
            assert status["status"] == "ready", status
            for agent in status["agents"]:
                assert agent["running"] is True, agent
                assert agent["pid"] == pids[agent["id"]], agent

            # 4. stop through console B reaps the orphaned processes
            stopped = console_b.request(
                "POST", f"/api/v1/scenarios/{SCENARIO}/stop", token_b
            )
            assert stopped.status_code == 200, stopped.text
            assert stopped.json()["status"] == "stopped"
        finally:
            console_b.stop()

        deadline = time.monotonic() + 30
        for agent_id, pid in pids.items():
            while _pid_alive(pid) and time.monotonic() < deadline:
                time.sleep(0.5)
            assert not _pid_alive(pid), f"{agent_id} (pid {pid}) survived the stop"
            assert not port_serving(allocations[agent_id]["port"])
            pid_file = allocations[agent_id]["workDir"] / "instance.pid"
            assert not pid_file.exists(), f"{agent_id} left its instance.pid behind"
    finally:
        # failure-path safety net: no orphaned agent process outlives the test
        for pid in pids.values():
            _kill_pid(pid)
