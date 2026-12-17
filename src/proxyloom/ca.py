"""Local certificate authority for opt-in HTTPS interception.

The base proxy works without any third-party package. HTTPS body capture needs
``cryptography`` (the ``mitm`` extra) and creates a private CA in the state
directory. The CA key never leaves that directory.
"""

from __future__ import annotations

import hashlib
import ipaddress
import os
import ssl
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional


class MitmUnavailableError(RuntimeError):
    """Raised when HTTPS interception was requested but cannot be enabled."""


def _require_cryptography() -> dict[str, Any]:
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
    except ImportError as exc:  # pragma: no cover - exercised in environments without the extra
        raise MitmUnavailableError(
            "HTTPS body capture needs the optional 'cryptography' package. "
            "Install it with: pip install \"proxyloom[mitm]\" "
            "(HTTP proxying and CONNECT tunnels work without it)."
        ) from exc
    return {
        "x509": x509,
        "hashes": hashes,
        "serialization": serialization,
        "rsa": rsa,
        "ExtendedKeyUsageOID": ExtendedKeyUsageOID,
        "NameOID": NameOID,
    }


class CertificateAuthority:
    """Creates and caches a local root CA and per-host leaf certificates."""

    CA_KEY_NAME = "ca.key.pem"
    CA_CERT_NAME = "ca.cert.pem"
    LEAF_KEY_NAME = "leaf.key.pem"
    CA_VALID_DAYS = 3650
    LEAF_VALID_DAYS = 90

    def __init__(self, home: Path) -> None:
        self.home = Path(home)
        self.dir = self.home / "ca"
        self.hosts_dir = self.dir / "hosts"
        self.key_path = self.dir / self.CA_KEY_NAME
        self.cert_path = self.dir / self.CA_CERT_NAME
        self.leaf_key_path = self.dir / self.LEAF_KEY_NAME
        self._lock = threading.RLock()
        self._contexts: dict[str, ssl.SSLContext] = {}
        self._ca_key: Any = None
        self._ca_cert: Any = None
        self._leaf_key: Any = None

    @property
    def exists(self) -> bool:
        return self.key_path.is_file() and self.cert_path.is_file()

    # ------------------------------------------------------------------
    # Creation and validation
    # ------------------------------------------------------------------
    def ensure(self) -> None:
        """Create CA material on first use and load it into memory."""
        crypto = _require_cryptography()
        x509 = crypto["x509"]
        with self._lock:
            if self._ca_key is not None and self._ca_cert is not None:
                if self.leaf_key_path.is_file() and self._leaf_key is not None:
                    return
            self.dir.mkdir(parents=True, exist_ok=True)
            self._set_private_dir(self.dir)

            if self.key_path.is_file() and self.cert_path.is_file():
                private_key = crypto["serialization"].load_pem_private_key(
                    self.key_path.read_bytes(), password=None
                )
                ca_cert = x509.load_pem_x509_certificate(self.cert_path.read_bytes())
                if private_key.public_key().public_numbers() != ca_cert.public_key().public_numbers():
                    raise RuntimeError(
                        "ProxyLoom CA certificate and key do not match. "
                        f"Remove {self.dir} to generate a new CA, then re-trust the new certificate."
                    )
                if ca_cert.not_valid_after_utc <= datetime.now(timezone.utc):
                    raise RuntimeError(
                        "ProxyLoom CA certificate has expired. "
                        f"Remove {self.dir} to generate a new CA, then re-trust the new certificate."
                    )
                self._ca_key = private_key
                self._ca_cert = ca_cert
            else:
                self._generate_ca(crypto)
                # Any leaf signed by an older CA must be discarded.
                self._clear_leaf_cache()

            if self.leaf_key_path.is_file():
                self._leaf_key = crypto["serialization"].load_pem_private_key(
                    self.leaf_key_path.read_bytes(), password=None
                )
            else:
                self._leaf_key = crypto["rsa"].generate_private_key(public_exponent=65537, key_size=2048)
                self._write_private_key(self.leaf_key_path, self._leaf_key, crypto)
            self.hosts_dir.mkdir(parents=True, exist_ok=True)

    def _generate_ca(self, crypto: dict[str, Any]) -> None:
        x509 = crypto["x509"]
        now = datetime.now(timezone.utc)
        key = crypto["rsa"].generate_private_key(public_exponent=65537, key_size=2048)
        subject = x509.Name(
            [
                x509.NameAttribute(crypto["NameOID"].ORGANIZATION_NAME, "ProxyLoom"),
                x509.NameAttribute(crypto["NameOID"].COMMON_NAME, "ProxyLoom Local CA"),
            ]
        )
        public_key = key.public_key()
        cert = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(subject)
            .public_key(public_key)
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5))
            .not_valid_after(now + timedelta(days=self.CA_VALID_DAYS))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(
                x509.KeyUsage(
                    digital_signature=True,
                    content_commitment=False,
                    key_encipherment=False,
                    data_encipherment=False,
                    key_agreement=False,
                    key_cert_sign=True,
                    crl_sign=True,
                    encipher_only=False,
                    decipher_only=False,
                ),
                critical=True,
            )
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(public_key), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(public_key), critical=False)
            .sign(key, crypto["hashes"].SHA256())
        )
        self._write_private_key(self.key_path, key, crypto)
        self.cert_path.write_bytes(cert.public_bytes(crypto["serialization"].Encoding.PEM))
        self._ca_key = key
        self._ca_cert = cert
        self._leaf_key = None
        self._contexts.clear()

    def _write_private_key(self, path: Path, key: Any, crypto: dict[str, Any]) -> None:
        pem = key.private_bytes(
            encoding=crypto["serialization"].Encoding.PEM,
            format=crypto["serialization"].PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=crypto["serialization"].NoEncryption(),
        )
        path.write_bytes(pem)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass

    @staticmethod
    def _set_private_dir(path: Path) -> None:
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass

    def _clear_leaf_cache(self) -> None:
        self._contexts.clear()
        if not self.hosts_dir.is_dir():
            return
        for child in self.hosts_dir.iterdir():
            if child.is_file() and child.name.endswith(".pem"):
                try:
                    child.unlink()
                except OSError:
                    pass

    # ------------------------------------------------------------------
    # Leaf certificates and TLS contexts
    # ------------------------------------------------------------------
    def server_context_for(self, host: str) -> ssl.SSLContext:
        """Return a cached server-side TLS context for ``host``."""
        crypto = _require_cryptography()
        normalized = normalize_host_for_certificate(host)
        with self._lock:
            self.ensure()
            cached = self._contexts.get(normalized)
            if cached is not None:
                return cached

            host_hash = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:32]
            cert_path = self.hosts_dir / f"{host_hash}.pem"
            if not self._leaf_certificate_is_usable(cert_path, normalized, crypto):
                self._issue_leaf(cert_path, normalized, crypto)

            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.load_cert_chain(certfile=str(cert_path), keyfile=str(self.leaf_key_path))
            context.set_alpn_protocols(["http/1.1"])
            self._contexts[normalized] = context
            return context

    def _leaf_certificate_is_usable(
        self, cert_path: Path, normalized_host: str, crypto: dict[str, Any]
    ) -> bool:
        if not cert_path.is_file():
            return False
        try:
            cert = crypto["x509"].load_pem_x509_certificate(cert_path.read_bytes())
        except ValueError:
            return False
        now = datetime.now(timezone.utc)
        if cert.not_valid_after_utc <= now + timedelta(days=1):
            return False
        if cert.issuer != self._ca_cert.subject:
            return False
        # A cached leaf is only valid for the exact host it was issued to.
        try:
            san = cert.extensions.get_extension_for_class(crypto["x509"].SubjectAlternativeName).value
        except crypto["x509"].ExtensionNotFound:
            return False
        expected_ip = _try_ip(normalized_host)
        for name in san:
            if expected_ip is not None and isinstance(name, crypto["x509"].IPAddress):
                return str(name.value) == str(expected_ip)
            if expected_ip is None and isinstance(name, crypto["x509"].DNSName):
                return name.value.lower() == normalized_host
        return False

    def _issue_leaf(self, cert_path: Path, normalized_host: str, crypto: dict[str, Any]) -> None:
        x509 = crypto["x509"]
        now = datetime.now(timezone.utc)
        ip = _try_ip(normalized_host)
        general_name = (
            x509.IPAddress(ip) if ip is not None else x509.DNSName(normalized_host)
        )
        common_name = normalized_host if len(normalized_host) <= 64 else normalized_host[:64]
        subject = x509.Name(
            [
                x509.NameAttribute(crypto["NameOID"].ORGANIZATION_NAME, "ProxyLoom"),
                x509.NameAttribute(crypto["NameOID"].COMMON_NAME, common_name),
            ]
        )
        leaf_public_key = self._leaf_key.public_key()
        ca_public_key = self._ca_key.public_key()
        cert = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(self._ca_cert.subject)
            .public_key(leaf_public_key)
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5))
            .not_valid_after(now + timedelta(days=self.LEAF_VALID_DAYS))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(
                x509.KeyUsage(
                    digital_signature=True,
                    content_commitment=False,
                    key_encipherment=True,
                    data_encipherment=False,
                    key_agreement=False,
                    key_cert_sign=False,
                    crl_sign=False,
                    encipher_only=False,
                    decipher_only=False,
                ),
                critical=True,
            )
            .add_extension(
                x509.ExtendedKeyUsage([crypto["ExtendedKeyUsageOID"].SERVER_AUTH]), critical=False
            )
            .add_extension(x509.SubjectAlternativeName([general_name]), critical=False)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(leaf_public_key), critical=False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_public_key), critical=False
            )
            .sign(self._ca_key, crypto["hashes"].SHA256())
        )
        pem = cert.public_bytes(crypto["serialization"].Encoding.PEM)
        # Serve the leaf followed by the issuing CA. Clients still need the CA in
        # their trust store; this chain just makes verification diagnostics clearer.
        cert_path.write_bytes(pem + self._ca_cert.public_bytes(crypto["serialization"].Encoding.PEM))

    # ------------------------------------------------------------------
    # Introspection
    # ------------------------------------------------------------------
    def fingerprint(self) -> Optional[str]:
        if not self.cert_path.is_file():
            return None
        try:
            cert = _require_cryptography()["x509"].load_pem_x509_certificate(self.cert_path.read_bytes())
        except (MitmUnavailableError, ValueError):
            return None
        digest = hashlib.sha256(cert.public_bytes(_require_cryptography()["serialization"].Encoding.DER)).hexdigest()
        return ":".join(digest[i : i + 2].upper() for i in range(0, len(digest), 2))

    def info(self) -> dict[str, Any]:
        return {
            "exists": self.exists,
            "cert_path": str(self.cert_path),
            "key_path": str(self.key_path),
            "directory": str(self.dir),
            "fingerprint_sha256": self.fingerprint(),
        }


def normalize_host_for_certificate(host: str) -> str:
    value = (host or "").strip()
    if value.startswith("[") and value.endswith("]"):
        value = value[1:-1]
    value = value.rstrip(".")
    if not value:
        raise ValueError("host must not be empty")
    if any(ch in value for ch in ("\r", "\n", "\x00", "/", "\\", " ")):
        raise ValueError(f"invalid host for certificate: {host!r}")
    if _try_ip(value) is None:
        try:
            value = value.encode("idna").decode("ascii").lower()
        except UnicodeError as exc:
            raise ValueError(f"invalid internationalized host: {host!r}") from exc
        if len(value) > 253:
            raise ValueError("host name is too long")
    return value


def _try_ip(host: str) -> Any:
    try:
        return ipaddress.ip_address(host)
    except ValueError:
        return None
