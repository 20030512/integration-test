"""The 26-winter role-catalog FIT case for orchestration-center.

Every function maps to one reviewed case in
docs/plans/26-winter/testcases-orchestration-center.csv. The chain under test
is the read-only SPG role catalog served to the designer (approved-only
projection). The catalog has no mutation endpoint, so the case only reads and
asserts the version filter and the unknown-version gate; nothing is left
behind.
"""

import json
from pathlib import Path

import pytest

pytestmark = [
    getattr(pytest.mark, "orchestration-center"),
    getattr(pytest.mark, "with-workload-cluster"),
    getattr(pytest.mark, "registry-center"),
]

BUNDLED_ROLES = 76   # etc/config/role_catalog/spg-v1.json, approved roles
BUNDLED_SKILLS = 88  # approved skills across those roles
UNKNOWN_VERSION = "unknown-version-999"


def _envelope_ok(res, label):
    assert res.status == 200, f"{label}: HTTP {res.status}: {res.body[:300]}"
    body = res.json or {}
    assert body.get("status") == "success", f"{label}: unexpected envelope: {res.body[:300]}"
    data = body.get("data")
    assert isinstance(data, dict), f"{label}: data is not an object: {res.body[:300]}"
    return data


@getattr(pytest.mark, "FIT-orchestration-center-role-catalog-001")
@getattr(pytest.mark, "26-winter")
@pytest.mark.P1
@pytest.mark.full
def test_role_catalog_001_read_and_pin_version(oc_client, oc_env):
    """FIT-orchestration-center-role-catalog-001: Read the SPG role catalog and pin its version."""
    # Step 1: the default read.
    default = _envelope_ok(oc_client.get_role_catalog(), "default catalog")
    catalog_version = default.get("catalog_version")
    assert isinstance(catalog_version, str) and catalog_version, \
        f"catalog_version is empty: {default!r:.200}"
    roles = default.get("roles")
    assert isinstance(roles, list) and roles, "roles list is empty"

    # Step 2: the projection against the installed catalog file.
    skill_count = 0
    role_names = []
    for role in roles:
        name = role.get("name")
        assert isinstance(name, str) and name, f"a role carries no name: {role!r:.200}"
        role_names.append(name)
        skills = role.get("skills")
        assert isinstance(skills, list) and skills, \
            f"role {name!r} has an empty skills list: {role!r:.200}"
        skill_count += len(skills)
    installed = _installed_catalog(oc_env, catalog_version)
    if installed is not None:
        installed_names = sorted(
            role.get("name") for role in installed.get("roles", [])
            if role.get("review_status") == "approved")
        assert sorted(role_names) == installed_names, (
            "role names differ from the installed catalog file "
            f"({len(role_names)} API vs {len(installed_names)} file)")
    else:
        print(f"[role-catalog-001] installed catalog file not reachable; "
              f"asserting the bundled baseline ({BUNDLED_ROLES} roles / {BUNDLED_SKILLS} skills)")
        assert len(roles) == BUNDLED_ROLES, f"expected {BUNDLED_ROLES} roles, got {len(roles)}"
    assert skill_count == BUNDLED_SKILLS, f"expected {BUNDLED_SKILLS} skills, got {skill_count}"

    # Step 3: the version parameter is an exact filter (same payload).
    pinned = _envelope_ok(
        oc_client.get_role_catalog(catalog_version=catalog_version), "pinned catalog")
    assert pinned.get("catalog_version") == catalog_version
    assert pinned.get("roles") == default.get("roles"), \
        "the pinned read differs from the default read"

    # Step 4: an unknown version is rejected, never an empty 200 catalog.
    res = oc_client.get_role_catalog(catalog_version=UNKNOWN_VERSION)
    assert res.status == 422, f"unknown version: HTTP {res.status}: {res.body[:300]}"
    body = res.json or {}
    assert body.get("status") == "error" and body.get("data") is None, \
        f"unknown version is not an error envelope: {res.body[:300]}"
    message = body.get("message")
    code = message.get("code") if isinstance(message, dict) else message
    assert code == "CATALOG_VERSION_UNAVAILABLE", \
        f"unknown version code is {code!r}: {res.body[:300]}"

    # Step 5: the default read is unchanged (read-only case).
    again = _envelope_ok(oc_client.get_role_catalog(), "re-read catalog")
    assert again.get("catalog_version") == catalog_version, "catalog_version changed between reads"


def _installed_catalog(oc_env, catalog_version) -> dict | None:
    """The installed catalog file, when the center's checkout is reachable."""
    if not oc_env.oc_repo_path:
        return None
    path = Path(oc_env.oc_repo_path) / "etc" / "config" / "role_catalog" / f"{catalog_version}.json"
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
