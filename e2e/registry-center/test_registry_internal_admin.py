"""Check tag management through the Registry's separate local admin listener."""

import json
import os
import socket
from contextlib import ExitStack
from functools import partial

import pytest

from _registry_deployment import RegistryDeployment
from framework.live import REGISTRY, fit, fixture_id, response_json
from framework.registry_fixtures import _card, _remove, _resource

case = partial(fit, "registry-center")


def internal_endpoint(source):
    if os.name != "nt":
        return socket.AF_UNIX, str(source / "run/registry-center/internal.sock"), "agent_registry.start"
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    # Windows uses TCP instead of a Unix socket. Isolate the fixed production
    # port with the service factory seam used in the Registry's smoke harness.
    module = source / "_fit_internal_registry.py"
    module.write_text(
        "from agent_registry import start\n"
        "from agent_registry.internal.tcp_internal_service import TCPInternalService\n"
        f"start._create_internal_service = lambda config: TCPInternalService(port={port})\n"
        "start.main()\n",
        encoding="utf-8",
    )
    return socket.AF_INET, ("127.0.0.1", port), module.stem


def internal_call(family, address, action, **params):
    with socket.socket(family, socket.SOCK_STREAM) as conn:
        conn.settimeout(5)
        conn.connect(address)
        conn.sendall(json.dumps({"action": action, "params": params}).encode())
        with conn.makefile("rb") as response:
            return json.load(response)


@case("FIT-registry-center-internal-admin-001")
@pytest.mark.parametrize("mode", ["file", "sqlite"])
def test_internal_tags_keep_agent_references_consistent(registry_source, mode):
    """FIT-registry-center-internal-admin-001: Rename and remove tags through the local admin port."""
    deployment = RegistryDeployment(registry_source, mode)
    family, address, entrypoint = internal_endpoint(registry_source)
    internal = partial(internal_call, family, address)
    card = _card(fixture_id("fit-tag-card"), organization=fixture_id("fit-tag-org"))
    card_path = _resource(REGISTRY, card)
    identity = {"agent_name": card["name"], "organization": card["provider"]["organization"]}
    label, new_label = fixture_id("fit-tag"), fixture_id("fit-renamed")
    with ExitStack() as cleanup:
        cleanup.callback(deployment.stop)
        deployment.start(entrypoint=entrypoint)
        deployment.ready()
        session = cleanup.enter_context(deployment.connect())
        response_json(session.post(f"{REGISTRY}/agent-cards", json={"agentCards": [card]}), 201)
        cleanup.callback(_remove, session, card_path)
        visible = response_json(session.get(card_path))["agentCards"]
        assert len(visible) == 1
        created = internal("create_tag", name=label)
        assert created["success"] and created["data"]["name"] == label
        tag_id = created["data"]["tag_id"]
        assert not internal("create_tag", name=label)["success"]
        assert internal("set_tag", **identity, tags=[label])["success"]
        assert internal("get_agent", **identity)["data"]["tag"] == [label]
        assert not internal("set_tag", **identity, tags=[new_label])["success"]
        assert internal("get_agent", **identity)["data"]["tag"] == [label]

        assert internal("update_tag", tag_id=tag_id, name=new_label)["success"]
        assert not internal("get_tag", name=label)["success"]
        assert internal("get_tag", tag_id=tag_id)["data"]["name"] == new_label
        assert internal("get_agent", **identity)["data"]["tag"] == [new_label]
        in_use = internal("delete_tag", tag_id=tag_id)
        assert not in_use["success"] and in_use["error"] == "Tag is in use"
        assert internal("get_agent", **identity)["data"]["tag"] == [new_label]
        assert internal("set_tag", **identity, tags=[])["success"]
        assert internal("delete_tag", tag_id=tag_id)["success"]
        assert not internal("get_tag", tag_id=tag_id)["success"]
        stored = internal("get_agent", **identity)["data"]
        assert stored["tag"] == [] and stored["status"] == "published"
        assert response_json(session.get(card_path))["agentCards"] == visible
