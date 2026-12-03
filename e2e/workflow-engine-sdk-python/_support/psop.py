# Copyright (c) 2026 Huawei Technologies Co., Ltd.
# All Rights Reserved.
# SPDX-License-Identifier: Apache-2.0

"""PSOP fixtures used by the FIT cases.

Each builder returns the PSOP JSON the case loads with ``Workflow.from_dict``,
so the fixture format is the same one the registry returns from ``load_psop``.
Malformed fixtures are returned with the fragment the case asserts on.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def _step(
    name: str,
    layer: int,
    *,
    subtasks: list[dict[str, Any]] | None = None,
    next_steps: list[dict[str, str]] | None = None,
    step_type: str = "AllSuccess",
    context_from: list[str] | None = None,
) -> dict[str, Any]:
    step: dict[str, Any] = {"name": name, "layer": layer, "type": step_type}
    if subtasks is not None:
        step["subtasks"] = subtasks
    if next_steps is not None:
        step["next"] = next_steps
    if context_from is not None:
        step["context_from"] = context_from
    return step


def _task(agent: str, description: str, skill: str = "", text: str | None = None) -> dict[str, Any]:
    task: dict[str, Any] = {"agent": agent, "skill": skill, "description": description}
    if text is not None:
        task["input"] = {"text": text}
    return task


def linear_psop() -> dict[str, Any]:
    """Three-step linear chain a -> b -> c -> endNode."""
    return {
        "id": "fit-linear",
        "name": "linear",
        "description": "FIT linear chain",
        "steps": [
            _step("a", 0, subtasks=[_task("agent-a", "task a")], next_steps=[{"step": "b"}]),
            _step("b", 1, subtasks=[_task("agent-b", "task b")], next_steps=[{"step": "c"}]),
            _step("c", 2, subtasks=[_task("agent-c", "task c")], next_steps=[{"step": "endNode"}]),
        ],
    }


def late_branch_psop() -> dict[str, Any]:
    """Diamond with a late join: a->b,c; b->d,q; c->d; d->s; s->p; q->m; p->m; m->endNode."""
    return {
        "id": "fit-late-branch",
        "name": "late-branch",
        "steps": [
            _step("a", 0, subtasks=[_task("agent-a", "task a")],
                  next_steps=[{"step": "b"}, {"step": "c"}]),
            _step("b", 1, subtasks=[_task("agent-b", "task b")],
                  next_steps=[{"step": "d"}, {"step": "q"}]),
            _step("c", 1, subtasks=[_task("agent-c", "task c")], next_steps=[{"step": "d"}]),
            _step("d", 2, subtasks=[_task("agent-d", "task d")], next_steps=[{"step": "s"}]),
            _step("q", 2, subtasks=[_task("agent-q", "task q")], next_steps=[{"step": "m"}]),
            _step("s", 3, subtasks=[_task("agent-s", "task s")], next_steps=[{"step": "p"}]),
            _step("p", 4, subtasks=[_task("agent-p", "task p")], next_steps=[{"step": "m"}]),
            _step("m", 5, subtasks=[_task("agent-m", "task m")],
                  next_steps=[{"step": "endNode"}]),
        ],
    }


def diamond_psop(context_from: list[str] | None = None) -> dict[str, Any]:
    """source -> left,right -> merge, with an optional context_from window on merge."""
    merge = _step("merge", 2, subtasks=[_task("agent-merge", "merge task")])
    if context_from is not None:
        merge["context_from"] = context_from
    return {
        "id": "fit-diamond",
        "name": "diamond",
        "steps": [
            _step("source", 0, subtasks=[_task("agent-source", "source task")],
                  next_steps=[{"step": "left"}, {"step": "right"}]),
            _step("left", 1, subtasks=[_task("agent-left", "left task")],
                  next_steps=[{"step": "merge"}]),
            _step("right", 1, subtasks=[_task("agent-right", "right task")],
                  next_steps=[{"step": "merge"}]),
            merge,
        ],
    }


def deep_chain_psop() -> dict[str, Any]:
    """source -> mid -> merge2 with context_from ["source"] on merge2."""
    return {
        "id": "fit-deep-chain",
        "name": "deep-chain",
        "steps": [
            _step("source", 0, subtasks=[_task("agent-source", "source task")],
                  next_steps=[{"step": "mid"}]),
            _step("mid", 1, subtasks=[_task("agent-mid", "mid task")],
                  next_steps=[{"step": "merge2"}]),
            _step("merge2", 2, subtasks=[_task("agent-merge", "merge task")],
                  context_from=["source"]),
        ],
    }


def malformed_psops() -> list[tuple[str, dict[str, Any], str]]:
    """Six malformed PSOPs and the validator fragment each one must produce."""
    duplicate = {
        "name": "dup-name",
        "steps": [
            _step("dup", 0, subtasks=[_task("a", "one")]),
            _step("dup", 1, subtasks=[_task("b", "two")]),
        ],
    }
    unknown_target = {
        "name": "unknown-target",
        "steps": [_step("a", 0, subtasks=[_task("a", "one")],
                        next_steps=[{"step": "z"}])],
    }
    self_cycle = {
        "name": "self-cycle",
        "steps": [_step("a", 0, subtasks=[_task("a", "one")],
                        next_steps=[{"step": "a"}])],
    }
    reserved = {
        "name": "reserved",
        "steps": [_step("endNode", 0, subtasks=[_task("a", "one")])],
    }
    mixed_context = {
        "name": "mixed-context",
        "steps": [
            _step("source", 0, subtasks=[_task("a", "one")], next_steps=[{"step": "sink"}]),
            _step("sink", 1, subtasks=[_task("b", "two")],
                  context_from=["*", "source"]),
        ],
    }
    blank_agent = {
        "name": "blank-agent",
        "steps": [_step("a", 0, subtasks=[_task("", "one")])],
    }
    return [
        ("duplicate", duplicate, "duplicate step 'dup'"),
        ("unknown-target", unknown_target, "references unknown step 'z'"),
        ("self-cycle", self_cycle, "contains a cycle"),
        ("reserved", reserved, "is reserved for a terminal route"),
        ("mixed-context", mixed_context, "cannot combine '*' with named context sources"),
        ("blank-agent", blank_agent, "has a subtask with blank agent"),
    ]


def conditional_fanout_psop() -> dict[str, Any]:
    """source has one unconditional edge to close and two conditional edges to a and b."""
    return {
        "id": "fit-conditional-fanout",
        "name": "conditional-fanout",
        "steps": [
            _step("source", 0, subtasks=[_task("agent-source", "source task")],
                  next_steps=[
                      {"step": "close"},
                      {"step": "a", "condition": "eligible"},
                      {"step": "b", "condition": "healthy"},
                  ]),
            _step("a", 1, subtasks=[_task("agent-a", "task a")]),
            _step("b", 1, subtasks=[_task("agent-b", "task b")]),
            _step("close", 1, subtasks=[_task("agent-close", "close task")]),
        ],
    }


def failing_step_psop() -> dict[str, Any]:
    """start (AllSuccess) -> dispatch (SelfLoop) -> aggregate (SelfLoop)."""
    return {
        "id": "fit-failing-step",
        "name": "failing-step",
        "steps": [
            _step("start", 0, subtasks=[_task("agent-start", "start task")],
                  next_steps=[{"step": "dispatch"}]),
            _step("dispatch", 1, step_type="SelfLoop",
                  subtasks=[_task("host", "dispatch task")],
                  next_steps=[{"step": "aggregate"}]),
            _step("aggregate", 2, step_type="SelfLoop",
                  subtasks=[_task("host", "aggregate task")]),
        ],
    }


def any_success_psop() -> dict[str, Any]:
    """fan is AnySuccess with a failing and a succeeding subtask, then report is SelfLoop."""
    return {
        "id": "fit-any-success",
        "name": "any-success",
        "steps": [
            _step("fan", 0, step_type="AnySuccess",
                  subtasks=[_task("agentA", "fast fail"), _task("agentB", "slow ok")],
                  next_steps=[{"step": "report"}]),
            _step("report", 1, step_type="SelfLoop",
                  subtasks=[_task("host", "report task")]),
        ],
    }


def remote_two_step_psop(agent: str = "mockagent_an-l4-ran-agent",
                         skill: str = "Analysis and Evaluation") -> dict[str, Any]:
    """A remote step 'diagnose' followed by a SelfLoop step 'report'."""
    return {
        "id": "fit-remote-two-step",
        "name": "remote-two-step",
        "steps": [
            _step("diagnose", 0,
                  subtasks=[_task(agent, "diagnose the network", skill)],
                  next_steps=[{"step": "report"}]),
            _step("report", 1, step_type="SelfLoop",
                  subtasks=[_task("host", "report the diagnosis")]),
        ],
    }


def one_remote_step_psop(agent: str, skill: str = "") -> dict[str, Any]:
    """One remote step only -- the shortest dispatch path."""
    return {
        "id": "fit-one-remote-step",
        "name": "one-remote-step",
        "steps": [_step("diagnose", 0, subtasks=[_task(agent, "diagnose the network", skill)])],
    }


def two_subtask_step_psop(first: str, first_skill: str,
                          second: str, second_skill: str) -> dict[str, Any]:
    """One step with two remote subtasks sharing a description, then a SelfLoop step."""
    return {
        "id": "fit-two-subtask-step",
        "name": "two-subtask-step",
        "steps": [
            _step("diagnose", 0, subtasks=[
                _task(first, "run the joint diagnosis", first_skill),
                _task(second, "run the joint diagnosis", second_skill),
            ], next_steps=[{"step": "aggregate"}]),
            _step("aggregate", 1, step_type="SelfLoop",
                  subtasks=[_task("host", "aggregate both diagnoses")]),
        ],
    }


def parallel_two_agent_psop(first: str, second: str) -> dict[str, Any]:
    """One step holding one remote subtask per agent."""
    return {
        "id": "fit-parallel-two-agent",
        "name": "parallel-two-agent",
        "steps": [
            _step("diagnose", 0, subtasks=[
                _task(first, "diagnose from the first domain"),
                _task(second, "diagnose from the second domain"),
            ]),
        ],
    }


def sequential_remote_psop(first: str, second: str) -> dict[str, Any]:
    """step1 (AllSuccess, first) -> step2 (AllSuccess, second)."""
    return {
        "id": "fit-sequential-remote",
        "name": "sequential-remote",
        "steps": [
            _step("step1", 0, subtasks=[_task(first, "first remote task")],
                  next_steps=[{"step": "step2"}]),
            _step("step2", 1, subtasks=[_task(second, "second remote task")]),
        ],
    }


def self_loop_chain_psop(names: tuple[str, ...] = ("step1", "step2", "step3")) -> dict[str, Any]:
    """A linear DAG whose every step is SelfLoop (no network path)."""
    steps = []
    for index, name in enumerate(names):
        edge = [{"step": names[index + 1]}] if index + 1 < len(names) else None
        steps.append(_step(name, index, step_type="SelfLoop",
                           subtasks=[_task("host", f"{name} task")],
                           next_steps=edge))
    return {"id": "fit-self-loop-chain", "name": "self-loop-chain", "steps": steps}


def failing_self_loop_psop() -> dict[str, Any]:
    """One-step SelfLoop workflow whose single task fails."""
    return {
        "id": "fit-failing-self-loop",
        "name": "failing-self-loop",
        "steps": [_step("only", 0, step_type="SelfLoop",
                        subtasks=[_task("host", "only task")])],
    }


def write_psop(tmp_dir: Path, filename: str, psop: dict[str, Any]) -> Path:
    """Write a PSOP fixture to disk so a case loads it the way a host would."""
    tmp_dir.mkdir(parents=True, exist_ok=True)
    path = tmp_dir / filename
    path.write_text(json.dumps(psop, ensure_ascii=False, indent=2), encoding="utf-8")
    return path
