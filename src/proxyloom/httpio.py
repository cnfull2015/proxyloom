"""Strict, small HTTP/1.x message readers used by the proxy and control API."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Optional

from .util import is_header_name


class ProtocolError(Exception):
    """An HTTP framing or syntax error with an associated response status."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


class RequestError(ProtocolError):
    """Malformed, oversized, or unreadable client request."""


class UpstreamError(ProtocolError):
    """An upstream connection, timeout, TLS, or framing failure."""


@dataclass
class Request:
    method: str
    target: str
    version: str
    headers: list[tuple[str, str]]
    body: bytes


@dataclass
class ResponseHead:
    status: int
    reason: str
    version: str
    headers: list[tuple[str, str]]


def _decode_iso(raw: bytes) -> str:
    return raw.decode("iso-8859-1")


def _parse_header_lines(lines: list[bytes], error_cls: type[ProtocolError], status: int) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for line in lines:
        if not line:
            continue
        if line[:1] in (b" ", b"\t"):
            raise error_cls("obsolete folded header lines are not supported", status)
        if b":" not in line:
            raise error_cls("malformed header line", status)
        raw_name, raw_value = line.split(b":", 1)
        name = _decode_iso(raw_name).strip()
        if not is_header_name(name):
            raise error_cls(f"invalid header name: {name!r}", status)
        value = _decode_iso(raw_value.strip(b" \t"))
        if any(ch in value for ch in ("\r", "\n", "\x00")):
            raise error_cls(f"invalid control character in header {name!r}", status)
        pairs.append((name.lower(), value))
    return pairs


def _parse_content_length(headers: list[tuple[str, str]], error_cls: type[ProtocolError], status: int) -> Optional[int]:
    values = [value for name, value in headers if name.lower() == "content-length"]
    if not values:
        return None
    lengths: set[int] = set()
    for value in values:
        for part in value.split(","):
            part = part.strip()
            if not part or not part.isdigit():
                raise error_cls("invalid Content-Length", status)
            try:
                lengths.add(int(part))
            except ValueError:
                raise error_cls("invalid Content-Length", status)
    if len(lengths) != 1:
        raise error_cls("conflicting Content-Length headers", status)
    return next(iter(lengths))


def _transfer_encoding(headers: list[tuple[str, str]]) -> Optional[str]:
    values = [value for name, value in headers if name.lower() == "transfer-encoding"]
    if not values:
        return None
    tokens = [token.strip().lower() for value in values for token in value.split(",") if token.strip()]
    if not tokens:
        return None
    if tokens[-1] != "chunked":
        return "unsupported:" + ", ".join(tokens)
    return "chunked"


async def _read_chunked(
    reader: asyncio.StreamReader,
    timeout: float,
    max_bytes: int,
    error_cls: type[ProtocolError],
    bad_status: int,
    too_large_status: int,
    peer: str,
) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        try:
            line = await asyncio.wait_for(reader.readuntil(b"\r\n"), timeout)
        except (asyncio.TimeoutError, TimeoutError):
            raise error_cls(f"timed out reading {peer} chunk size", 504 if peer == "upstream" else 408)
        except (asyncio.IncompleteReadError, ConnectionError, OSError) as exc:
            raise error_cls(f"connection ended while reading {peer} chunk size: {exc}", bad_status)
        except asyncio.LimitOverrunError:
            raise error_cls(f"{peer} chunk size line is too long", bad_status)
        size_part = line[:-2].split(b";", 1)[0].strip()
        try:
            size = int(size_part, 16)
        except ValueError:
            raise error_cls(f"invalid {peer} chunk size", bad_status)
        if size < 0:
            raise error_cls(f"invalid {peer} chunk size", bad_status)
        if size == 0:
            # Consume optional trailers.
            for _ in range(100):
                try:
                    trailer = await asyncio.wait_for(reader.readuntil(b"\r\n"), timeout)
                except (asyncio.TimeoutError, TimeoutError, ConnectionError, OSError, asyncio.IncompleteReadError):
                    raise error_cls(f"connection ended while reading {peer} trailers", bad_status)
                except asyncio.LimitOverrunError:
                    raise error_cls(f"{peer} trailer line is too long", bad_status)
                if trailer == b"\r\n":
                    return b"".join(chunks)
            raise error_cls(f"too many {peer} trailers", bad_status)
        if total + size > max_bytes:
            raise error_cls(
                f"{peer} body exceeds max_message_bytes ({max_bytes})", too_large_status
            )
        try:
            data = await asyncio.wait_for(reader.readexactly(size + 2), timeout)
        except (asyncio.TimeoutError, TimeoutError):
            raise error_cls(f"timed out reading {peer} chunk data", 504 if peer == "upstream" else 408)
        except (asyncio.IncompleteReadError, ConnectionError, OSError) as exc:
            raise error_cls(f"connection ended while reading {peer} chunk data: {exc}", bad_status)
        if not data.endswith(b"\r\n"):
            raise error_cls(f"{peer} chunk is not terminated by CRLF", bad_status)
        chunks.append(data[:-2])
        total += size


async def _read_body_limited(
    reader: asyncio.StreamReader, timeout: float, max_bytes: int, error_cls: type[ProtocolError],
    timeout_status: int, bad_status: int, peer: str,
) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        try:
            chunk = await asyncio.wait_for(reader.read(65536), timeout)
        except (asyncio.TimeoutError, TimeoutError):
            raise error_cls(f"timed out reading {peer} body", timeout_status)
        except (ConnectionError, OSError) as exc:
            raise error_cls(f"connection error reading {peer} body: {exc}", bad_status)
        if not chunk:
            return b"".join(chunks)
        total += len(chunk)
        if total > max_bytes:
            raise error_cls(f"{peer} body exceeds max_message_bytes ({max_bytes})", bad_status)
        chunks.append(chunk)


async def read_request(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    timeout: float,
    max_message_bytes: int,
) -> Optional[Request]:
    """Read one request, including a chunked or Content-Length body.

    Returns ``None`` when the peer closed cleanly before sending any bytes.
    """
    try:
        raw_head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout)
    except (asyncio.TimeoutError, TimeoutError):
        raise RequestError("timed out reading request headers", 408)
    except asyncio.IncompleteReadError as exc:
        if not exc.partial or not exc.partial.strip():
            return None
        raise RequestError("connection closed before request headers completed", 400)
    except asyncio.LimitOverrunError:
        raise RequestError("request headers are too large", 431)
    except (ConnectionError, OSError):
        return None
    if not raw_head.endswith(b"\r\n\r\n"):
        raise RequestError("request headers are not terminated by CRLF CRLF", 400)
    lines = raw_head[:-4].split(b"\r\n")
    if not lines or not lines[0]:
        raise RequestError("empty request line", 400)
    request_line = _decode_iso(lines[0])
    parts = request_line.split(" ")
    if len(parts) != 3:
        raise RequestError("malformed request line", 400)
    method, target, version = parts
    if not is_header_name(method):
        raise RequestError("invalid HTTP method", 400)
    if version not in ("HTTP/1.1", "HTTP/1.0"):
        raise RequestError("only HTTP/1.0 and HTTP/1.1 are supported", 505)
    if not target or any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in target):
        raise RequestError("invalid request target", 400)
    headers = _parse_header_lines(lines[1:], RequestError, 400)

    transfer_encoding = _transfer_encoding(headers)
    content_length = _parse_content_length(headers, RequestError, 400)
    if transfer_encoding and content_length is not None:
        raise RequestError("both Transfer-Encoding and Content-Length are present", 400)
    if transfer_encoding and transfer_encoding.startswith("unsupported:"):
        raise RequestError("unsupported Transfer-Encoding", 501)

    expects_continue = any(
        name.lower() == "expect" and value.strip().lower() == "100-continue" for name, value in headers
    )
    has_body = bool(transfer_encoding) or bool(content_length)
    if expects_continue and has_body:
        writer.write(b"HTTP/1.1 100 Continue\r\n\r\n")
        await writer.drain()

    body = b""
    if transfer_encoding == "chunked":
        body = await _read_chunked(
            reader, timeout, max_message_bytes, RequestError, 400, 413, "request"
        )
    elif content_length:
        if content_length > max_message_bytes:
            # For a modest oversize body, consume it before replying so common
            # clients receive the 413 instead of a connection reset.
            if content_length <= max_message_bytes + 1024 * 1024:
                try:
                    await asyncio.wait_for(reader.readexactly(content_length), timeout)
                except (asyncio.TimeoutError, TimeoutError, asyncio.IncompleteReadError, ConnectionError, OSError):
                    pass
            raise RequestError(f"request body exceeds max_message_bytes ({max_message_bytes})", 413)
        try:
            body = await asyncio.wait_for(reader.readexactly(content_length), timeout)
        except (asyncio.TimeoutError, TimeoutError):
            raise RequestError("timed out reading request body", 408)
        except (asyncio.IncompleteReadError, ConnectionError, OSError) as exc:
            raise RequestError(f"connection ended while reading request body: {exc}", 400)
    return Request(method=method, target=target, version=version, headers=headers, body=body)


async def read_response_head(reader: asyncio.StreamReader, timeout: float) -> ResponseHead:
    try:
        raw_head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout)
    except (asyncio.TimeoutError, TimeoutError):
        raise UpstreamError("timed out reading upstream response headers", 504)
    except asyncio.IncompleteReadError:
        raise UpstreamError("upstream closed before sending complete response headers", 502)
    except asyncio.LimitOverrunError:
        raise UpstreamError("upstream response headers are too large", 502)
    except (ConnectionError, OSError) as exc:
        raise UpstreamError(f"upstream connection error reading headers: {exc}", 502)
    if not raw_head.endswith(b"\r\n\r\n"):
        raise UpstreamError("upstream response headers are malformed", 502)
    lines = raw_head[:-4].split(b"\r\n")
    status_line = _decode_iso(lines[0])
    parts = status_line.split(" ", 2)
    if len(parts) < 2 or not parts[0].startswith("HTTP/1."):
        raise UpstreamError("upstream returned a malformed status line", 502)
    try:
        status = int(parts[1])
    except ValueError:
        raise UpstreamError("upstream returned a non-numeric status code", 502)
    if not 100 <= status <= 999:
        raise UpstreamError("upstream returned an invalid status code", 502)
    reason = parts[2] if len(parts) > 2 else ""
    headers = _parse_header_lines(lines[1:], UpstreamError, 502)
    return ResponseHead(status=status, reason=reason, version=parts[0], headers=headers)


async def read_response_body(
    reader: asyncio.StreamReader,
    method: str,
    head: ResponseHead,
    timeout: float,
    max_bytes: int,
) -> bytes:
    if method.upper() == "HEAD" or head.status in (204, 304) or 100 <= head.status < 200:
        return b""
    if head.status == 205:
        return b""
    transfer_encoding = _transfer_encoding(head.headers)
    content_length = _parse_content_length(head.headers, UpstreamError, 502)
    if transfer_encoding and content_length is not None:
        raise UpstreamError("upstream sent both Transfer-Encoding and Content-Length", 502)
    if transfer_encoding and transfer_encoding.startswith("unsupported:"):
        raise UpstreamError("upstream used an unsupported Transfer-Encoding", 502)
    if transfer_encoding == "chunked":
        return await _read_chunked(
            reader, timeout, max_bytes, UpstreamError, 502, 502, "upstream"
        )
    if content_length is not None:
        if content_length > max_bytes:
            raise UpstreamError(f"upstream body exceeds max_message_bytes ({max_bytes})", 502)
        try:
            return await asyncio.wait_for(reader.readexactly(content_length), timeout)
        except (asyncio.TimeoutError, TimeoutError):
            raise UpstreamError("timed out reading upstream response body", 504)
        except (asyncio.IncompleteReadError, ConnectionError, OSError) as exc:
            raise UpstreamError(f"upstream connection ended while reading body: {exc}", 502)
    # No framing headers: RFC 9112 says the message ends at connection close.
    return await _read_body_limited(reader, timeout, max_bytes, UpstreamError, 504, 502, "upstream")


def response_has_body(method: str, status: int) -> bool:
    return method.upper() != "HEAD" and status not in (204, 205, 304) and not 100 <= status < 200
