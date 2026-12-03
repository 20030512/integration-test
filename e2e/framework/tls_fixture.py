"""Ephemeral certificate authority and leaves for real loopback TLS tests."""
import ipaddress
import secrets
import ssl
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID


@dataclass(frozen=True)
class Leaf:
    certificate: Path
    key: Path
    password_file: Path | None

    def server_context(self):
        config = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        password = self.password_file.read_text(encoding="utf-8") if self.password_file else None
        config.load_cert_chain(self.certificate, self.key, password)
        return config

    def client_pair(self):
        assert self.password_file is None
        return str(self.certificate), str(self.key)


class CertificateAuthority:
    def __init__(self, folder):
        self.folder = folder
        self.folder.mkdir()
        self._key = ec.generate_private_key(ec.SECP256R1())
        self._name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "FIT test authority")])
        basic = self._builder(self._name, self._key.public_key())
        self._ca = basic.add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True).sign(
            self._key, hashes.SHA256(),
        )
        self.trust = folder / "ca.cer"
        self.trust.write_bytes(self._ca.public_bytes(serialization.Encoding.PEM))

    def _builder(self, subject, public_key):
        now = datetime.now(timezone.utc)
        return x509.CertificateBuilder().subject_name(subject).issuer_name(self._name).public_key(public_key).serial_number(
            x509.random_serial_number(),
        ).not_valid_before(now - timedelta(minutes=2)).not_valid_after(now + timedelta(hours=12))

    def leaf(self, name, *, server=False):
        key = ec.generate_private_key(ec.SECP256R1())
        cn = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
        builder = self._builder(cn, key.public_key()).add_extension(
            x509.BasicConstraints(ca=False, path_length=None), critical=True,
        ).add_extension(x509.ExtendedKeyUsage([
            ExtendedKeyUsageOID.SERVER_AUTH if server else ExtendedKeyUsageOID.CLIENT_AUTH,
        ]), critical=False)
        if server:
            builder = builder.add_extension(x509.SubjectAlternativeName([
                x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
            ]), critical=False)
        cert = builder.sign(self._key, hashes.SHA256())
        path = self.folder / f"{name}.cer"
        path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        password_file = None
        encryption = serialization.NoEncryption()
        if server:
            password = f"pA9!{secrets.token_urlsafe(24)}"
            password_file = self.folder / f"{name}.pass"
            password_file.write_text(password, encoding="utf-8")
            encryption = serialization.BestAvailableEncryption(password.encode())
        private_key = self.folder / f"{name}.pem"
        private_key.write_bytes(key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, encryption,
        ))
        return Leaf(path, private_key, password_file)
