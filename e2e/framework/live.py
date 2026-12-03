
"""Deployment helpers for E2E tests driven by the 26-winter case table."""

from __future__ import annotations

import csv
import json
import os
import ssl
from collections.abc import Iterator
from functools import lru_cache
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

E2E = Path(__file__).resolve().parents[1]
PLAN = E2E.parent / "docs" / "plans" / "26-winter"
OC = "/rest/v1/orchestrate"
REGISTRY = "/rest/v1/registry-center"


@lru_cache(maxsize=1)
def _settings() -> dict[str, str]:
    path = E2E / ".env"
    if not path.is_file():
        return {}
    values = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        key, separator, value = line.strip().partition("=")
        if separator and key and not key.startswith("#"):
            values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def setting(name: str, default: str = "") -> str:
    return os.environ.get(name, _settings().get(name, default)).strip()


def required(name: str) -> str:
    value = setting(name)
    if not value:
        pytest.skip(f"configured deployment requires {name}")
    return value


@lru_cache
def _rows(module: str) -> dict[str, dict]:
    with (PLAN / f"testcases-{module}.csv").open(encoding="utf-8-sig", newline="") as stream:
        return {row["Case ID"].strip("[]"): row for row in csv.DictReader(stream)}


def fit(module: str, case_id: str):
    """Bind labels to their CSV source of truth."""
    entry = _rows(module)[case_id]
    notes = dict(part.strip().split(":", 1) for part in entry["Notes"].split(";") if ":" in part)
    marks = [
        pytest.mark.feature(module),
        pytest.mark.environment(notes["environment"]),
        pytest.mark.components(entry["Component Deps"]),
        pytest.mark.priority(entry["Priority"]),
        pytest.mark.execution(notes["execution_strategy"]),
        pytest.mark.case_id(case_id),
        pytest.mark.milestone(entry["Milestone"]),
    ]

    def decorate(test):
        for mark in marks:
            test = mark(test)
        return test

    return decorate


def client(base: str, token: str = "", *, ca: str = "", verify: bool = True,
           cert: tuple[str, str] | None = None) -> httpx.Client:
    context = ssl.create_default_context(cafile=ca or None)
    if not verify:
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    if cert:
        context.load_cert_chain(*cert)
    return httpx.Client(
        base_url=base.rstrip("/"), verify=context, timeout=30, trust_env=False,
        headers={"Authorization": f"Bearer {token}"} if token else None,
    )


def registry_client(token: str | None = None, *, integration: bool = False) -> httpx.Client:
    if integration:
        return client(required("REGISTRY_INTEGRATION_URL"), token or "",
                      ca=setting("REGISTRY_INTEGRATION_CA_CERT"))
    cert = setting("REGISTRY_CLIENT_CERT")
    return client(required("REGISTRY_CENTER_URL"),
                  setting("REGISTRY_ACCESS_TOKEN") if token is None else token,
                  ca=setting("REGISTRY_CA_CERT"),
                  verify=setting("REGISTRY_VERIFY_TLS", "true").lower() != "false",
                  cert=(cert, required("REGISTRY_CLIENT_KEY")) if cert else None)


def oc_client() -> httpx.Client:
    return client(required("ORCHESTRATION_CENTER_URL"), ca=setting("OC_CA_CERT"))


def oc_credentials() -> dict[str, str]:
    return {
        "username": setting("OC_TEST_USERNAME", "admin"),
        "password": required("ORCH_ACCESS_PASSWORD"),
    }


def response_json(response: httpx.Response, status: int = 200) -> dict:
    assert response.status_code == status, (
        f"{response.request.method} {response.request.url.path}: "
        f"expected HTTP {status}, got {response.status_code}"
    )
    return response.json()


def oc_login(session: httpx.Client) -> str:
    result = response_json(session.post(f"{OC}/auth/login", json=oc_credentials()))
    assert not result["data"].get("must_change_password"), "prepare the E2E account before running the suite"
    token = session.cookies.get("session_token")
    assert token, "orchestration center did not issue a session token"
    return token


def fixture_id(prefix: str) -> str:
    return f"{prefix}-{uuid4().hex[:12]}"


def sse_data(response: httpx.Response) -> Iterator[dict]:
    assert response.status_code == 200, f"expected SSE HTTP 200, got {response.status_code}"
    assert response.headers["content-type"].startswith("text/event-stream")
    lines = []
    for line in response.iter_lines():
        if line.startswith("data:"):
            lines.append(line.removeprefix("data:").lstrip())
        elif not line and lines:
            yield json.loads("\n".join(lines))
            lines.clear()
    if lines:
        yield json.loads("\n".join(lines))
