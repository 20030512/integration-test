"""PSOP-declared host resolution across SDK selection and Center validation."""
import json
import subprocess
import sys
from contextlib import ExitStack

import pytest
from workflow_engine import BearerAuth, Workflow

from _support.marks import case
from framework.center_deployment import LocalCenter, snapshot
from framework.live import OC, fixture_id, required, response_json
from framework.model_fixture import chat_model

CENTER_HOST = """
import json, sys
from orchestrate.core.model.psop import PSOP
document = json.load(sys.stdin)
try:
    print(json.dumps({"host": PSOP.model_validate(document).workflow_host_name()}))
except ValueError as error:
    print(json.dumps({"error": str(error)}))
"""


def local(name, task_host, explicit_host=None):
    workflow = {
        "id": fixture_id("fit-host-declaration"), "name": name,
        "steps": [{"name": "deliver", "type": "SelfLoop",
                   "subtasks": [{"agent": task_host, "skill": "echo", "description": "Host action"}],
                   "next": [{"step": "endNode", "condition": ""}]}],
    }
    if explicit_host is not None:
        workflow["workflow_host"] = explicit_host
    return workflow


def center_host(source, workflow):
    outcome = subprocess.run([sys.executable, "-c", CENTER_HOST], cwd=source, input=json.dumps(workflow),
                             capture_output=True, text=True, timeout=10, check=True)
    return json.loads(outcome.stdout.splitlines()[-1])


@case("FIT-workflow-engine-sdk-task-dispatch-009", priority="P1", execution="full",
      components="orchestration-center", environment="with-workload-cluster")
async def test_ranked_workflow_selection_uses_the_same_host_rule_as_center(case_dir, monkeypatch, capsys):
    """FIT-workflow-engine-sdk-task-dispatch-009: Resolve an explicit or SelfLoop host and skip candidates for another host."""
    source = snapshot(case_dir)
    monkeypatch.syspath_prepend(required("E2E_PY_SDK_REPO_PATH"))
    from examples.psop_reporting_demo import choose_workflow

    mine = "FIT Host Agent"
    other = "FIT Other Host"
    explicit = local("Primary Fit Work", mine, mine)
    old = local("Legacy Fit Work", mine)
    foreign = local("Foreign Fit Work", other)
    conflicting = local("Conflicting Fit Work", mine, other)
    for form in (explicit, old, foreign):
        actual = Workflow.from_dict(form).declared_host()
        assert center_host(source, form) == {"host": actual}
    assert Workflow.from_dict(explicit).declared_host() == Workflow.from_dict(old).declared_host() == mine
    with pytest.raises(ValueError) as invalid:
        Workflow.from_dict(conflicting).declared_host()
    assert mine in str(invalid.value) and other in str(invalid.value)

    def ranks(messages):
        prompt = messages[-1]["content"]
        assert foreign["name"] in prompt and explicit["name"] in prompt
        intent = prompt.split("## User Intent\n", 1)[1].split("\n\n", 1)[0]
        names = [foreign["name"]] if intent == "only the foreign workflow" else [foreign["name"], explicit["name"]]
        return json.dumps(names)

    with ExitStack() as cleanup:
        configuration, calls = cleanup.enter_context(chat_model(case_dir / "models.yml", ranks))
        center = LocalCenter(source, case_dir / "center", "file", **configuration)
        cleanup.callback(center.stop)
        center.start()
        center.wait_ready()
        editor = cleanup.enter_context(center.connect())
        token = center.log_in(editor)
        for workflow in (foreign, explicit, old):
            response_json(editor.post(f"{OC}/workflows", json={"psop": workflow}), 201)
            cleanup.callback(editor.delete, f"{OC}/workflows/{workflow['id']}")
        auth = BearerAuth(token)
        chosen = await choose_workflow(center.base_url, auth, True, "process my case", mine)
        assert chosen.id == explicit["id"]
        log = capsys.readouterr().out
        assert "skipped" in log and foreign["id"] in log and other in log
        with pytest.raises(RuntimeError) as refused:
            await choose_workflow(center.base_url, auth, True, "only the foreign workflow", mine)
        assert foreign["id"] in str(refused.value) and other in str(refused.value)
        assert len(calls) == 2
