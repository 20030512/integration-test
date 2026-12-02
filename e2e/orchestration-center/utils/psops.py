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


def unique_workflow_id(prefix: str) -> str:
    """A per-run PSOP id for the non-sandbox topics (bpmn/pq/…)."""
    return f"{prefix}-{unique_suffix()}"


# ---- AgentCard fixtures ---------------------------------------------------


def make_card(name: str, skill: str, description: str | None = None) -> dict:
    """A domain AgentCard declaring Task-T and exactly the given skill.

    The A2A binding points at a deliberately dead endpoint: a dry run must
    prove it never contacts a real agent (the stub transport answers), and a
    real dispatch attempt would fail loudly. The interfaces entry itself is
    required citizenship: every host transport loads all registered cards and
    rejects the whole batch when one card declares no interfaces.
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
        "supportedInterfaces": [
            {"protocolBinding": "JSONRPC", "protocolVersion": "1.0",
             "url": "http://127.0.0.1:1/a2a"},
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


def branching_bpmn_psop(psop_id: str, *, name: str = "e2e bpmn branching export") -> dict:
    """Two conditional branches merging into endNode (bpmn-export-001).

    ``decide`` holds two non-unconditional jumps (``fast``/``slow``) whose
    targets both jump to ``endNode``, so the graph has one branch point, at
    least three step edges and a name distinct from the id.
    """
    return _psop(psop_id, name, [
        {"name": "decide", "subtasks": [_task("agent-a", "skill-a", "classify the request")],
         "next": [
             {"step": "fast_path", "condition": "priority == 'high'"},
             {"step": "slow_path", "condition": "priority == 'low'"},
         ]},
        {"name": "fast_path", "subtasks": [_task("agent-a", "skill-a", "fast handling")],
         "next": [_jump("endNode")]},
        {"name": "slow_path", "subtasks": [_task("agent-b", "skill-b", "slow handling")],
         "next": [_jump("endNode")]},
    ])


def role_bound_psop(psop_id: str, *, role: str, role_skill: str,
                    role_version: str = "1.0.0",
                    catalog_version: str = "spg-v1") -> dict:
    """A role-bound PSOP: step_1's subtask binds to a catalog role (015)."""
    return _psop(psop_id, "e2e role-bound sandbox flow", [
        {"name": "step_1",
         "subtasks": [{
             "description": f"role task for {role}",
             "agent": role,
             "skill": role_skill,
             "binding": "role",
             "role_version": role_version,
         }],
         "next": [_jump("endNode")]},
    ]) | {"catalog_version": catalog_version}


def remote_selfloop_psop(psop_id: str, *, remote_agent: str = "agent-a",
                         remote_skill: str = "skill-a",
                         local_agent: str = "e2e-workbench") -> dict:
    """One remote A2A-T task plus one local SelfLoop step (observation-001)."""
    return _psop(psop_id, "e2e observation remote and self flow", [
        {"name": "remote_step",
         "subtasks": [_task(remote_agent, remote_skill, "remote fixed reply task")],
         "next": [_jump("merge")]},
        {"name": "merge", "type": "SelfLoop",
         "subtasks": [_task(local_agent, "merge", "merge the remote reply")],
         "next": [_jump("endNode")]},
    ])


def host_owned_selfloop_psop(psop_id: str, *, host: str) -> dict:
    """A single SelfLoop step owned by ``host`` (dispatch-proof cases).

    Declares ``workflow_host`` so the center dispatches to exactly that host;
    the SelfLoop task is executed locally by the host's control point, so the
    dispatch chain is deterministic without any remote domain agent.
    """
    return _psop(psop_id, f"e2e dispatch fixture for {host}", [
        {"name": "step_1", "type": "SelfLoop",
         "subtasks": [_task(host, "e2e-dispatch", "host-owned self step")],
         "next": [_jump("endNode")]},
    ]) | {"workflow_host": host}


# ---- role-bound fixtures (batch A: generation / role execution) -----------

# The catalog the product ships (etc/config/role_catalog/spg-v1.json): the
# role and skill the committed fixtures/role-registry-e2e.json serves. The
# deterministic model stub plans exactly these capabilities for intents that
# name them through the ``capability:`` marker.
ROLE_ID = "ig1526a-ran-energy-optimization"
ROLE_VERSION = "1.0.0"
ROLE_SKILL_ID = "explore-energy-intent"
ROLE_SKILL_NAME = "节能意图探索"
ROLE_SCOPE = "technical-demo/city-a/ran-a"
ROLE_CATALOG_VERSION = "spg-v1"
TECHNICAL_INSTANCE_A = "technical-a"
TECHNICAL_AGENT_A = "Technical RAN A"


def role_task(description: str, *, agent: str = ROLE_ID, skill: str = ROLE_SKILL_ID,
              role_version: str = ROLE_VERSION, binding_group: str | None = None) -> dict:
    """One role-bound task; the (role, version, skill) triple must exist in
    the approved catalog and the instance registry for resolution to succeed."""
    task = {
        "description": description,
        "agent": agent,
        "skill": skill,
        "binding": "role",
        "role_version": role_version,
    }
    if binding_group is not None:
        task["binding_group"] = binding_group
    return task


def role_psop(psop_id: str, name: str, *, description: str = "e2e role pilot step") -> dict:
    """A single role-bound step (role-execution-001).

    One role task resolves to exactly one registry instance inside
    ``ROLE_SCOPE``, so preview/execute selection is deterministic while the
    controlled description edit still changes the resolution fingerprint.
    ``catalog_version`` names the bundled catalog (spg-v1) — PSOP validation
    requires it for role-bound workflows.
    """
    return _psop(psop_id, name, [
        {"name": "role_step", "type": "AllSuccess",
         "subtasks": [role_task(description)],
         "next": [_jump("endNode")]},
    ]) | {"catalog_version": ROLE_CATALOG_VERSION}


def pagination_psops(prefix: str, count: int = 5) -> list[dict]:
    """``count`` uniquely named one-step PSOPs for workflow-query-001."""
    suffix = unique_suffix()
    return [
        _psop(f"{prefix}-{index}-{suffix}", f"e2e pagination fixture {suffix} {index}", [
            {"name": "step_1",
             "subtasks": [_task("agent-a", "skill-a", f"pagination step {index}")],
             "next": [_jump("endNode")]},
        ])
        for index in range(1, count + 1)
    ]


def host_card(name: str, url: str) -> dict:
    """An AgentCard for a driver host: JSONRPC A2A interface at ``url``.

    Mirrors the bundled host_agent card structure (samples/agentcard/instances):
    Task-T capability declared, no security schemes, so the center dispatches
    it without credentials. The JSONRPC binding routes the A2A ``message/send``
    endpoint at the card URL's path.
    """
    return {
        "name": name,
        "description": f"E2E driver host card for {name}",
        "version": "1.0.0",
        "provider": {"organization": ORGANIZATION, "url": url},
        "capabilities": {
            "streaming": True,
            "pushNotifications": False,
            "extendedAgentCard": False,
            "extensions": [
                {"uri": TASK_T_URI, "description": "Task-T structured prompt support",
                 "required": False},
            ],
        },
        "defaultInputModes": ["text"],
        "defaultOutputModes": ["text"],
        "skills": [
            {"id": "e2e-dispatch", "name": "e2e-dispatch",
             "description": "deterministic host skill", "tags": ["e2e"]},
        ],
        "supportedInterfaces": [
            {"protocolBinding": "JSONRPC", "protocolVersion": "1.0", "url": url},
        ],
    }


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
