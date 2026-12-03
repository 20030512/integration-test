
"""Heartbeat and liveness discovery cases on a deployed Registry Center."""

from contextlib import ExitStack
from datetime import datetime
from functools import partial
from threading import Event
from time import monotonic
from urllib.parse import quote

import pytest

from framework.live import REGISTRY, fit, fixture_id, registry_client, required
from framework.live import response_json, setting
from framework.registry_fixtures import _card, _cards, _change, _remove, _resource

case = partial(fit, "registry-center")
HEALTH = f"{REGISTRY}/agents/health"


def _profile(*profiles):
    if setting("E2E_REGISTRY_HEARTBEAT_PROFILE") not in profiles:
        pytest.skip(f"requires registry heartbeat profile: {', '.join(profiles)}")


def _published(session, cleanup):
    card = _card(fixture_id("heartbeat"), organization=fixture_id("fit-health"))
    path = _resource(REGISTRY, card)
    response = session.post(f"{REGISTRY}/agent-cards", json={"agentCards": [card]})
    if response.status_code == 201:
        cleanup.callback(_remove, session, path)
    response_json(response, 201)
    if not _cards(session, path):
        _change(session, path, "publish", "Heartbeat fixture")
    assert _cards(session, path)
    return card["name"], card["provider"]["organization"], path


def _heartbeat(session, path):
    data = response_json(session.post(f"{path}/heartbeat"))
    assert data["heartbeat_enabled"] is True and data["health_status"] == "healthy"
    assert datetime.fromisoformat(data["server_time"]).tzinfo
    return data


def _health(session, name, organization, status=None):
    data = response_json(session.get(HEALTH, params={"status": status} if status else None))
    states = [row for row in data["agents"] if (row["name"], row["organization"]) == (name, organization)]
    return data["config"], states


def _wait_for_offline(session, identity, timeout=25, *, after=None):
    config = response_json(session.get(HEALTH))["config"]
    assert config["sweep_interval"] == 1, "expiry profile requires a 1-second sweep"
    params = dict(zip(("name", "organization"), identity, strict=True), limit=50)
    deadline = monotonic() + timeout
    while True:
        history = response_json(session.get(f"{HEALTH}/history", params=params))["history"]
        if after is not None:
            history = [row for row in history if datetime.fromisoformat(row["changed_at"]) >= after]
        transitions = [(row["previous_health_status"], row["health_status"]) for row in reversed(history)]
        if ("suspect", "offline") in transitions:
            assert transitions.index(("healthy", "suspect")) < transitions.index(("suspect", "offline"))
            assert all(datetime.fromisoformat(row["changed_at"]).tzinfo for row in history)
            return transitions
        assert monotonic() < deadline, f"agent never became offline: {transitions}"
        Event().wait(0.25)


@case("FIT-registry-center-heartbeat-001")
def test_heartbeat_ack_and_config_agree_with_health_view():
    """FIT-registry-center-heartbeat-001: Heartbeat report echoes detection config."""
    _profile("enabled")
    with registry_client(required("REGISTRY_ACCESS_TOKEN")) as session, ExitStack() as cleanup:
        name, org, path = _published(session, cleanup)
        ack = _heartbeat(session, path)
        expected = {"interval": 5, "failure_threshold": 2, "grace_period": 0}
        assert all(ack[key] == value for key, value in expected.items())
        config, listed = _health(session, name, org, "healthy")
        assert all(config[key] == value for key, value in expected.items())
        assert len(listed) == 1 and listed[0]["health_status"] == "healthy"
        assert datetime.fromisoformat(listed[0]["last_heartbeat_at"]).tzinfo
        assert response_json(session.delete(path))["deleted"] is True
        assert not _health(session, name, org)[1]


@case("FIT-registry-center-heartbeat-002")
def test_offline_card_hidden_from_discovery():
    """FIT-registry-center-heartbeat-002: Agent past the failure threshold becomes offline."""
    _profile("expiry")
    with registry_client(required("REGISTRY_ACCESS_TOKEN")) as session, ExitStack() as cleanup:
        name, org, path = _published(session, cleanup)
        ack = _heartbeat(session, path)
        assert (ack["interval"], ack["failure_threshold"], ack["grace_period"]) == (3, 2, 0)
        _wait_for_offline(session, (name, org))
        _, states = _health(session, name, org, "offline")
        assert len(states) == 1 and datetime.fromisoformat(states[0]["status_changed_at"]).tzinfo
        assert not _cards(session, path)
        listing = response_json(session.get(f"{REGISTRY}/agent-cards", params={"name": name, "organization": org}))
        assert listing["agentCards"] == []
        assert response_json(session.delete(path))["deleted"] is True
        assert not _health(session, name, org)[1]


@case("FIT-registry-center-heartbeat-004")
def test_heartbeat_history_preserves_offline_and_recovery():
    """FIT-registry-center-heartbeat-004: Health transition history records state changes."""
    _profile("expiry")
    with registry_client(required("REGISTRY_ACCESS_TOKEN")) as session, ExitStack() as cleanup:
        name, org, path = _published(session, cleanup)
        ack = _heartbeat(session, path)
        assert (ack["interval"], ack["failure_threshold"], ack["grace_period"]) == (3, 2, 0)
        _wait_for_offline(session, (name, org))
        assert _heartbeat(session, path)["health_status"] == "healthy"
        params = {"name": name, "organization": org, "limit": 10}
        history = response_json(session.get(f"{HEALTH}/history", params=params))["history"]
        assert [(row["previous_health_status"], row["health_status"]) for row in history[:3]] == [
            ("offline", "healthy"), ("suspect", "offline"), ("healthy", "suspect"),
        ]
        assert all(datetime.fromisoformat(row["changed_at"]).tzinfo for row in history)
        assert response_json(session.delete(path))["deleted"] is True
        assert response_json(session.get(f"{HEALTH}/history", params=params))["history"] == []


@case("FIT-registry-center-heartbeat-007")
def test_heartbeat_unknown_card_does_not_create_health_state():
    """FIT-registry-center-heartbeat-007: Heartbeat for an unregistered agent returns 404."""
    _profile("enabled", "expiry")
    name, org = fixture_id("missing"), fixture_id("no-org")
    path = f"{REGISTRY}/agent-cards/{quote(org, safe='')}/{name}"
    with registry_client(required("REGISTRY_ACCESS_TOKEN")) as session:
        assert _cards(session, path) == []
        response_json(session.post(f"{path}/heartbeat"), 404)
        assert not _health(session, name, org)[1]
        assert response_json(session.get(f"{HEALTH}/history", params={"name": name, "organization": org}))["history"] == []


@case("FIT-registry-center-heartbeat-008")
def test_disabled_heartbeat_acknowledges_without_recording():
    """FIT-registry-center-heartbeat-008: Disabled detection acknowledges but records no state."""
    _profile("disabled")
    with registry_client(required("REGISTRY_ACCESS_TOKEN")) as session, ExitStack() as cleanup:
        name, org, path = _published(session, cleanup)
        ack = response_json(session.post(f"{path}/heartbeat"))
        assert ack["heartbeat_enabled"] is False and datetime.fromisoformat(ack["server_time"]).tzinfo
        config, states = _health(session, name, org)
        assert config["enabled"] is False and not states
        history = session.get(f"{HEALTH}/history", params={"name": name, "organization": org})
        expected = {"errors": {"error": [{"errorMessage": "Heartbeat detection is disabled"}]}}
        assert response_json(history, 503) == expected
        with session.stream("GET", f"{HEALTH}/stream") as stream:
            assert stream.status_code == 503
            assert not stream.headers["content-type"].startswith("text/event-stream")
            stream.read()
            assert stream.json() == expected
        assert response_json(session.delete(path))["deleted"] is True
        assert not _health(session, name, org)[1]
