"""Lightweight local WS/WSS/TCP/UDP servers and clients for SunnyNet tests."""

from __future__ import annotations

import base64
import hashlib
import os
import socket
import ssl
import threading
from typing import Optional

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def _ws_accept(key: str) -> str:
    return base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()


def _recv_exact(sock: socket.socket, count: int) -> bytes:
    chunks: list[bytes] = []
    remaining = count
    while remaining:
        chunk = sock.recv(remaining)
        if not chunk:
            raise ConnectionError("socket closed")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def _read_until(sock: socket.socket, marker: bytes) -> bytes:
    data = b""
    while marker not in data:
        chunk = sock.recv(4096)
        if not chunk:
            break
        data += chunk
    return data


def encode_ws_frame(payload: bytes, opcode: int = 1, mask: bool = False) -> bytes:
    header = bytearray([0x80 | opcode])
    length = len(payload)
    if length < 126:
        header.append((0x80 if mask else 0) | length)
    elif length < 65536:
        header.extend([(0x80 if mask else 0) | 126, *length.to_bytes(2, "big")])
    else:
        header.extend([(0x80 if mask else 0) | 127, *length.to_bytes(8, "big")])
    if mask:
        key = os.urandom(4)
        return bytes(header) + key + bytes(payload[i] ^ key[i % 4] for i in range(length))
    return bytes(header) + payload


def read_ws_frame(sock: socket.socket) -> dict[str, object]:
    first, second = _recv_exact(sock, 2)
    opcode = first & 0x0F
    masked = bool(second & 0x80)
    length = second & 0x7F
    if length == 126:
        length = int.from_bytes(_recv_exact(sock, 2), "big")
    elif length == 127:
        length = int.from_bytes(_recv_exact(sock, 8), "big")
    key = _recv_exact(sock, 4) if masked else None
    payload = _recv_exact(sock, length)
    if key is not None:
        payload = bytes(payload[i] ^ key[i % 4] for i in range(len(payload)))
    return {"opcode": opcode, "payload": payload}


class WsEchoServer:
    """One-shot WebSocket server: greeting, then read one client frame and ack it."""

    def __init__(self, port: int = 0, *, certfile: Optional[str] = None, keyfile: Optional[str] = None, server_message: str = "server hello") -> None:
        self.port = port
        self.certfile = certfile
        self.keyfile = keyfile
        self.server_message = server_message
        self.sock: Optional[socket.socket] = None
        self.thread: Optional[threading.Thread] = None
        self.ssl_context: Optional[ssl.SSLContext] = None
        if certfile and keyfile:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(certfile, keyfile)
            self.ssl_context = ctx

    def start(self) -> "WsEchoServer":
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", self.port))
        self.sock.listen(5)
        self.port = int(self.sock.getsockname()[1])
        self.thread = threading.Thread(target=self._accept_loop, daemon=True)
        self.thread.start()
        return self

    def stop(self) -> None:
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None

    def __enter__(self) -> "WsEchoServer":
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()

    def _accept_loop(self) -> None:
        while self.sock is not None:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                break
            try:
                if self.ssl_context is not None:
                    conn.settimeout(10)
                    conn = self.ssl_context.wrap_socket(conn, server_side=True)
                self._handle(conn)
            except Exception:  # noqa: BLE001 - client may close abruptly in tests
                pass
            finally:
                try:
                    conn.close()
                except OSError:
                    pass

    def _handle(self, conn: socket.socket) -> None:
        conn.settimeout(10)
        raw = _read_until(conn, b"\r\n\r\n")
        lines = raw.split(b"\r\n\r\n", 1)[0].decode("utf-8", "replace").split("\r\n")
        headers: dict[str, str] = {}
        for line in lines[1:]:
            if ":" in line:
                name, value = line.split(":", 1)
                headers[name.strip().lower()] = value.strip()
        response = (
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {_ws_accept(headers.get('sec-websocket-key', ''))}\r\n\r\n"
        )
        conn.sendall(response.encode("ascii"))
        conn.sendall(encode_ws_frame(self.server_message.encode("utf-8"), opcode=1, mask=False))
        read_ws_frame(conn)
        conn.sendall(encode_ws_frame(b"server ack", opcode=1, mask=False))


def ws_client_exchange(proxy_port: int, target_port: int, *, path: str = "/ws", client_message: str = "client hello") -> dict[str, bytes]:
    sock = socket.create_connection(("127.0.0.1", proxy_port), timeout=10)
    try:
        sock.sendall(
            (
                f"GET ws://127.0.0.1:{target_port}{path} HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{target_port}\r\n"
                "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n\r\n"
            ).encode("ascii")
        )
        response = _read_until(sock, b"\r\n\r\n")
        if b"101" not in response.split(b"\r\n", 1)[0]:
            raise ConnectionError(f"WebSocket upgrade failed: {response[:200]!r}")
        greeting = read_ws_frame(sock)
        sock.sendall(encode_ws_frame(client_message.encode("utf-8"), opcode=1, mask=True))
        ack = read_ws_frame(sock)
        return {
            "response": response,
            "server_frame": bytes(greeting["payload"]),
            "ack_frame": bytes(ack["payload"]),
        }
    finally:
        sock.close()


def wss_client_exchange(proxy_port: int, target_port: int, *, path: str = "/wss", client_message: str = "secure hello") -> dict[str, bytes]:
    sock = socket.create_connection(("127.0.0.1", proxy_port), timeout=10)
    try:
        sock.sendall(
            f"CONNECT 127.0.0.1:{target_port} HTTP/1.1\r\nHost: 127.0.0.1:{target_port}\r\n\r\n".encode("ascii")
        )
        connect_reply = _read_until(sock, b"\r\n\r\n")
        if b"200" not in connect_reply.split(b"\r\n", 1)[0]:
            raise ConnectionError(f"CONNECT failed: {connect_reply[:200]!r}")
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        tls = context.wrap_socket(sock, server_hostname="127.0.0.1")
        try:
            tls.sendall(
                (
                    f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1:{target_port}\r\n"
                    "Upgrade: websocket\r\nConnection: Upgrade\r\n"
                    "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n\r\n"
                ).encode("ascii")
            )
            response = _read_until(tls, b"\r\n\r\n")
            if b"101" not in response.split(b"\r\n", 1)[0]:
                raise ConnectionError(f"WebSocket upgrade over TLS failed: {response[:200]!r}")
            greeting = read_ws_frame(tls)
            tls.sendall(encode_ws_frame(client_message.encode("utf-8"), opcode=1, mask=True))
            ack = read_ws_frame(tls)
            return {
                "response": response,
                "server_frame": bytes(greeting["payload"]),
                "ack_frame": bytes(ack["payload"]),
            }
        finally:
            try:
                tls.close()
            except OSError:
                pass
    finally:
        sock.close()


class TcpEchoServer:
    """Local TCP echo server that prefixes replies with ECHO:."""

    def __init__(self) -> None:
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port = int(self.sock.getsockname()[1])
        self._stop = threading.Event()
        self.thread = threading.Thread(target=self._accept_loop, daemon=True)

    def start(self) -> "TcpEchoServer":
        self.thread.start()
        return self

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except OSError:
                break
            threading.Thread(target=self._handle, args=(conn,), daemon=True).start()

    def _handle(self, conn: socket.socket) -> None:
        conn.settimeout(10)
        try:
            while True:
                data = conn.recv(65536)
                if not data:
                    break
                conn.sendall(b"ECHO:" + data)
        except OSError:
            pass
        finally:
            try:
                conn.close()
            except OSError:
                pass

    def close(self) -> None:
        self._stop.set()
        try:
            self.sock.close()
        except OSError:
            pass

    def __enter__(self) -> "TcpEchoServer":
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.close()


class UdpEchoServer:
    """Local UDP echo server used for optional driver/TUN tests."""

    def __init__(self) -> None:
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(0.2)
        self.port = int(self.sock.getsockname()[1])
        self._stop = threading.Event()
        self.thread = threading.Thread(target=self._loop, daemon=True)

    def start(self) -> "UdpEchoServer":
        self.thread.start()
        return self

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                data, addr = self.sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                self.sock.sendto(b"UDPE:" + data, addr)
            except OSError:
                break

    def close(self) -> None:
        self._stop.set()
        try:
            self.sock.close()
        except OSError:
            pass

    def __enter__(self) -> "UdpEchoServer":
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.close()
