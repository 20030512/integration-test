"""AgentCard fixtures and lifecycle operations over the registry API."""

from urllib.parse import quote

from framework.live import response_json


def _card(name, *, organization, description="Registry E2E fixture"):
    return {
        "name": name,
        "description": description,
        "version": "1.0.0",
        "provider": {"organization": organization, "url": "https://example.invalid/"},
        "capabilities": {},
        "defaultInputModes": ["text"],
        "defaultOutputModes": ["text"],
        "skills": [{
            "id": "lookup", "name": "Lookup", "description": description, "tags": ["e2e"],
        }],
    }


def _resource(prefix, card):
    return f"{prefix}/agent-cards/{quote(card['provider']['organization'], safe='')}/{quote(card['name'], safe='')}"


def _remove(session, path):
    response = session.delete(path)
    assert response.status_code in (200, 404), f"fixture deletion returned HTTP {response.status_code}"


def _change(session, path, action, remark):
    result = response_json(session.post(f"{path}/{action}", json={"remark": remark}))
    assert result["publishStatus"] == {"publish": "published", "reject": "rejected", "deprecate": "deprecated"}[action]


def _cards(session, path):
    return response_json(session.get(path))["agentCards"]


def register_peer(session, cleanup, route, card, organization):
    published = card | {
        "provider": {"organization": organization, "url": "https://fixture.invalid"},
        "skills": [skill | {"tags": ["fit"]} for skill in card["skills"]],
    }
    path = _resource(route, published)
    response_json(session.post(f"{route}/agent-cards", json={"agentCards": [published]}), 201)
    cleanup.callback(_remove, session, path)
    if not _cards(session, path):
        _change(session, path, "publish", "FIT Task-T peer")
    return path
