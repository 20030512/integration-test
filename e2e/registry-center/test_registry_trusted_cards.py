"""Trusted AgentCard signing and owner checks against an isolated Registry."""
import base64
import hmac
import json
import secrets
from contextlib import ExitStack
from functools import partial

from a2a.types import AgentCard
from a2a.utils.signing import create_agent_card_signer, create_signature_verifier
from cryptography.hazmat.primitives.asymmetric import rsa
from google.protobuf.json_format import MessageToDict, ParseDict
from jwt import PyJWK
from jwt.algorithms import RSAAlgorithm

from _registry_deployment import RegistryDeployment
from framework.live import REGISTRY, client, fit, fixture_id, response_json
from framework.registry_fixtures import _card, _remove, _resource
from test_registry_heartbeat import HEALTH, _heartbeat

case = partial(fit, "registry-center")
CARDS = f"{REGISTRY}/agent-cards"


def static_credentials(source, identities):
    fingerprint = secrets.token_urlsafe(32)
    values = {identity: secrets.token_urlsafe(24) for identity in identities}
    config = source / "etc/conf/integration_credentials.conf"
    lines = []
    for identity, role in identities.items():
        key = f"credential.{identity}"
        digest = hmac.digest(fingerprint.encode(), values[identity].encode(), "sha256").hex()
        lines.extend([f"{key}.identity={identity}", f"{key}.role={role}", f"{key}.token_hash={digest}"])
    config.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {"INTEGRATION_TOKEN_HMAC_KEY": fingerprint}, values


@case("FIT-registry-center-trusted-registration-001")
def test_valid_card_is_resigned_and_a_tampered_update_is_rejected(registry_source):
    """FIT-registry-center-trusted-registration-001: Validate original signer trust and preserve the previously approved card."""
    original = _card(fixture_id("fit-signed"), organization=fixture_id("fit-signed-org"))
    org = original["provider"]["organization"]
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    header = {"alg": "RS256", "kid": "fit-publisher"}
    private_signer = create_agent_card_signer(key, header)
    public_jwk = RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
    public_jwk.update({"kid": header["kid"], "alg": header["alg"], "use": "sig"})
    trusted = registry_source / "etc/sign_verify/jwks" / org / f"{original['name']}.json"
    trusted.parent.mkdir(parents=True, exist_ok=True)
    trusted.write_text(json.dumps({"keys": [public_jwk]}), encoding="utf-8")
    signed = MessageToDict(private_signer(ParseDict(original, AgentCard())))

    with ExitStack() as lifetime:
        registry = RegistryDeployment(registry_source, "file")
        registry.override_config(signature_validation_enabled="true")
        lifetime.callback(registry.stop)
        registry.start()
        registry.ready()
        session = lifetime.enter_context(registry.connect())
        path = _resource(REGISTRY, original)
        assert response_json(session.post(CARDS, json={"agentCards": [signed]}), 201)["results"][0]["status"] == "published"
        lifetime.callback(_remove, session, path)
        published, = response_json(session.get(path))["agentCards"]
        jwks = {item["kid"]: item for item in response_json(session.get(f"{REGISTRY}/keys"))["keys"]}
        registry_card = ParseDict(published, AgentCard())
        trusted_indices = []
        for signature in published["signatures"]:
            encoded = signature["protected"]
            kid = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))["kid"]
            if kid in jwks:
                trusted_indices.append(kid)
        assert trusted_indices, "Registry did not attach a verifiable signature"
        # Verify just the registry signature when the card also retains its submitted signature.
        del registry_card.signatures[:]
        for signature in published["signatures"]:
            encoded = signature["protected"]
            kid = json.loads(base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)))["kid"]
            if kid in jwks:
                item = registry_card.signatures.add()
                ParseDict(signature, item)
        create_signature_verifier(lambda kid, _: PyJWK.from_dict(jwks[kid]).key, ["RS256"])(registry_card)
        assert registry_card.name == original["name"] and registry_card.provider.organization == org
        altered = signed | {"description": "Payload changed after signing"}
        assert session.put(path, json={"agentCards": [altered]}).status_code == 401
        assert response_json(session.get(path))["agentCards"] == [published]
        assert response_json(session.delete(path))["deleted"] is True
        assert response_json(session.get(path))["agentCards"] == []


@case("FIT-registry-center-trusted-registration-002")
def test_registered_owner_alone_can_modify_its_card_and_liveness(registry_source):
    """FIT-registry-center-trusted-registration-002: Enforce the verified owner identity for updates, heartbeats and deletion."""
    roles = {"vendor-a": "vendor_agent", "vendor-b": "vendor_agent", "fit-admin": "nms_oss"}
    env, tokens = static_credentials(registry_source, roles)
    card = _card(fixture_id("fit-owner-card"), organization=fixture_id("fit-owner-org"))
    path = _resource(REGISTRY, card)
    with ExitStack() as lifetime:
        registry = RegistryDeployment(registry_source, "file")
        registry.override_config(**{"owner.identity.mode": "token", "owner.isolation.enabled": "true",
                                    "integration.auth.mode": "static_bearer",
                                    "integration.auth.fingerprint_key": "$" + "{INTEGRATION_TOKEN_HMAC_KEY}",
                                    "integration.auth.static.hmac_key": "$" + "{INTEGRATION_TOKEN_HMAC_KEY}",
                                    "heartbeat.enabled": "true"})
        lifetime.callback(registry.stop)
        registry.start(env)
        registry.ready()
        a, b, admin = [lifetime.enter_context(client(registry.base, token)) for token in tokens.values()]
        assert response_json(a.post(CARDS, json={"agentCards": [card]}), 201)["results"][0]["status"] == "published"
        lifetime.callback(_remove, admin, path)
        _heartbeat(a, path)

        def health():
            rows = response_json(admin.get(HEALTH))["agents"]
            return [row for row in rows if row["name"] == card["name"] and row["organization"] == card["provider"]["organization"]]

        baseline, = health()
        published, = response_json(a.get(path))["agentCards"]
        replacement = card | {"description": "Updated by the verified owner"}
        assert b.put(path, json={"agentCards": [replacement]}).status_code == 403
        assert b.post(f"{path}/heartbeat").status_code == 403
        assert b.delete(path).status_code == 403
        assert health() == [baseline]
        assert response_json(a.get(path))["agentCards"] == [published]

        response_json(a.put(path, json={"agentCards": [replacement]}))
        _heartbeat(a, path)
        now, = health()
        assert now["last_heartbeat_at"] > baseline["last_heartbeat_at"]
        assert response_json(a.get(path))["agentCards"][0]["description"] == replacement["description"]
        assert response_json(a.delete(path))["deleted"] is True
        assert not health() and response_json(a.get(path))["agentCards"] == []
