"""Small, dependency-free helpers shared by the SDK, proxy, and CLI."""

from __future__ import annotations

import base64
import json
import os
import re
import secrets
import tempfile
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

MAX_DECODED_TEXT_BYTES = 4 * 1024 * 1024

HOP_BY_HOP_HEADERS = frozenset(
    {
        "connection",
        "proxy-connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)

TEXTUAL_CONTENT_TYPES = (
    "text/",
    "application/json",
    "application/xml",
    "application/javascript",
    "application/ecmascript",
    "application/x-www-form-urlencoded",
    "application/graphql",
    "application/yaml",
    "application/x-yaml",
    "application/csv",
    "application/x-ndjson",
    "application/problem+json",
    "application/ld+json",
)

_TOKEN_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso_time(value: Optional[datetime] = None) -> str:
    value = value or utc_now()
    return value.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def new_token() -> str:
    return secrets.token_urlsafe(32)


def is_header_name(value: str) -> bool:
    return bool(_TOKEN_RE.match(value))


def normalize_headers(pairs: Iterable[tuple[str, str]]) -> dict[str, str]:
    """Collapse header pairs into a lower-case mapping.

    Repeated headers are joined with a comma (RFC 9110 semantics). Cookies use
    ``"; "`` and Set-Cookie uses a newline so values remain separable.
    """
    result: dict[str, str] = {}
    for name, value in pairs:
        key = name.lower()
        if key in result:
            if key == "set-cookie":
                separator = "\n"
            elif key == "cookie":
                separator = "; "
            else:
                separator = ", "
            result[key] = result[key] + separator + value
        else:
            result[key] = value
    return result


def headers_to_pairs(headers: Mapping[str, Any]) -> list[tuple[str, str]]:
    """Convert a normalized or user-supplied header mapping back to pairs."""
    pairs: list[tuple[str, str]] = []
    for name, raw_value in headers.items():
        if raw_value is None:
            continue
        value = str(raw_value)
        if str(name).lower() == "set-cookie":
            parts = value.split("\n")
        else:
            parts = [value]
        for part in parts:
            pairs.append((str(name).strip(), part.strip()))
    return pairs


def merge_headers(
    base: Mapping[str, str], overrides: Optional[Mapping[str, Optional[str]]]
) -> dict[str, str]:
    """Case-insensitively merge header overrides. A ``None`` value removes a key."""
    merged = {name.lower(): value for name, value in base.items()}
    if overrides:
        for name, value in overrides.items():
            key = str(name).strip().lower()
            if not is_header_name(key):
                raise ValueError(f"invalid header name: {name!r}")
            if value is None:
                merged.pop(key, None)
            else:
                merged[key] = str(value)
    return merged


def connection_tokens(headers: Mapping[str, str]) -> set[str]:
    raw = headers.get("connection", "")
    return {token.strip().lower() for token in raw.split(",") if token.strip()}


def _inflate_limited(data: bytes, wbits: int, limit: int) -> Optional[bytes]:
    try:
        decompressor = zlib.decompressobj(wbits)
        result = decompressor.decompress(data, limit + 1)
        if len(result) > limit or decompressor.unconsumed_tail:
            return None
        result += decompressor.flush(limit + 1 - len(result))
        if len(result) > limit:
            return None
        return result
    except zlib.error:
        return None


def decode_transfer_body(raw: bytes, headers: Mapping[str, str]) -> bytes:
    """Decode gzip/deflate transfer encoding; return the original bytes otherwise."""
    encoding = headers.get("content-encoding", "").strip().lower()
    if not raw or encoding in ("", "identity"):
        return raw
    if encoding in ("gzip", "x-gzip"):
        decoded = _inflate_limited(raw, 16 + zlib.MAX_WBITS, MAX_DECODED_TEXT_BYTES)
        return decoded if decoded is not None else raw
    if encoding == "deflate":
        decoded = _inflate_limited(raw, zlib.MAX_WBITS, MAX_DECODED_TEXT_BYTES)
        if decoded is None:
            decoded = _inflate_limited(raw, -zlib.MAX_WBITS, MAX_DECODED_TEXT_BYTES)
        return decoded if decoded is not None else raw
    return raw


def _is_textual_content_type(content_type: str) -> Optional[bool]:
    media_type = content_type.split(";", 1)[0].strip().lower()
    if not media_type:
        return None
    if media_type.startswith("text/") or media_type.endswith("+json") or media_type.endswith("+xml"):
        return True
    if any(media_type == candidate or media_type.startswith(candidate + ";") for candidate in TEXTUAL_CONTENT_TYPES):
        return True
    return False


def _decode_text(raw: bytes, content_type: str) -> Optional[str]:
    if not raw:
        return ""
    charset = "utf-8"
    for part in content_type.split(";")[1:]:
        part = part.strip()
        if part.lower().startswith("charset="):
            charset = part.split("=", 1)[1].strip().strip('"\'') or "utf-8"
            break
    textual = _is_textual_content_type(content_type)
    try:
        text = raw.decode(charset, errors="strict")
    except (LookupError, UnicodeDecodeError):
        if textual is True:
            try:
                text = raw.decode(charset, errors="replace")
            except LookupError:
                text = raw.decode("utf-8", errors="replace")
        else:
            try:
                text = raw.decode("utf-8", errors="strict")
            except UnicodeDecodeError:
                return None
    if textual is False and _CONTROL_RE.search(text):
        return None
    if _CONTROL_RE.search(text):
        return None
    return text


def decode_wire_body(raw: bytes, headers: Mapping[str, str], truncated: bool = False) -> str:
    """Return decoded text for inspection, or an empty string for binary data.

    ``raw`` is the captured wire bytes (possibly content-encoded). The original
    bytes are always preserved separately as base64 in the wire model.
    """
    if not raw:
        return ""
    if truncated:
        if headers.get("content-encoding"):
            return ""
        return _decode_text(raw, headers.get("content-type", "")) or ""
    decoded = decode_transfer_body(raw, headers)
    if decoded is raw and headers.get("content-encoding", "").strip().lower() not in ("", "identity"):
        # Unknown or unsupported content coding: do not misrepresent compressed bytes.
        return ""
    return _decode_text(decoded, headers.get("content-type", "")) or ""


def try_json(text: str) -> Any:
    if not text:
        return None
    stripped = text.lstrip()
    if not stripped or stripped[0] not in "[{\"-0123456789tfn":
        return None
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        return None


def body_to_wire(
    raw: bytes,
    headers: Mapping[str, str],
    total_size: int,
    truncated: bool,
) -> dict[str, Any]:
    text = decode_wire_body(raw, headers, truncated=truncated)
    view: dict[str, Any] = {
        "headers": {key.lower(): value for key, value in headers.items()},
        "body_base64": base64.b64encode(raw).decode("ascii"),
        "body_size": total_size,
        "body_truncated": truncated,
        "body_text": text,
    }
    parsed = try_json(text) if not truncated else None
    if parsed is not None:
        view["body_json"] = parsed
    return view


def atomic_write_json(path: Path, data: Any, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(temp_path, path)
        try:
            os.chmod(path, mode)
        except OSError:
            pass
    finally:
        try:
            temp_path.unlink()
        except FileNotFoundError:
            pass


def read_json_file(path: Path) -> Optional[Any]:
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except (FileNotFoundError, ValueError, OSError):
        return None


def format_size(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KiB"
    return f"{size / (1024 * 1024):.2f} MiB"


def json_dumps(data: Any, *, pretty: bool = True) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2 if pretty else None)
