"""Integration TLS listener, independent IAM and operation authorization."""
import base64
import json
import secrets
import socket
from contextlib import ExitStack, contextmanager
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from queue import Empty
from threading import Event, Thread
from time import monotonic, time
from urllib.parse import parse_qs

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from _registry_deployment import RegistryDeployment
from framework.live import REGISTRY, client, fit, fixture_id, response_json
from framework.registry_fixtures import _card, _remove, _resource
from framework.tls_fixture import CertificateAuthority
from test_registry_broadcast import callback_receiver, delivered, register
from test_registry_trusted_cards import static_credentials

case = partial(fit, "registry-center")
INTEGRATION = "/integration/v1"
AUDIENCE = "fit-registry"
REGISTRY_SCOPE = "registry.read"


def free_port():
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        return server.getsockname()[1]


def startup(source, cleanup, ca, leaf, *, mode, enabled=True, port=None, environment=None, **options):
    port = port or free_port()
    registry = RegistryDeployment(source, "file")
    registry.override_config(**{
        "owner.identity.mode": "none",
        "ssl_certfile": leaf.certificate.as_posix(), "ssl_keyfile": leaf.key.as_posix(),
        "ssl_keyfile_password": leaf.password_file.as_posix(), "ssl_ca_certs": ca.trust.as_posix(),
        "integration.enabled": str(enabled).lower(), "integration.port": str(port), "integration.ip": "127.0.0.1",
        "integration.enable_https": "true", "integration.client_cert": str(mode == "mtls").lower(),
        "integration.auth.mode": mode, "integration.auth.fingerprint_key": "$" + "{INTEGRATION_TOKEN_HMAC_KEY}",
        "integration.auth.static.hmac_key": "$" + "{INTEGRATION_TOKEN_HMAC_KEY}",
        **options,
    })
    cleanup.callback(registry.stop)
    registry.start(environment)
    registry.ready()
    return registry, f"https://127.0.0.1:{port}"


@case("FIT-registry-center-integration-api-003")
def test_integration_roles_subscribe_and_audit_over_https(registry_source, tmp_path):
    """FIT-registry-center-integration-api-003: Require the right listener role for subscription removal and audit reads."""
    ca = CertificateAuthority(tmp_path / "tls")
    server = ca.leaf("registry-server", server=True)
    config, tokens = static_credentials(registry_source, {
        "partner": "partner_service", "operator": "nms_oss", "analyst": "analytics_tool",
    })
    with callback_receiver() as (target, events, _), ExitStack() as cleanup:
        registry, base = startup(registry_source, cleanup, ca, server, mode="static_bearer", environment=config,
                                 **{"broadcast.enabled": "true", "broadcast.allow.http.callbacks": "true",
                                    "broadcast.callback.allowlist": "127.0.0.1"})
        clients = [cleanup.enter_context(client(base, tokens[role], ca=str(ca.trust)))
                   for role in ("partner", "operator", "analyst")]
        partner, nms, analyst = clients
        admin = cleanup.enter_context(registry.connect())
        org = fixture_id("fit-integration-webhook")
        route = f"{INTEGRATION}/subscriptions"
        secret = fixture_id("fit-webhook-secret")
        body = {"callbackUrl": target, "organizations": [org], "eventTypes": ["AGENT_REGISTERED"], "secret": secret}
        subscribed = response_json(partner.post(route, json=body), 201)
        identifier = subscribed["subscription_id"]
        path = f"{route}/{identifier}"

        def delete_subscription():
            assert nms.delete(path).status_code in (200, 404)
        cleanup.callback(delete_subscription)
        listed = response_json(partner.get(route))["subscriptions"]
        row, = [sub for sub in listed if sub["subscription_id"] == identifier]
        assert "secret" not in row and row["callback_url"] == target
        first, _ = register(admin, cleanup, org)
        delivered(events, identifier, first)
        assert partner.delete(path).status_code == 403
        assert response_json(nms.delete(path))["deleted"] is True
        register(admin, cleanup, org)
        with pytest.raises(Empty):
            events.get(timeout=3)

        audit = f"{INTEGRATION}/audit-records"
        deadline = monotonic() + 5
        while True:
            records = response_json(analyst.get(audit, params={"identity": "partner", "limit": 1}))
            if records["total"] >= 2:
                break
            assert monotonic() < deadline
            Event().wait(.15)
        assert len(records["records"]) == 1
        second_page = response_json(analyst.get(audit, params={"identity": "partner", "limit": 1, "offset": 1}))
        assert len(second_page["records"]) == 1 and records["records"] != second_page["records"]
        assert partner.get(audit).status_code == 403
        assert all(sub["subscription_id"] != identifier for sub in response_json(nms.get(route))["subscriptions"])


@contextmanager
def iam_service(leaf):
    signing = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = RSAAlgorithm.to_jwk(signing.public_key(), as_dict=True)
    public.update({"kid": "fit-issuer-key", "alg": "RS256", "use": "sig"})
    revoked = Event()
    token = secrets.token_urlsafe(32)
    issuer_credentials = (fixture_id("iam-client"), secrets.token_urlsafe(24))
    access_credentials = (fixture_id("fit-oauth-client"), secrets.token_urlsafe(24))

    class IAM(BaseHTTPRequestHandler):
        def respond(self, status, value):
            content = json.dumps(value).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def do_GET(self):
            if self.path == "/jwks":
                self.respond(200, {"keys": [public]})
            else:
                self.respond(404, {})

        def do_POST(self):
            data = parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
            expected = issuer_credentials if self.path == "/introspect" else access_credentials
            encoding = base64.b64encode(":".join(expected).encode()).decode()
            if self.headers["Authorization"] != f"Basic {encoding}":
                self.respond(401, {"error": "invalid_client"})
                return
            if self.path == "/introspect":
                active = data.get("token") == [token] and not revoked.is_set()
                self.respond(200, self.server.claims | {"active": active})
            elif self.path == "/token" and data.get("grant_type") == ["client_credentials"]:
                self.respond(200, {"access_token": token, "token_type": "Bearer", "expires_in": 300})
            else:
                self.respond(404, {})

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), IAM) as server:
        server.socket = leaf.server_context().wrap_socket(server.socket, server_side=True)
        base = f"https://127.0.0.1:{server.server_port}"
        server.claims = {"sub": "fit-partner", "iss": base, "aud": AUDIENCE, "exp": int(time()) + 300,
                         "scope": REGISTRY_SCOPE}
        signature = jwt.encode(server.claims, signing, algorithm="RS256", headers={"kid": public["kid"]})
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .05})
        thread.start()
        try:
            yield base, token, signature, revoked, issuer_credentials, access_credentials
        finally:
            server.shutdown()
            thread.join(timeout=3)
            assert not thread.is_alive()


@case("FIT-registry-center-integration-api-004")
@pytest.mark.parametrize("mode", ["static_bearer", "mtls", "oauth2_jwt", "oauth2_introspection"])
def test_integration_listener_and_each_configured_identity_mode(registry_source, tmp_path, mode):
    """FIT-registry-center-integration-api-004: Exercise deployed static, mTLS, JWT and introspection over TLS."""
    ca = CertificateAuthority(tmp_path / "tls")
    registry_leaf = ca.leaf("integration-server", server=True)
    cert = ca.leaf("fit-mtls-partner")
    iam_leaf = ca.leaf("fit-iam", server=True)
    settings, tokens = static_credentials(registry_source, {"partner": "partner_service"})
    with (registry_source / "etc/conf/integration_credentials.conf").open("a", encoding="utf-8") as config:
        config.write("credential.mtls.identity=fit-mtls-partner\ncredential.mtls.cn=fit-mtls-partner\n"
                     "credential.mtls.role=partner_service\n")

    with iam_service(iam_leaf) as (issuer, opaque, jwt_token, revoked, issuer_creds, caller_creds), ExitStack() as lifecycle:
        settings.update(FIT_IAM_CLIENT=issuer_creds[0], FIT_IAM_SECRET=issuer_creds[1])
        options = {
            "integration.auth.scope_role.registry.read": "partner_service",
            "integration.oauth2.jwks_uri": issuer + "/jwks", "integration.oauth2.introspection_uri": issuer + "/introspect",
            "integration.oauth2.issuer": issuer, "integration.oauth2.audience": AUDIENCE,
            "integration.oauth2.client_id": "$" + "{FIT_IAM_CLIENT}",
            "integration.oauth2.client_secret": "$" + "{FIT_IAM_SECRET}",
            "integration.oauth2.ca_file": ca.trust.as_posix(), "integration.oauth2.cache_seconds": "0",
            "integration.token.enabled": "false", "integration.token.endpoint": issuer + "/token",
            "integration.token.ca_file": ca.trust.as_posix(),
        }
        registry, url = startup(registry_source, lifecycle, ca, registry_leaf, mode=mode, enabled=False,
                                environment=settings, **options)
        with client(url, ca=str(ca.trust)) as disabled, pytest.raises(httpx.TransportError):
            disabled.get(f"{INTEGRATION}/agent-cards", timeout=2)
        admin = lifecycle.enter_context(registry.connect())
        card = _card(fixture_id("fit-integration-profile"), organization=fixture_id("fit-integration-org"))
        path = _resource(REGISTRY, card)
        response_json(admin.post(f"{REGISTRY}/agent-cards", json={"agentCards": [card]}), 201)
        lifecycle.callback(_remove, admin, path)
        assert response_json(admin.get(path))["agentCards"]

        def restart(enabled):
            registry.stop()
            registry.override_config(**{"integration.enabled": "true", "integration.token.enabled": str(enabled).lower()})
            registry.start(settings)
            registry.ready()

        restart(False)
        correct_token = {"static_bearer": tokens["partner"], "mtls": "", "oauth2_jwt": jwt_token,
                         "oauth2_introspection": opaque}[mode]
        target = _resource(INTEGRATION, card)
        context = cert.client_pair() if mode == "mtls" else None
        with client(url, correct_token, ca=str(ca.trust), cert=context) as authorized:
            result = response_json(authorized.get(target))
            assert card["name"] in json.dumps(result)
            assert authorized.post(f"{INTEGRATION}/oauth2/token",
                                   data={"grant_type": "client_credentials"}, auth=caller_creds).status_code == 404
        with client(url, fixture_id("invalid-token"), ca=str(ca.trust)) as wrong:
            if mode == "mtls":
                with pytest.raises(httpx.TransportError):
                    wrong.get(target)
            else:
                assert wrong.get(target).status_code in (401, 403)

        if mode == "oauth2_introspection":
            restart(True)
            with client(url, ca=str(ca.trust)) as oauth:
                issued = oauth.post(f"{INTEGRATION}/oauth2/token", auth=caller_creds,
                                    data={"grant_type": "client_credentials", "scope": REGISTRY_SCOPE})
                minted = response_json(issued)
                assert issued.headers["cache-control"] == "no-store"
                assert minted["access_token"] == opaque
                headers = {"Authorization": "Bearer " + minted["access_token"]}
                assert oauth.get(target, headers=headers).status_code == 200
                revoked.set()
                assert oauth.get(target, headers=headers).status_code == 401
        assert response_json(admin.delete(path))["deleted"] is True
        assert response_json(admin.get(path))["agentCards"] == []
