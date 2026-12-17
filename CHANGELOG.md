# Changelog

All notable changes to ProxyLoom are documented in this file.
The project follows [Semantic Versioning](https://semver.org/).

## [2.0.0] - 2026-12-17

### Changed — architecture

- Reorganized around **one long-running local service and thin clients**:
  - `proxyloom serve` now owns proxy sessions, flows, journals, the HTTPS CA, and the new loopback Tool HTTP API (default `127.0.0.1:18788`).
  - Added a transport-agnostic **common tool layer** (`OperationService` + `tool_specs.py`) with 11 schema-validated tools shared by MCP, CLI, HTTP API, and SDK.
  - Added an **MCP stdio server** (`proxyloom mcp`) implemented with no third-party dependencies. It supports MCP `2025-11-25` and `2025-06-18`, forwards each tool call to the local service via one authenticated HTTP request, runs tool calls concurrently, and keeps `initialize`/`ping`/`tools/list` available while the service is down.
  - Reworked the CLI into **stateless one-shot commands** for operations: each invocation reads env/.env/`service.json`, performs one request against the local service, prints JSON/readable output, and exits. Added configuration discovery via `PROXYLOOM_API_URL`, `PROXYLOOM_TOKEN`, `PROXYLOOM_HOME`, `.env`, and `--env-file`.
  - Added `proxy start/list/stop`, `tools list/call`, `flows wait`, and `-r/--read-flows` offline support for `flows list/get/export/replay` (`flows replay -r` with no session uses an ephemeral engine).
  - Added the **`Workspace` Python SDK**, a thin wrapper over `ServiceClient` for the v2 tool API; added `ServiceClient`, `ClientConfig`, `resolve_client_config`, `MCPServer`, and `ToolError` exports.
  - Rewrote the portable Agent Skill and references for MCP + one-shot CLI + Workspace workflows.

### Added

- Tool HTTP API: `GET /health`, `GET /v1/status`, `GET /v1/tools`, `POST /v1/tools/{name}`, `POST /v1/shutdown` with Bearer auth and consistent `{ok,result}`/`{ok,error}` envelopes.
- Service lifecycle helpers: detached `proxyloom start` waits for readiness; `status` exits 3 when stopped; `stop` is idempotent; `service.json` and persisted `token` (0600) are written under `<home>`.
- Embedded `ProxySession` running the existing proxy engine on a dedicated asyncio thread; shared CA under `<home>/ca/` and per-session journals under `<home>/sessions/<session_id>/`.
- Active-session selection, multiple concurrent sessions, per-session clear/export, journal preservation after stop.
- Unified `filter_flows` helper used by live sessions, tool service, and offline files.
- Offline capture loader supporting single Flow JSON, `{"flows":[...]}` exports, NDJSON, empty files, and BOM-marked UTF-8; HAR is export-only and rejected as input with `invalid_capture_file`.
- Tool schema validator (object/string/integer/number/boolean/nullable/enum/min/max/additionalProperties) and MCP-style annotations.
- New tests: tool contract/validation, OperationService online/offline/replay/export, one-shot CLI lifecycle/commands/dotenv, MCP protocol/stdio/concurrency, Workspace SDK, and direct Tool HTTP API auth/envelope tests. Total 62 tests in the local suite.
- Documentation: `docs/mcp.md`, rewritten architecture/control-api/CLI/SDK/agent-integration/HTTPS/security/contributing/release docs, Chinese/English READMEs, updated quickstart example.
- Default Tool API port is `18788` to avoid collision with other common local services on `8788`; proxy default remains `8080`.
- Version requirement is now Python 3.11+ (HTTPS interception uses `StreamWriter.start_tls`, available from 3.11).

### Compatibility

- Preserved the v1 `Proxy` and `ProxyClient` Python SDK classes, legacy `ProxyServer`/control REST API, and `proxyloom run` daemon for existing v1 integrations (`server.json` state). They are not the primary v2 path; new applications should use `Workspace`/`ServiceClient` and `serve`.
- Preserved Flow wire format and existing CLI command names/aliases (`wait`, `replay`, `flows list/get/export/clear`, `ca show/init`) while changing `start/status/stop` to manage the v2 service.
- `v1.0.0` tag/release remains available unchanged.

### Security / behavior notes

- Tokens are never printed in CLI JSON output or logs and are not accepted as CLI flags; use env/.env/`service.json` or explicit SDK constructor args.
- Service API remains loopback-only (`127.0.0.1`), Bearer-token protected, and single-user; `output_path` writes require the service's permissions.
- HTTPS remains opt-in; ProxyLoom never installs its CA into system/browser trust stores. Upstream TLS verification remains on by default.

### Known limitations

- No HTTP/2, HTTP/3, WebSocket/Upgrade capture (returns 501), SOCKS, transparent capture, UDP, or process-targeted capture.
- Requests/responses are buffered; default stored body 1 MiB per direction and 16 MiB max buffered message; Brotli text decoding unavailable.
- MCP classic protocol revisions only (`2025-11-25`, `2025-06-18`); no resources/prompts/sampling or 2026-07-28 stateless core; stdio transport only.
- Flow API results reflect each session's bounded in-memory window; service restart begins fresh live sessions (journals remain on disk).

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
