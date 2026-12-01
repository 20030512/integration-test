from __future__ import annotations

import hashlib
import time

# The Task-T extension every fixture card must declare for the dry run's
# agents.task_t_extension static check.
TASK_T_URI = "https://projects.tmforum.org/a2aproject/telecommunication/extensions/Task-T/v1"
ORGANIZATION = "e2e-orchestration-center"

# Reserved probe identity from the case table; never registered by the suite.
EMPTY_PROBE_ORG = "it-org"
EMPTY_PROBE_NAME = "it-empty-probe"


def unique_suffix() -> str:
    return hashlib.sha256(str(time.time_ns()).encode()).hexdigest()[:8]


def workflow_id(case: str) -> str:
    """A per-run PSOP id (the store only accepts [A-Za-z0-9_-])."""
    return f"e2e-sandbox-{case}-{unique_suffix()}"


# ---- AgentCard fixtures ---------------------------------------------------


def make_card(name: str, skill: str, description: str | None = None) -> dict:
    """A domain AgentCard declaring Task-T and exactly the given skill.

    The A2A endpoint is intentionally absent: the dry run must prove it never
    contacts a real agent (stub transport only).
    """
    return {
        "name": name,
        "description": description or f"E2E sandbox dry-run card for {name}",
        "version": "1.0.0",
        "provider": {"organization": ORGANIZATION},
        "capabilities": {
            "extensions": [
                {"uri": TASK_T_URI, "description": "Task-T structured prompt support", "required": False},
            ],
        },
        "defaultInputModes": ["text"],
        "defaultOutputModes": ["text"],
        "skills": [
            {"id": skill, "name": skill, "description": f"{skill} capability", "tags": ["e2e"]},
        ],
    }


# ---- PSOP fixtures ---------------------------------------------------------


def _task(agent: str, skill: str, description: str) -> dict:
    return {"description": description, "agent": agent, "skill": skill}


def _jump(step: str) -> dict:
    # Empty condition = unconditional jump (the engine bypasses on_route).
    return {"step": step, "condition": ""}


def _psop(psop_id: str, name: str, steps: list[dict]) -> dict:
    return {"id": psop_id, "name": name, "description": name, "steps": steps}


def linear_psop(psop_id: str, *, agent_a: str = "agent-a", skill_a: str = "skill-a",
                agent_b: str = "agent-b", skill_b: str = "skill-b") -> dict:
    """step_1 -> step_2 -> endNode, one subtask per step."""
    return _psop(psop_id, "e2e linear sandbox flow", [
        {"name": "step_1", "subtasks": [_task(agent_a, skill_a, "step one")], "next": [_jump("step_2")]},
        {"name": "step_2", "subtasks": [_task(agent_b, skill_b, "step two")], "next": [_jump("endNode")]},
    ])


def one_step_psop(psop_id: str, *, agent: str = "agent-a", skill: str = "skill-a") -> dict:
    return _psop(psop_id, "e2e one-step sandbox flow", [
        {"name": "step_1", "subtasks": [_task(agent, skill, "single step")], "next": [_jump("endNode")]},
    ])


def two_subtask_psop(psop_id: str, *, agent: str = "agent-a", skill: str = "skill-a") -> dict:
    """One step with two subtasks on the same agent/skill (template specificity)."""
    return _psop(psop_id, "e2e two-subtask sandbox flow", [
        {"name": "step_1",
         "subtasks": [_task(agent, skill, "first subtask"), _task(agent, skill, "second subtask")],
         "next": [_jump("endNode")]},
    ])


def parallel_merge_psop(psop_id: str, *, agent: str = "agent-a", skill: str = "skill-a") -> dict:
    """Two parallel diagnose steps merging into a SelfLoop merge step."""
    return _psop(psop_id, "e2e parallel sandbox flow", [
        {"name": "diagnose_city1", "subtasks": [_task(agent, skill, "diagnose city1")], "next": [_jump("merge")]},
        {"name": "diagnose_city2", "subtasks": [_task(agent, skill, "diagnose city2")], "next": [_jump("merge")]},
        {"name": "merge", "type": "SelfLoop",
         "context_from": ["diagnose_city1", "diagnose_city2"],
         "subtasks": [_task("workbench", "merge", "merge results")],
         "next": [_jump("endNode")]},
    ])


def cyclic_psop(psop_id: str, *, agent_a: str = "agent-a", skill_a: str = "skill-a",
                agent_b: str = "agent-b", skill_b: str = "skill-b") -> dict:
    """step_1 -> step_2 -> step_1 (static validation must reject it)."""
    return _psop(psop_id, "e2e cyclic sandbox flow", [
        {"name": "step_1", "subtasks": [_task(agent_a, skill_a, "step one")], "next": [_jump("step_2")]},
        {"name": "step_2", "subtasks": [_task(agent_b, skill_b, "step two")], "next": [_jump("step_1")]},
    ])


def missing_agent_psop(psop_id: str, *, agent_a: str = "agent-a", skill_a: str = "skill-a") -> dict:
    """step_2 references a task agent that has no registered card."""
    return _psop(psop_id, "e2e missing-agent sandbox flow", [
        {"name": "step_1", "subtasks": [_task(agent_a, skill_a, "step one")], "next": [_jump("step_2")]},
        {"name": "step_2", "subtasks": [_task("missing-agent", skill_a, "step two")], "next": [_jump("endNode")]},
    ])


def isolated_psop(psop_id: str, *, agent_a: str = "agent-a", skill_a: str = "skill-a",
                  agent_b: str = "agent-b", skill_b: str = "skill-b") -> dict:
    """step_1 -> endNode plus an isolated step_2 with no edges at all."""
    return _psop(psop_id, "e2e isolated-step sandbox flow", [
        {"name": "step_1", "subtasks": [_task(agent_a, skill_a, "step one")], "next": [_jump("endNode")]},
        {"name": "step_2", "subtasks": [_task(agent_b, skill_b, "step two")]},
    ])


def draft_snapshot(psop_id: str = "draft-workflow-001", *, agent: str = "agent-a",
                   skill: str = "skill-a") -> dict:
    """An unsaved editor snapshot; never stored through the workflow API."""
    return _psop(psop_id, "e2e unsaved editor snapshot", [
        {"name": "step_1", "subtasks": [_task(agent, skill, "draft step")], "next": [_jump("endNode")]},
    ])


def snapshot_missing_name() -> dict:
    """A malformed snapshot: the required `name` field is absent."""
    return {"id": "draft-invalid-snapshot", "steps": [
        {"name": "step_1",
         "subtasks": [{"description": "draft step", "agent": "agent-a", "skill": "skill-a"}],
         "next": [_jump("endNode")]},
    ]}


# ---- stub template fixtures ------------------------------------------------


def step_scoped_template(workflow_id: str) -> dict:
    """T1: targets step_1 subtask 0; response renders whitelisted variables."""
    return {
        "template_id": "T1",
        "workflow_id": workflow_id,
        "step": "step_1",
        "subtask_index": 0,
        "response_text": "stub {{step_name}}/{{skill}}",
    }


def agent_scoped_template() -> dict:
    """T2: targets one agent wherever it runs."""
    return {
        "template_id": "T2",
        "agent": "agent-b",
        "response_text": "agent-b default",
    }


def specificity_ladder_templates() -> list[dict]:
    """Five templates in ascending specificity order (generic first).

    The dry run must pick step+subtask_index (7) for subtask 0 and
    agent+skill (6) for subtask 1; see sandbox-verify-014.
    """
    return [
        {"template_id": "tpl-generic", "response_text": "generic response"},
        {"template_id": "tpl-card", "card_name": "agent-a", "response_text": "card response"},
        {"template_id": "tpl-agent", "agent": "agent-a", "response_text": "agent response"},
        {"template_id": "tpl-agent-skill", "agent": "agent-a", "skill": "skill-a",
         "response_text": "agent+skill response"},
        {"template_id": "tpl-step", "step": "step_1", "subtask_index": 0,
         "response_text": "step response"},
    ]


def boundary_templates(count: int) -> list[dict]:
    """`count` minimal generic templates (200 accepted / 201 rejected)."""
    return [{"response_text": f"tpl-{index}"} for index in range(count)]
