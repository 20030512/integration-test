"""Run the Registry Center against test-owned storage and signing material."""

import json
import os
import socket
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import datetime, timedelta, timezone
from threading import Event
from time import monotonic

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from framework.live import client, setting


class RegistryDeployment:
    def __init__(self, source, mode, database=None):
        self.source = source
        self.mode = mode
        self.database = database
        self.process = None
        self.log = source / "runtime.log"
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        self.base = f"http://127.0.0.1:{port}"
        self.profiles = source / "fit-db-profiles"
        self.profiles.mkdir()

        key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "FIT Registry Signer")])
        now = datetime.now(timezone.utc)
        cert = x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
        cert = cert.serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(minutes=1))
        cert = cert.not_valid_after(now + timedelta(hours=1)).sign(key, hashes.SHA256())
        private_path = source / "fit-key.pem"
        private_path.write_bytes(key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
        ))
        cert_path = source / "fit-cert.pem"
        cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        config = {
            "ip": "127.0.0.1", "port": port, "enable_https": "false", "verify_client": "false",
            "registry.sign.enabled": "true", "signature_validation_enabled": "false",
            "registry.sign.jwks_url": "https://registry.fixture.invalid/.well-known/jwks.json",
            "jwk_private_key_path": private_path.as_posix(), "jwk_cert_path": cert_path.as_posix(),
            "jwk_private_key_password": "", "owner.isolation.enabled": "false",
            "agent_approval_enabled": "false", "use_vectordb": "false", "integration.enabled": "false",
        }
        (source / "etc/conf/server.conf").write_text(
            "".join(f"{key}={value}\n" for key, value in config.items()), encoding="utf-8",
        )
        self.mode_configuration = source / "etc/conf/persistence.conf"
        self.original_configuration = self.mode_configuration.read_text(encoding="utf-8")
        self.configure_mode(mode)

    def configure_mode(self, mode):
        before = self.original_configuration
        assert "persistence.mode=file" in before
        self.mode_configuration.write_text(before.replace("persistence.mode=file", f"persistence.mode={mode}"),
                                           encoding="utf-8")
        self.mode = mode

    def override_config(self, **settings):
        directory = self.source / "etc/conf"
        properties = directory / "server.properties"
        property_keys = {line.partition("=")[0] for line in properties.read_text(encoding="utf-8").splitlines()
                         if "=" in line and not line.lstrip().startswith("#")}
        self._update_config(properties, {k: v for k, v in settings.items() if k in property_keys})
        self._update_config(directory / "server.conf", {k: v for k, v in settings.items() if k not in property_keys})

    @staticmethod
    def _update_config(config, settings):
        if not settings:
            return
        lines = config.read_text(encoding="utf-8").splitlines()
        updated = [line for line in lines if line.partition("=")[0] not in settings]
        updated.extend(f"{key}={value}" for key, value in settings.items())
        config.write_text("\n".join(updated) + "\n", encoding="utf-8")

    def start(self, environment=None, *, entrypoint="agent_registry.start"):
        assert self.process is None
        env = {key: value for key, value in os.environ.items() if key not in {
            "REGISTRY_PERSISTENCE_MODE", "PERSISTENCE_MODE", "REGISTRY_SQLITE_PATH", "SQLITE_PATH",
        }}
        env.update(DATABASE_CONFIG_DIR=str(self.profiles), PYTHONIOENCODING="utf-8", PYTHONPATH=str(self.source))
        if self.database:
            env.update(self.database.environment())
        env.update(environment or {})
        with self.log.open("w", encoding="utf-8") as log:
            self.process = subprocess.Popen(
                [setting("REGISTRY_DRIVER_PYTHON") or sys.executable, "-m", entrypoint],
                cwd=self.source, env=env, stdout=log, stderr=subprocess.STDOUT,
            )

    def ready(self):
        deadline = monotonic() + 35
        with self.connect() as session:
            while monotonic() < deadline and self.process.poll() is None:
                try:
                    response = session.get("/health", timeout=1)
                    if response.status_code == 200:
                        assert response.json()["status"] == "ok"
                        return
                except httpx.TransportError:
                    pass
                Event().wait(0.15)
        raise AssertionError(f"registry did not become ready; see {self.log}")

    def failed_startup(self):
        assert self.process.wait(timeout=30) != 0
        with self.connect() as probe, pytest.raises(httpx.TransportError):
            probe.get("/health", timeout=1)
        return self.log.read_text(encoding="utf-8")

    def stop(self):
        if self.process is None:
            return
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=8)
        self.process = None

    def connect(self):
        return client(self.base)

    def write_profile(self, mode, data):
        (self.profiles / f"{mode}.json").write_text(json.dumps(data), encoding="utf-8")

    def file_cards(self):
        path = self.source / "data/agentcard.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []

    def rows(self, name, organization):
        query = "SELECT description,status FROM agent_card WHERE name = {0} AND organization = {0}"
        if self.mode == "sqlite":
            path = self.source / "data/agents.db"
            assert path.is_file()
            with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as database:
                return database.execute(query.format("?"), (name, organization)).fetchall()
        return self.database.query(query.format("%s"), (name, organization))
