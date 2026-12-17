# Changelog

All notable changes to ProxyLoom are documented in this file.
The project follows [Semantic Versioning](https://semver.org/).

## [1.0.0] - 2026-12-17

### Added

- Zero-dependency Python 3.11+ core and `proxyloom` console entry point.
- HTTP/1.0 and HTTP/1.1 forward proxy with bounded request/response buffering,
  Content-Length, chunked, and connection-close framing, gzip/deflate inspection,
  and original wire-body preservation as base64.
- Opaque HTTPS CONNECT relay with byte counters and metadata-only `tunnel` flows.
- Opt-in HTTPS interception (`--https`) using a local CA and cached per-host leaf
  certificates (`cryptography` optional extra), with upstream TLS verification on
  by default and `--upstream-ca` / `--insecure-upstream` controls.
- Flow model, bounded in-memory store, timestamped UTC `started_at`, `duration_ms`,
  replay lineage, error flows, and session NDJSON journal.
- Local HTTP JSON control API with bearer-token authentication and constant-time
  token comparison: `/health`, `/status`, `/flows`, `/flows/{id}`, `/replay`, `/shutdown`.
- Machine-readable CLI (`--json`): `run`, `start`, `status`, `stop`, `flows list|get|clear|export`,
  `wait`, `replay`, `ca show|init`, `version`; deterministic exit codes.
- Python SDK: managed `Proxy` context manager, `ProxyClient`, typed `Flow`,
  polling wait with `after_id`, header/body replay overrides, JSON/NDJSON/HAR export.
- Replay of HTTP requests directly upstream; original flow remains unchanged and
  a new `replay_of`-linked flow is recorded. Truncated request bodies require an override.
- HAR 1.2 export for HTTP flows, including base64 content for binary responses.
- Portable Agent Skill package under `skills/proxyloom/` with self-contained CLI,
  SDK, and workflow references; agent integration guide for Codex, WorkBuddy,
  DeepSeek Harness, and generic clients.
- Documentation: Chinese/English READMEs, architecture, CLI, SDK, control API,
  HTTPS/MITM, agent integration, security policy, releasing guide, and runnable
  local quickstart example.
- Unit and integration test suite (48 tests on Windows): local synthetic HTTP/TLS
  upstreams, daemon lifecycle, auth, CLI/SDK, CONNECT, HTTPS MITM, replay, export.
- GitHub Actions CI matrix for Ubuntu and Windows on Python 3.11, 3.12, and 3.13;
  prebuilt wheel and sdist attached to the GitHub release.

### Known limitations

- No HTTP/2, HTTP/3, WebSocket/Upgrade capture, SOCKS, transparent capture, UDP,
  or process-targeted capture.
- Requests/responses are buffered; default stored body is 1 MiB per direction with
  a 16 MiB maximum buffered message (both configurable).
- Brotli text decoding is unavailable (raw bytes are preserved and forwarded).
- Flow API results reflect the bounded in-memory window; daemon restart begins a
  new session and overwrites the session journal.
