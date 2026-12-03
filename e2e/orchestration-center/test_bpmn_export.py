"""The 26-winter bpmn-export FIT case for orchestration-center.

Every function maps to one reviewed case in
docs/plans/26-winter/testcases-orchestration-center.csv. The chain under test
is the PSOP -> BPMN 2.0 conversion served on the internal workflow route and
the external PSOP route. The XML is parsed (``xml.etree.ElementTree``, stdlib)
and compared structurally; it is never compared as text. The final step of the
case is cleanup.
"""

import re
from urllib.parse import unquote

import pytest
from xml.etree import ElementTree as ET

from oc_support.psops import branching_bpmn_psop, unique_workflow_id

pytestmark = [
    getattr(pytest.mark, "orchestration-center"),
    getattr(pytest.mark, "with-workload-cluster"),
    getattr(pytest.mark, "registry-center"),
]

BPMN_NS = "http://www.omg.org/spec/BPMN/20100524/MODEL"
BPMNDI_NS = "http://www.omg.org/spec/BPMN/20100524/DI"

# decide -> (fast_path | slow_path) -> endNode: 3 steps, 4 step edges.
STEP_NAMES = ("decide", "fast_path", "slow_path")


def _delete_workflow_best_effort(oc, workflow_id):
    res = oc.delete_workflow(workflow_id)
    if res.status not in (200, 404):
        raise RuntimeError(f"DELETE workflow {workflow_id} -> HTTP {res.status}")


def _assert_xml_response(res, label):
    """200 application/xml with an inline BPMN Content-Disposition; parsed root."""
    assert res.status == 200, f"{label}: HTTP {res.status}: {res.body[:300]}"
    content_type = res.header("content-type") or ""
    assert content_type.startswith("application/xml"), \
        f"{label}: content-type is {content_type!r}"
    disposition = res.header("content-disposition") or ""
    assert disposition.startswith("inline"), f"{label}: disposition is {disposition!r}"
    assert "filename=" in disposition and "filename*=UTF-8''" in disposition, \
        f"{label}: disposition carries no filename pair: {disposition!r}"
    assert res.body.strip(), f"{label}: empty XML body"
    try:
        root = ET.fromstring(res.body)
    except ET.ParseError as exc:
        raise AssertionError(f"{label}: XML parse failed: {exc}: {res.body[:200]}") from exc
    assert root.tag == f"{{{BPMN_NS}}}definitions", \
        f"{label}: root is {root.tag!r}, not bpmn:definitions"
    return root, disposition


def _local_counts(root, namespace, local):
    return [element for element in root.iter(f"{{{namespace}}}{local}")]


def _assert_bpmn_structure(root, label):
    """One startEvent/endEvent, one task per step, one gateway, one flow per edge, DI parity."""
    process = root.find(f"{{{BPMN_NS}}}process")
    assert process is not None, f"{label}: no bpmn:process element"

    tasks = _local_counts(process, BPMN_NS, "task")
    task_names = {task.get("name") for task in tasks}
    assert task_names == set(STEP_NAMES), \
        f"{label}: bpmn:task names {sorted(task_names)} != {sorted(STEP_NAMES)}"
    assert len(tasks) == len(STEP_NAMES), f"{label}: {len(tasks)} tasks"

    assert len(_local_counts(process, BPMN_NS, "startEvent")) == 1, f"{label}: startEvent count"
    assert len(_local_counts(process, BPMN_NS, "endEvent")) == 1, f"{label}: endEvent count"

    gateways = _local_counts(process, BPMN_NS, "exclusiveGateway")
    assert len(gateways) == 1, \
        f"{label}: branch point must map to exactly one exclusiveGateway, got {len(gateways)}"

    flows = _local_counts(process, BPMN_NS, "sequenceFlow")
    # Start_1->decide, decide->GW, GW->fast_path, GW->slow_path,
    # fast_path->End_1, slow_path->End_1.
    assert len(flows) == 6, \
        f"{label}: expected 6 sequenceFlows (one per step edge + start/end), got {len(flows)}"
    conditions = [flow.find(f"{{{BPMN_NS}}}conditionExpression") for flow in flows]
    assert sum(1 for c in conditions if c is not None) == 2, \
        f"{label}: the two conditional jumps must carry conditionExpression"

    diagram = root.find(f"{{{BPMNDI_NS}}}BPMNDiagram")
    assert diagram is not None, f"{label}: no BPMNDiagram"
    plane = diagram.find(f"{{{BPMNDI_NS}}}BPMNPlane")
    assert plane is not None, f"{label}: no BPMNPlane"
    nodes = (len(_local_counts(process, BPMN_NS, "task"))
             + len(_local_counts(process, BPMN_NS, "exclusiveGateway"))
             + len(_local_counts(process, BPMN_NS, "startEvent"))
             + len(_local_counts(process, BPMN_NS, "endEvent")))
    shapes = _local_counts(plane, BPMNDI_NS, "BPMNShape")
    edges = _local_counts(plane, BPMNDI_NS, "BPMNEdge")
    assert len(shapes) == nodes, f"{label}: {len(shapes)} BPMNShapes for {nodes} nodes"
    assert len(edges) == len(flows), f"{label}: {len(edges)} BPMNEdges for {len(flows)} flows"
    return task_names


@getattr(pytest.mark, "FIT-orchestration-center-bpmn-export-001")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P1
@pytest.mark.full
def test_bpmn_export_001_branching_psop_on_both_routes(oc_client, external_token, cleanup):
    """FIT-orchestration-center-bpmn-export-001: Export branching PSOP to BPMN 2.0 on both routes."""
    psop_id = unique_workflow_id("e2e-bpmn")
    psop = branching_bpmn_psop(psop_id)

    res = oc_client.create_workflow(psop)
    assert res.status == 201, f"create workflow: HTTP {res.status}: {res.body[:300]}"
    cleanup.add("delete workflow", _delete_workflow_best_effort, oc_client, psop_id)

    # Step 1 + 2: the internal route answers XML; the parsed structure matches.
    root, disposition = _assert_xml_response(
        oc_client.get_workflow_bpmn(psop_id), "internal BPMN")
    task_names = _assert_bpmn_structure(root, "internal BPMN")
    _assert_disposition_name(disposition, psop["name"], "internal BPMN")

    # Step 3: the external route answers the same structure.
    root_ext, disposition_ext = _assert_xml_response(
        oc_client.external_get_psop_bpmn(psop_id, token=external_token), "external BPMN")
    task_names_ext = _assert_bpmn_structure(root_ext, "external BPMN")
    _assert_disposition_name(disposition_ext, psop["name"], "external BPMN")
    assert task_names == task_names_ext, "the two routes export different step sets"

    # Step 4: an unknown workflow id answers the 404 error envelope, no XML.
    res = oc_client.get_workflow_bpmn("missing-bpmn-999")
    assert res.status == 404, f"unknown id BPMN: HTTP {res.status}: {res.body[:300]}"
    body = res.json or {}
    assert body.get("status") == "error" and body.get("data") is None, \
        f"unknown id BPMN is not an error envelope: {res.body[:300]}"
    assert "xml" not in (res.header("content-type") or ""), \
        f"unknown id BPMN must not answer XML: {res.header('content-type')!r}"

    # Step 5: delete the workflow and confirm the re-query returns 404.
    res = oc_client.delete_workflow(psop_id)
    assert res.status == 200, f"delete workflow: HTTP {res.status}: {res.body[:300]}"
    gone = oc_client.get_workflow(psop_id)
    assert gone.status == 404, f"workflow {psop_id} still queryable: HTTP {gone.status}"


def _assert_disposition_name(disposition: str, psop_name: str, label: str) -> None:
    """filename* percent-decodes to the sanitized PSOP name (RFC 5987)."""
    expected = re.sub(r'[\\/:*?"<>|\s]+', "_", str(psop_name))[:128].strip("_") or "workflow"
    match = re.search(r"filename\*=UTF-8''([^;]+)", disposition)
    assert match, f"{label}: no RFC 5987 filename* in {disposition!r}"
    decoded = unquote(match.group(1))
    assert decoded == f"{expected}.bpmn", \
        f"{label}: filename* decodes to {decoded!r}, expected {expected}.bpmn"
