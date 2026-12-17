# Changelog

All notable changes to ProxyLoom are documented in this file.
The project follows [Semantic Versioning](https://semver.org/).

## [2.1.0] - 2026-12-17

### Added

- Embedded **official SunnyNet Full SDK v1.5.2** (released 2026-12-02, engine banner `V2026-12-02`) as an optional second backend. The Windows x64 Full native library and official Python wrapper are vendored under `src/SunnyNet/` with the upstream MIT license and provenance notes.
- 14 new shared tools (25 total): `sunny_start/list/stop`, `sunny_events_list/event_get/events_wait/events_clear/events_export`, `sunny_script_set`, `sunny_event_release`, `sunny_object_create/release`, `sunny_call`, `sunny_catalog`.
- All public SunnyNet event categories: HTTP request/response/error, WebSocket and WSS connection_success/send/receive/close with text/binary/close/ping/pong/invalid message types, TCP about/ok/send/receive/close, UDP send/receive/closed, and Full script log/code events. Events are queryable, waitable, filterable, clearable, exportable as JSON/NDJSON, and journaled per session as `sunny_events.ndjson`.
- Live callback holds: `hold_protocols` pauses HTTP/WS/WSS/TCP/UDP callbacks (up to `hold_timeout_ms`); `sunny_events_wait` returns held events and `sunny_call target=event` can perform official request/response/event mutations before `sunny_event_release`. Verified end-to-end for HTTP request header/body rewrite, response status/header/body rewrite, release, and timeout continuation.
- Full official Python SDK parity bridge: `sunny_catalog` mirrors all 186 public methods across the 10 official classes and all 18 public module functions; `sunny_call` covers session, event (event/request/response), tools modules (`tcp_tools`, `udp_tools`, `websocket_tools`, `tools`), and auxiliary objects created by `sunny_object_create` (`CertManager`, `SunnyHTTPClient`, `Queue`). Supports raw byte tags (`$bytes_text`, `$bytes_base64`) and `$object_id` tags.
- Full script engine controls: Full binary reports script support; `sunny_script_set` wraps `set_script_code`/optional `set_script_page`; script log/code/set events are recorded and exposed.
- Full control options at `sunny_start`: explicit certificate installation, system proxy, JA3 randomization, process names/PIDs/all, Proxifier/NFAPI/TUN driver modes, upstream proxy, DNS override, outbound IP, must-TCP, disable TCP/UDP, holds, limits. Driver/system changes are opt-in and fail clearly when privileges are missing.
- Added `Workspace` Sunny methods, one-shot CLI command group `sunny` (`start/list/stop`, `events list/get/wait/clear/export`, `script set`, `release`, `object create/release`, `call`, `catalog`), and MCP/HTTP exposure automatically through the shared tool layer.
- Added a **zero-dependency Node.js SDK** under `sdk/nodejs/` for Node 18+: async `Workspace`/`ServiceClient`, ESM + CommonJS entry points, complete `index.d.ts` declarations, environment/.env/state-directory discovery, the same `ToolError` semantics, and methods for proxy sessions, flows/replay/export, Sunny sessions/events/script/holds/auxiliary objects and `callSunny` full bridge (automatic `Buffer`/`Uint8Array`/`ArrayBuffer` to `$bytes_base64` tagging). Added `docs/nodejs.md`, `sdk/nodejs/README.md`, and a live-service Node integration test (`tests/test_node_sdk.py` + `workspace.test.mjs`); CI installs Node 20 via `actions/setup-node@v4`.
- Native integration tests cover HTTP capture/filter/export/clear, held rewrite and timeout, WS and WSS frame events, TCP all-event capture + active send via `tcp_tools`, script controls/events, generic tools/objects, CLI workflow, and full API catalog counts.

### Compatibility and notes

- The pure-Python HTTP/HTTPS engine, existing 11 tools, Flow wire format, legacy `Proxy`/`ProxyClient`, and v2 architecture remain unchanged and continue to work without loading SunnyNet.
- `SunnyNet` is imported lazily on the first Sunny tool call; `sunny_start` creates an independent native engine session. A pure-Python session and SunnyNet session can run simultaneously on different ports.
- v1.5.2 Python archive's Full DLL is SHA-256 `C3F5FEB36271FEE2E9DF4B5CBCEA6F591CA946DC03D36B907DE030B113009095`. Compatibility-only vendor patches: package-relative native loader with `ImportError`, `Response.get_all_header()` using `GetResponseAllHeader`, and `SunnyHTTPClient.get_error()` fallback when the missing `HTTPClientGetErr` export is called. See `src/SunnyNet/PROXYLOOM_VENDOR.md`.
- Bundled native runtime is Windows x64 in this release. The official Full SDK archive also ships Windows x86, Linux x64/x86/arm/arm64 and Android binaries; other platform bindings are not validated here. On non-Windows platforms native Sunny tests skip and the pure-Python core remains usable.
- Native UDP callback mapping is covered by tests, but end-to-end UDP/driver/TUN/process capture requires an administrator-installed SunnyNet driver/TUN and was not runnable in the non-elevated build environment.
- SunnyNet Full is an interception engine: certificate installation, system proxy changes, drivers, and script execution are powerful and privileged; use only on authorized systems. All tool calls still go through the authenticated loopback service.
- MCP/CLI/HTTP tools are now 25; documentation and tests updated. Generic Sunny calls return JSON-safe bytes tags and pointer integers; script callbacks are recorded as `protocol=script`.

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
