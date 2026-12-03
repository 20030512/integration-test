"""Registry storage backends and SQL profile startup against live databases."""

from contextlib import ExitStack, closing
from functools import partial

import pytest

from framework.live import REGISTRY, fit, fixture_id, response_json, setting
from framework.sql_databases import sql_storage
from _registry_deployment import RegistryDeployment
from framework.registry_fixtures import _card, _remove, _resource

case = partial(fit, "registry-center")
CARDS = f"{REGISTRY}/agent-cards"


def start(registry_source, mode, cleanup, *, profile=None, environment=None, precreate=True):
    backend = cleanup.enter_context(sql_storage(mode, "registry", precreate=precreate)) if mode not in ("file", "sqlite") else None
    deployment = RegistryDeployment(registry_source, mode, backend)
    cleanup.callback(deployment.stop)
    if profile:
        deployment.write_profile(mode, profile)
    deployment.start(environment)
    deployment.ready()
    return deployment


def create(session, cleanup, *, layer=None, marker=None):
    agent = _card(fixture_id("fit-store"), organization=fixture_id("fit-org"), description=marker or "Storage fixture")
    detail = _resource(REGISTRY, agent)
    wrapped = {"agentCard": agent, "layer": layer} if layer else agent
    result = session.post(CARDS, json={"agentCards": [wrapped]})
    if result.status_code == 201:
        cleanup.callback(_remove, session, detail)
    item, = response_json(result, 201)["results"]
    assert item["name"] == agent["name"] and item["organization"] == agent["provider"]["organization"]
    assert item["status"] == "published"
    assert item["registrySigned"] is True
    stored, = response_json(session.get(detail))["agentCards"]
    assert stored["name"] == agent["name"] and stored["provider"] == agent["provider"]
    assert stored["signatures"]
    return agent, detail


def delete(session, detail):
    assert response_json(session.delete(detail))["deleted"] is True
    assert response_json(session.get(detail))["agentCards"] == []


def update(session, agent, detail, *, layer=None):
    replacement = agent | {"description": "Storage fixture revised"}
    item = {"agentCard": replacement, "layer": layer} if layer else replacement
    response = session.put(detail, json={"agentCards": [item]})
    applied, = response_json(response)["results"]
    assert applied["name"] == agent["name"] and applied["organization"] == agent["provider"]["organization"]
    assert applied["registrySigned"] is True
    if layer:
        assert applied["layer"] == layer
    stored, = response_json(session.get(detail))["agentCards"]
    assert stored["description"] == replacement["description"]
    return replacement["description"]


def check_sql(deployment, agent, expected):
    assert deployment.rows(agent["name"], agent["provider"]["organization"]) == expected
    assert not any(row["name"] == agent["name"] for row in deployment.file_cards())


def expect_backend(deployment, text):
    assert text in deployment.log.read_text(encoding="utf-8")


@case("FIT-registry-center-db-adaptation-001")
def test_postgresql_persists_and_serves_agentcard(registry_source):
    """FIT-registry-center-db-adaptation-001: Register and delete a card in real PostgreSQL."""
    with ExitStack() as cleanup:
        deployment = start(registry_source, "postgresql", cleanup)
        session = cleanup.enter_context(deployment.connect())
        expect_backend(deployment, "PostgreSQL connection pool initialized")
        agent, path = create(session, cleanup)
        check_sql(deployment, agent, [(agent["description"], "published")])
        delete(session, path)
        check_sql(deployment, agent, [])


@case("FIT-registry-center-db-adaptation-002")
def test_mysql_update_changes_persisted_agentcard(registry_source):
    """FIT-registry-center-db-adaptation-002: Confirm an updated card in real MySQL."""
    with ExitStack() as cleanup:
        deployment = start(registry_source, "mysql", cleanup)
        session = cleanup.enter_context(deployment.connect())
        expect_backend(deployment, "MySQL connection pool initialized")
        agent, path = create(session, cleanup)
        description = update(session, agent, path)
        check_sql(deployment, agent, [(description, "published")])
        delete(session, path)
        check_sql(deployment, agent, [])


@case("FIT-registry-center-db-adaptation-003")
def test_file_store_works_with_no_sql_profiles(registry_source):
    """FIT-registry-center-db-adaptation-003: Read and remove a card from the default JSON store."""
    with ExitStack() as cleanup:
        deployment = start(registry_source, "file", cleanup)
        session = cleanup.enter_context(deployment.connect())
        assert not list(deployment.profiles.glob("*.json"))
        expect_backend(deployment, "FileStorage initialized")
        assert "connection pool initialized" not in deployment.log.read_text(encoding="utf-8")
        agent, path = create(session, cleanup)
        card, = [row for row in deployment.file_cards() if row["name"] == agent["name"]]
        assert card["description"] == agent["description"]
        delete(session, path)
        assert not any(row["name"] == agent["name"] for row in deployment.file_cards())


@case("FIT-registry-center-db-adaptation-004")
def test_registry_uses_named_database_secret_without_logging_it(registry_source):
    """FIT-registry-center-db-adaptation-004: Resolve the configured secret reference."""
    with ExitStack() as cleanup:
        database = cleanup.enter_context(sql_storage("postgresql", "registry"))
        deployment = RegistryDeployment(registry_source, "postgresql", database)
        cleanup.callback(deployment.stop)
        profile = {"password_env": "FIT_REGISTRY_DB_SECRET"}
        deployment.write_profile("postgresql", profile)
        deployment.start({"FIT_REGISTRY_DB_SECRET": database.password, "POSTGRES_PASSWORD": "unused generic credential"})
        deployment.ready()
        session = cleanup.enter_context(deployment.connect())
        agent, path = create(session, cleanup)
        check_sql(deployment, agent, [(agent["description"], "published")])
        logs = deployment.log.read_text(encoding="utf-8")
        assert all(value in logs for value in (database.db_name, database.host, database.user))
        if database.password in logs:
            pytest.fail("database password leaked to startup logs", pytrace=False)
        delete(session, path)
        assert profile == {"password_env": "FIT_REGISTRY_DB_SECRET"}


@case("FIT-registry-center-db-adaptation-005")
def test_sqlite_persists_the_published_agentcard(registry_source):
    """FIT-registry-center-db-adaptation-005: Register and remove a card in the SQLite file."""
    with ExitStack() as cleanup:
        deployment = start(registry_source, "sqlite", cleanup, profile={"path": "data/agents.db"})
        session = cleanup.enter_context(deployment.connect())
        expect_backend(deployment, "SQLiteStorage initialized with path:")
        agent, path = create(session, cleanup)
        check_sql(deployment, agent, [(agent["description"], "published")])
        delete(session, path)
        check_sql(deployment, agent, [])


@case("FIT-registry-center-db-adaptation-006")
def test_gauss_database_stores_a_published_card(registry_source):
    """FIT-registry-center-db-adaptation-006: Store and query a card in a real Gauss instance."""
    with ExitStack() as cleanup:
        deployment = start(registry_source, "gauss", cleanup)
        session = cleanup.enter_context(deployment.connect())
        expect_backend(deployment, "GaussDB connection pool initialized")
        agent, path = create(session, cleanup)
        check_sql(deployment, agent, [(agent["description"], "published")])
        delete(session, path)
        check_sql(deployment, agent, [])


@case("FIT-registry-center-db-adaptation-008")
@pytest.mark.parametrize("mode", ("file", "sqlite"))
def test_file_and_sqlite_keep_published_status_after_update(mode, registry_source):
    """FIT-registry-center-db-adaptation-008: Persist the updated description in both local backends."""
    with ExitStack() as cleanup:
        deployment = start(registry_source, mode, cleanup)
        session = cleanup.enter_context(deployment.connect())
        agent, path = create(session, cleanup)
        description = update(session, agent, path)
        if mode == "file":
            assert [item["description"] for item in deployment.file_cards() if item["name"] == agent["name"]] == [description]
            managed = response_json(session.get(f"{CARDS}/manage"))["agentCards"]
            item, = [item for item in managed if item["name"] == agent["name"]]
            assert item["publishStatus"] == "published"
        else:
            check_sql(deployment, agent, [(description, "published")])
        delete(session, path)
        if mode == "sqlite":
            check_sql(deployment, agent, [])
        else:
            assert not any(row["name"] == agent["name"] for row in deployment.file_cards())


@case("FIT-registry-center-db-adaptation-009")
@pytest.mark.parametrize("mode", ("postgresql", "gauss"))
def test_sql_layer_update_preserves_review_state(mode, registry_source):
    """FIT-registry-center-db-adaptation-009: Update content and layer while keeping publication."""
    with ExitStack() as cleanup:
        deployment = start(registry_source, mode, cleanup)
        session = cleanup.enter_context(deployment.connect())
        agent, path = create(session, cleanup, layer="service")
        description = update(session, agent, path, layer="network")
        record = response_json(session.get(path.replace("agent-cards/", "agent-cards-with-layer/")))
        assert record["agentCard"]["description"] == description and record["layer"] == "network"
        check_sql(deployment, agent, [(description, "published")])
        delete(session, path)
        check_sql(deployment, agent, [])


@case("FIT-registry-center-third-party-db-001")
def test_external_mysql_schema_and_crud(registry_source):
    """FIT-registry-center-third-party-db-001: Bootstrap schema and run CRUD on external MySQL."""
    with ExitStack() as cleanup:
        deployment = start(registry_source, "mysql", cleanup)
        session = cleanup.enter_context(deployment.connect())
        expected = {"agent_card", "tag", "agent_status_history"}
        rows = deployment.database.query("SELECT table_name FROM information_schema.tables WHERE table_schema = %s",
                                        (deployment.database.db_name,))
        assert expected <= {row[0] for row in rows}
        expect_backend(deployment, "MySQL connection pool initialized")
        agent, path = create(session, cleanup)
        check_sql(deployment, agent, [(agent["description"], "published")])
        delete(session, path)
        check_sql(deployment, agent, [])


@case("FIT-registry-center-third-party-db-002")
def test_registry_bootstraps_database_missing_from_postgresql(registry_source):
    """FIT-registry-center-third-party-db-002: Create the configured PostgreSQL database at startup."""
    with ExitStack() as cleanup:
        database = cleanup.enter_context(sql_storage("postgresql", "registry", precreate=False))
        with closing(database.connect(administrator=True)) as admin, admin.cursor() as cursor:
            statement = "SELECT datname FROM pg_database WHERE datname = %s"
            cursor.execute(statement, (database.db_name,))
            assert cursor.fetchall() == []
            deployment = RegistryDeployment(registry_source, "postgresql", database)
            cleanup.callback(deployment.stop)
            deployment.start()
            deployment.ready()
            cursor.execute(statement, (database.db_name,))
            assert cursor.fetchall() == [(database.db_name,)]
        session = cleanup.enter_context(deployment.connect())
        agent, path = create(session, cleanup)
        check_sql(deployment, agent, [(agent["description"], "published")])
        delete(session, path)
        check_sql(deployment, agent, [])


@case("FIT-registry-center-third-party-db-006")
def test_invalid_sql_profile_fails_before_any_listener_binds(registry_source):
    """FIT-registry-center-third-party-db-006: Reject literal secrets and invalid PostgreSQL profiles."""
    with ExitStack() as cleanup:
        database = cleanup.enter_context(sql_storage("postgresql", "registry"))
        deployment = RegistryDeployment(registry_source, "postgresql", database)
        cleanup.callback(deployment.stop)
        invalid_profiles = [
            ({"password": "disallowed-fixture-secret"}, "unsupported or literal-secret field"),
            ({"password_env": "FIT_MISSING_DB_SECRET"}, "FIT_MISSING_DB_SECRET is not set"),
            ({"unexpected": True}, "unsupported or literal-secret field"),
        ]
        for profile, expected in invalid_profiles:
            deployment.write_profile("postgresql", profile)
            deployment.start()
            log = deployment.failed_startup()
            assert expected.lower() in log.lower()
            assert "db/postgresql.json" in log.replace("\\", "/")
            assert "disallowed-fixture-secret" not in log
            deployment.stop()
        deployment.write_profile("postgresql", {"password_env": "FIT_REGISTRY_DB_SECRET"})
        deployment.start({"FIT_REGISTRY_DB_SECRET": database.password})
        deployment.ready()


@case("FIT-registry-center-db-adaptation-007")
def test_registry_selects_new_storage_only_after_restart(registry_source):
    """FIT-registry-center-db-adaptation-007: Switch the active store on restart without migrating data."""
    with sql_storage("postgresql", "registry") as database, ExitStack() as cleanup:
        deployment = RegistryDeployment(registry_source, "postgresql", database)
        cleanup.callback(deployment.stop)
        deployment.start()
        deployment.ready()
        with deployment.connect() as session, ExitStack() as owned:
            sql_agent, sql_path = create(session, owned, marker="Only in PostgreSQL")
            # The private database is dropped by sql_storage, including this seed on failure.
            owned.pop_all()
        deployment.stop()
        deployment.configure_mode("file")
        deployment.start()
        deployment.ready()
        with deployment.connect() as session, ExitStack() as owned:
            first, first_path = create(session, owned, marker="File-mode card before mode change")
            deployment.configure_mode("postgresql")
            assert response_json(session.get(first_path))["agentCards"][0]["name"] == first["name"]
            second, second_path = create(session, owned, marker="File-mode card after mode change")
            for agent in (first, second):
                assert not database.query("SELECT name FROM agent_card WHERE name = %s", (agent["name"],))
            owned.pop_all()
        deployment.stop()
        deployment.start()
        deployment.ready()
        with deployment.connect() as session:
            assert response_json(session.get(first_path))["agentCards"] == []
            assert response_json(session.get(second_path))["agentCards"] == []
            assert response_json(session.get(sql_path))["agentCards"][0]["name"] == sql_agent["name"]
            delete(session, sql_path)
        deployment.stop()
        deployment.configure_mode("file")
        deployment.start()
        deployment.ready()
        with deployment.connect() as session:
            for path in (first_path, second_path):
                delete(session, path)
        assert "persistence.mode=file" in deployment.mode_configuration.read_text(encoding="utf-8")
