"""Webhook deliveries and reconciliation on a live, isolated Registry Center."""
import hmac
import json
import re
from contextlib import ExitStack, contextmanager
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from queue import Empty, Queue
from threading import Event, Thread

import pytest

from _registry_deployment import RegistryDeployment
from framework.live import REGISTRY, fit, fixture_id, response_json
from framework.registry_fixtures import _card, _remove, _resource
from test_registry_vector import vector_registry

case = partial(fit, "registry-center")
SUBSCRIPTIONS = f"{REGISTRY}/subscriptions"
CHANGES = f"{REGISTRY}/changes"
CARDS = f"{REGISTRY}/agent-cards"
REGISTERED = "AGENT_REGISTERED"


@contextmanager
def callback_receiver():
    received = Queue()
    failing = Event()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            assert self.path == "/hook"
            raw = self.rfile.read(int(self.headers["Content-Length"]))
            status = 503 if failing.is_set() else 204
            received.put((raw, dict(self.headers), status))
            self.send_response(status)
            self.end_headers()

        def log_message(self, *_args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .05})
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/hook", received, failing
        finally:
            server.shutdown()
            thread.join(timeout=3)
            assert not thread.is_alive()


@contextmanager
def broadcast_registry(source, *, allow_http=True, **settings):
    with ExitStack() as lifetime:
        deployment = RegistryDeployment(source, "file")
        deployment.override_config(**{
            "broadcast.enabled": "true",
            "broadcast.callback.allowlist": "127.0.0.1",
            "broadcast.allow.http.callbacks": str(allow_http).lower(),
            **settings,
        })
        lifetime.callback(deployment.stop)
        deployment.start()
        deployment.ready()
        session = lifetime.enter_context(deployment.connect())
        with ExitStack() as cleanup:
            yield session, cleanup


def register(session, cleanup, organization):
    card = _card(fixture_id("fit-delivery"), organization=organization)
    path = _resource(REGISTRY, card)
    assert response_json(session.post(CARDS, json={"agentCards": [card]}), 201)["results"][0]["status"] == "published"
    cleanup.callback(_remove, session, path)
    return card["name"], path


def subscribe(session, cleanup, target, *, organizations, secret=None):
    payload = {"callback_url": target, "event_types": [REGISTERED], "filters": {"organizations": organizations}}
    if secret:
        payload["secret"] = secret
    setting = response_json(session.post(SUBSCRIPTIONS, json=payload), 201)
    identifier = setting["subscription_id"]
    cleanup.callback(remove_subscription, session, identifier, missing_ok=True)
    assert re.fullmatch(r"sub_[a-f0-9]{20}", identifier)
    assert setting["callback_url"] == target and setting["event_types"] == [REGISTERED]
    assert setting["filters"]["organizations"] == organizations
    assert "secret" not in setting
    return identifier


def remove_subscription(session, identifier, *, missing_ok=False):
    result = session.delete(f"{SUBSCRIPTIONS}/{identifier}")
    if not (missing_ok and result.status_code == 404):
        assert response_json(result)["deleted"] is True
    current = response_json(session.get(SUBSCRIPTIONS))["subscriptions"]
    assert all(row["subscription_id"] != identifier for row in current)


def delivered(queue, subscribed, name, status=204):
    raw, headers, observed_status = queue.get(timeout=12)
    data = json.loads(raw)
    assert observed_status == status
    assert data["subscription_id"] == subscribed
    event, = [item for item in data["events"] if item["data"]["name"] == name]
    assert event["event_type"] == REGISTERED
    return raw, {key.lower(): value for key, value in headers.items()}, event


def changes(session, cursor=0, limit=100):
    return response_json(session.get(CHANGES, params={"since": cursor, "limit": limit}))


@case("FIT-registry-center-heartbeat-003")
def test_registration_delivery_is_signed_and_reconcilable(registry_source):
    """FIT-registry-center-heartbeat-003: Authenticate actual signed webhook bytes and compare the stored event."""
    with callback_receiver() as (target, queue, _), broadcast_registry(registry_source) as (session, cleanup):
        org = fixture_id("fit-broadcast")
        secret = fixture_id("fit-callback-key")
        subscription = subscribe(session, cleanup, target, organizations=[org], secret=secret)
        name, path = register(session, cleanup, org)
        raw, headers, event = delivered(queue, subscription, name)
        assert headers["x-registry-event-id"] and headers["x-registry-timestamp"]
        content = headers["x-registry-timestamp"].encode() + b"." + raw
        signature = "sha256=" + hmac.digest(secret.encode(), content, "sha256").hex()
        assert hmac.compare_digest(headers["x-registry-signature"], signature)
        found = changes(session)
        assert event in found["changes"] and found["next_since"] >= event["registry_version"]
        remove_subscription(session, subscription)
        assert response_json(session.delete(path))["deleted"] is True


@case("FIT-registry-center-heartbeat-005")
def test_callback_subscription_filters_organizations(registry_source):
    """FIT-registry-center-heartbeat-005: Filter before delivery and stop delivery after removal."""
    with callback_receiver() as (target, queue, _), broadcast_registry(registry_source) as (session, cleanup):
        wanted, other = fixture_id("fit-filter"), fixture_id("fit-filter")
        subscription = subscribe(session, cleanup, target, organizations=[wanted])
        rejected, _ = register(session, cleanup, other)
        accepted, _ = register(session, cleanup, wanted)
        raw, _, _ = delivered(queue, subscription, accepted)
        assert accepted in raw.decode() and rejected not in raw.decode()
        with pytest.raises(Empty):
            queue.get(timeout=3)
        remove_subscription(session, subscription)
        register(session, cleanup, wanted)
        with pytest.raises(Empty):
            queue.get(timeout=3)


@case("FIT-registry-center-heartbeat-006")
def test_subscription_rejects_invalid_destinations_before_scheduling(registry_source):
    """FIT-registry-center-heartbeat-006: Reject unlisted HTTPS URLs, plaintext callbacks and missing callbacks."""
    with broadcast_registry(registry_source, allow_http=False) as (session, _):
        for payload, fragment in [
            ({"callback_url": "https://unlisted.invalid/hook"}, "not authorized by broadcast.callback.allowlist"),
            ({"callback_url": "http://127.0.0.1/hook"}, "HTTP callbacks are disabled"),
            ({}, "callback_url is required"),
        ]:
            body = response_json(session.post(SUBSCRIPTIONS, json=payload), 422)
            assert fragment in body["errors"]["error"][0]["errorMessage"]
        assert response_json(session.get(SUBSCRIPTIONS)) == {"subscriptions": []}


@case("FIT-registry-center-heartbeat-010")
def test_change_feed_recovers_every_event_missed_by_callback(registry_source):
    """FIT-registry-center-heartbeat-010: Recover callback outages through exclusive reconciliation cursors."""
    settings = {"broadcast.debounce.window": "0.1", "broadcast.webhook.max.retries": "0",
                "broadcast.delivery.max.attempts": "1"}
    with callback_receiver() as (target, queue, outage), broadcast_registry(registry_source, **settings) as (session, cleanup):
        org = fixture_id("fit-reconcile")
        subscription = subscribe(session, cleanup, target, organizations=[org])
        first, _ = register(session, cleanup, org)
        _, _, baseline = delivered(queue, subscription, first)
        cursor = baseline["registry_version"]
        outage.set()
        missed = [register(session, cleanup, org)[0] for _ in range(3)]
        delivered(queue, subscription, missed[0], status=503)
        events = []
        for name in missed:
            data = changes(session, cursor, limit=1)
            assert data["has_more"] is (name != missed[-1])
            item, = data["changes"]
            assert item["data"]["name"] == name and item["event_type"] == REGISTERED
            assert item["registry_version"] > cursor
            cursor = data["next_since"]
            assert cursor == item["registry_version"]
            events.append(item)
        assert len({item["event_id"] for item in events}) == len(missed)
        assert changes(session, cursor) == {"changes": [], "has_more": False, "next_since": cursor}

        outage.clear()
        final, _ = register(session, cleanup, org)
        for _ in range(6):
            raw, _, status = queue.get(timeout=12)
            matches = [event for event in json.loads(raw)["events"] if event["data"]["name"] == final]
            if matches:
                assert status == 204
                last, = matches
                break
        else:
            pytest.fail("callback did not resume")
        assert changes(session, cursor)["changes"] == [last]
        remove_subscription(session, subscription)


@case("FIT-registry-center-heartbeat-009")
@pytest.mark.parametrize("backend", ["file", "milvus"])
def test_health_stream_delivers_connection_change_and_keepalive(backend, request, registry_source):
    """FIT-registry-center-heartbeat-009: Stream real liveness changes and reject streaming with a vector-only store."""
    from test_registry_heartbeat import HEALTH, _heartbeat

    path = f"{HEALTH}/stream"
    if backend == "milvus":
        from test_registry_vector import refused

        session, _, _, _, _ = request.getfixturevalue("vector_registry")
        with session.stream("GET", path) as rejected:
            rejected.read()
            refused(rejected)
            assert not rejected.headers["content-type"].startswith("text/event-stream")
        return

    settings = {"heartbeat.enabled": "true", "heartbeat.interval": "3", "heartbeat.failure.threshold": "2",
                "heartbeat.grace.period": "0", "heartbeat.sweep.interval": "1"}
    with broadcast_registry(registry_source, **settings) as (session, cleanup):
        org = fixture_id("fit-health-events")
        name, card_path = register(session, cleanup, org)
        _heartbeat(session, card_path)
        with session.stream("GET", path, timeout=23) as stream:
            assert stream.status_code == 200
            assert stream.headers["content-type"].startswith("text/event-stream")
            lines = stream.iter_lines()
            assert next(lines) == ": connected"
            change = None
            for line in lines:
                if line == "event: health_changed":
                    payload = json.loads(next(lines).removeprefix("data:"))
                    if payload["data"]["name"] == name and payload["data"]["health_status"] == "offline":
                        change = payload
                        break
            assert change and change["event_type"] == "AGENT_HEALTH_CHANGED"
            assert change["event_id"] and change["timestamp"] and change["registry_version"] > 0
            details = change["data"]
            assert details["organization"] == org and details["previous_health_status"] == "suspect"
            assert {"tags", "discovery_public"} <= set(details)
            assert any(line == ": ping" for line in lines)
        assert _heartbeat(session, card_path)["health_status"] == "healthy"
        assert response_json(session.delete(card_path))["deleted"] is True
