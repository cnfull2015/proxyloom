"""Shared local servers and client helpers for the test suite."""

from __future__ import annotations

import base64
import datetime
import gzip
import http.client
import ipaddress
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import threading
import time
import unittest
import uuid
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

TEST_ROOT = ROOT / ".test-tmp"

try:  # cryptography is an optional dependency of ProxyLoom.
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    CRYPTOGRAPHY_AVAILABLE = True
except ImportError:  # pragma: no cover
    CRYPTOGRAPHY_AVAILABLE = False


def _read_chunked_request(rfile: Any) -> bytes:
    chunks: list[bytes] = []
    while True:
        line = rfile.readline()
        if not line:
            break
        size = int(line.split(b";", 1)[0].strip(), 16)
        if size == 0:
            while True:
                trailer = rfile.readline()
                if trailer in (b"\r\n", b"\n", b""):
                    break
            break
        chunks.append(rfile.read(size))
        rfile.read(2)
    return b"".join(chunks)


@dataclass
class UpstreamState:
    lock: threading.Lock
    requests: list[dict[str, Any]]
    counters: dict[str, int]
    counter_file: Path


class _UpstreamHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        pass

    @property
    def state(self) -> UpstreamState:
        return self.server.state  # type: ignore[attr-defined]

    def _read_body(self) -> bytes:
        if "chunked" in self.headers.get("Transfer-Encoding", "").lower():
            return _read_chunked_request(self.rfile)
        length = int(self.headers.get("Content-Length", "0") or 0)
        return self.rfile.read(length) if length > 0 else b""

    def _record(self, body: bytes) -> dict[str, Any]:
        record = {
            "method": self.command,
            "path": self.path,
            "headers": [[name, value] for name, value in self.headers.items()],
            "body": body,
            "server_port": self.server.server_address[1],
        }
        with self.state.lock:
            self.state.requests.append(record)
        return record

    def _send(
        self,
        status: int,
        body: bytes = b"",
        content_type: str = "application/octet-stream",
        extra_headers: Optional[list[tuple[str, str]]] = None,
    ) -> None:
        self.send_response(status)
        if status not in (204, 304):
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
        if extra_headers:
            for name, value in extra_headers:
                self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD" and status not in (204, 304) and body:
            self.wfile.write(body)

    def _json(self, payload: Any, status: int = 200, extra_headers: Optional[list[tuple[str, str]]] = None) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8", extra_headers)

    def _route(self) -> None:
        body = self._read_body()
        record = self._record(body)
        parsed = urlsplit(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        if path == "/json":
            self._json({"ok": True, "value": query.get("value", ["default"])[0], "path": self.path})
            return
        if path == "/echo":
            payload = {
                "method": record["method"],
                "path": record["path"],
                "headers": record["headers"],
                "body_text": body.decode("utf-8", errors="replace"),
                "body_base64": base64.b64encode(body).decode("ascii"),
                "body_size": len(body),
            }
            self._json(payload)
            return
        if path == "/gzip":
            raw = json.dumps({"compressed": True, "text": "你好 gzip"}).encode("utf-8")
            packed = gzip.compress(raw)
            self._send(
                200,
                packed,
                "application/json; charset=utf-8",
                [("Content-Encoding", "gzip")],
            )
            return
        if path == "/chunked":
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            if self.command != "HEAD":
                for chunk in (b"hello ", b"chunked ", "世界".encode("utf-8")):
                    self.wfile.write(f"{len(chunk):x}\r\n".encode("ascii") + chunk + b"\r\n")
                self.wfile.write(b"0\r\n\r\n")
            return
        if path == "/binary":
            self._send(200, bytes([0, 255, 1, 2, 3, 128, 10, 13, 92, 34]), "application/octet-stream")
            return
        if path == "/empty":
            self._send(204)
            return
        if path == "/head":
            self._send(200, b"hello world", "text/plain; charset=utf-8")
            return
        if path == "/slow":
            delay = float(query.get("delay", ["1.0"])[0])
            time.sleep(delay)
            self._json({"slow": True, "delay": delay})
            return
        if path == "/redirect":
            self._send(302, b"", "text/plain", [("Location", "/echo")])
            return
        if path == "/eof":
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            self.wfile.write(b"body until eof")
            return
        if path == "/set-cookie":
            self._json({"cookies": True}, extra_headers=[("Set-Cookie", "a=1; Path=/"), ("Set-Cookie", "b=2; Path=/")])
            return
        if path.startswith("/status/"):
            code = int(path.rsplit("/", 1)[1])
            self._json({"status": code}, status=code)
            return
        if path == "/counter":
            with self.state.lock:
                count = self.state.counters.get("counter", 0) + 1
                self.state.counters["counter"] = count
            self._json({"count": count, "body_text": body.decode("utf-8", errors="replace")})
            return
        self._json({"error": "not found", "path": self.path}, status=404)

    do_GET = _route
    do_POST = _route
    do_PUT = _route
    do_PATCH = _route
    do_DELETE = _route
    do_HEAD = _route
    do_OPTIONS = _route


def _make_upstream_cert(directory: Path) -> tuple[Path, Path]:
    if not CRYPTOGRAPHY_AVAILABLE:
        raise RuntimeError("cryptography is required for TLS test servers")
    directory.mkdir(parents=True, exist_ok=True)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    now = datetime.datetime.now(datetime.timezone.utc)
    name = x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "ProxyLoom Tests"),
            x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1"),
        ]
    )
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=2))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.IPAddress(ipaddress.ip_address("127.0.0.1")), x509.DNSName("localhost")]
            ),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    key_path = directory / "upstream.key.pem"
    cert_path = directory / "upstream.cert.pem"
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.TraditionalOpenSSL,
            serialization.NoEncryption(),
        )
    )
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return cert_path, key_path


class LocalHttpServer:
    """Threaded local upstream HTTP(S) server with deterministic test routes."""

    def __init__(self, *, tls: bool = False, cert_dir: Optional[Path] = None) -> None:
        self.tls = tls
        self.cert_path: Optional[Path] = None
        self.key_path: Optional[Path] = None
        state = UpstreamState(
            lock=threading.Lock(),
            requests=[],
            counters={},
            counter_file=Path("."),
        )
        self.httpd = _QuietThreadingHTTPServer(("127.0.0.1", 0), _UpstreamHandler)
        self.httpd.daemon_threads = True
        self.httpd.state = state  # type: ignore[attr-defined]
        self.state = state
        self.host = "127.0.0.1"
        if tls:
            assert cert_dir is not None
            self.cert_path, self.key_path = _make_upstream_cert(cert_dir)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(str(self.cert_path), str(self.key_path))
            self.httpd.socket = context.wrap_socket(self.httpd.socket, server_side=True)
        self.port = int(self.httpd.server_address[1])
        self._thread: Optional[threading.Thread] = None

    def start(self) -> "LocalHttpServer":
        self._thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        try:
            self.httpd.shutdown()
        finally:
            self.httpd.server_close()
            if self._thread is not None:
                self._thread.join(timeout=3)

    def url(self, path: str = "/") -> str:
        scheme = "https" if self.tls else "http"
        return f"{scheme}://{self.host}:{self.port}{path}"

    @property
    def requests(self) -> list[dict[str, Any]]:
        with self.state.lock:
            return list(self.state.requests)

    def __enter__(self) -> "LocalHttpServer":
        return self.start()

    def __exit__(self, *exc: Any) -> None:
        self.stop()


class _QuietThreadingHTTPServer(ThreadingHTTPServer):
    def handle_error(self, request: Any, client_address: Any) -> None:
        # Clients intentionally time out or disconnect during failure tests;
        # do not print tracebacks from the synthetic upstream handler threads.
        pass


def split_proxy_url(proxy_url: str) -> tuple[str, int]:
    parsed = urlsplit(proxy_url)
    assert parsed.hostname and parsed.port
    return parsed.hostname, parsed.port


def http_via_proxy(
    proxy_url: str,
    method: str,
    url: str,
    *,
    headers: Optional[dict[str, str]] = None,
    body: Any = None,
    timeout: float = 8.0,
) -> SimpleNamespace:
    proxy_host, proxy_port = split_proxy_url(proxy_url)
    parsed = urlsplit(url)
    outgoing = {"Host": parsed.netloc}
    if headers:
        outgoing.update(headers)
    connection = http.client.HTTPConnection(proxy_host, proxy_port, timeout=timeout)
    try:
        connection.request(method, url, body=body, headers=outgoing)
        response = connection.getresponse()
        data = response.read()
        try:
            parsed_json = json.loads(data.decode("utf-8")) if data else None
        except (UnicodeDecodeError, ValueError):
            parsed_json = None
        return SimpleNamespace(
            status=response.status,
            headers={name.lower(): value for name, value in response.getheaders()},
            body=data,
            json=parsed_json,
        )
    finally:
        connection.close()


def https_via_proxy(
    proxy_url: str,
    upstream_host: str,
    upstream_port: int,
    *,
    method: str = "GET",
    path: str = "/",
    headers: Optional[dict[str, str]] = None,
    body: Any = None,
    context: Optional[ssl.SSLContext] = None,
    timeout: float = 10.0,
) -> SimpleNamespace:
    proxy_host, proxy_port = split_proxy_url(proxy_url)
    outgoing = {"Host": f"{upstream_host}:{upstream_port}"}
    if headers:
        outgoing.update(headers)
    connection = http.client.HTTPSConnection(
        proxy_host, proxy_port, context=context, timeout=timeout
    )
    try:
        connection.set_tunnel(upstream_host, upstream_port)
        connection.request(method, path, body=body, headers=outgoing)
        response = connection.getresponse()
        data = response.read()
        try:
            parsed_json = json.loads(data.decode("utf-8")) if data else None
        except (UnicodeDecodeError, ValueError):
            parsed_json = None
        return SimpleNamespace(
            status=response.status,
            headers={name.lower(): value for name, value in response.getheaders()},
            body=data,
            json=parsed_json,
        )
    finally:
        connection.close()


def raw_via_proxy(proxy_url: str, payload: bytes, timeout: float = 5.0) -> bytes:
    host, port = split_proxy_url(proxy_url)
    with socket.create_connection((host, port), timeout=timeout) as sock:
        sock.sendall(payload)
        chunks: list[bytes] = []
        sock.settimeout(timeout)
        while True:
            try:
                data = sock.recv(65536)
            except socket.timeout:
                break
            if not data:
                break
            chunks.append(data)
        return b"".join(chunks)


def cli_environment(env_extra: Optional[dict[str, str]] = None) -> dict[str, str]:
    env = os.environ.copy()
    existing = env.get("PYTHONPATH", "")
    if str(SRC) not in existing.split(os.pathsep):
        env["PYTHONPATH"] = str(SRC) + (os.pathsep + existing if existing else "")
    env["PYTHONIOENCODING"] = "utf-8"
    if env_extra:
        env.update(env_extra)
    return env


def run_cli(
    *args: str,
    timeout: float = 25.0,
    env_extra: Optional[dict[str, str]] = None,
) -> subprocess.CompletedProcess[str]:
    env = cli_environment(env_extra)
    return subprocess.run(
        [sys.executable, "-m", "proxyloom", *args],
        cwd=str(ROOT),
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


class LoomTestCase(unittest.TestCase):
    """Provides a workspace-local temporary state directory per test."""

    def setUp(self) -> None:
        TEST_ROOT.mkdir(parents=True, exist_ok=True)
        # tempfile.mkdtemp creates a directory with a restrictive ACL that the
        # Windows workspace sandbox cannot write into; a normal mkdir inherits
        # the workspace grant instead.
        self.tmp = TEST_ROOT / f"test-{uuid.uuid4().hex[:12]}"
        self.tmp.mkdir(parents=True)
        self.home = self.tmp / "home"

    def tearDown(self) -> None:
        # Run registered cleanup callbacks (for example CLI daemon shutdown)
        # before deleting this test's state directory.
        self.doCleanups()
        # Guard against ever removing anything outside this test's directory.
        resolved = self.tmp.resolve()
        if resolved.parent == TEST_ROOT.resolve() and resolved.name.startswith("test-"):
            shutil.rmtree(resolved, ignore_errors=True)
