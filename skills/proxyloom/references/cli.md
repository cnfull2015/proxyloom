# ProxyLoom CLI reference (v2.0)

ProxyLoom uses a **long-running local service + stateless one-shot CLI**:

```text
proxyloom serve                     # long-lived: proxy sessions + local tool HTTP API (127.0.0.1:18788)
proxyloom mcp                       # long-lived stdio adapter for MCP hosts; forwards tool calls to serve
proxyloom <command> [options]       # one-shot: reads config, sends request(s) to serve, prints result, exits
```

Every one-shot command can be called repeatedly from a shell/Agent; it holds no session state and never needs a TTY. The service owns proxies, flows, journals, and the HTTPS CA.

`start`, `status`, and `stop` are optional convenience commands for a local detached service. `run` is the legacy v1 foreground daemon.

## Configuration discovery

CLI, MCP, and SDK resolve connection settings in this order:

1. explicit option/argument (`--home`, `--api-url`, `--env-file`; SDK constructor args)
2. process environment
3. `.env` in the current directory (or the file given by `--env-file` / `PROXYLOOM_ENV_FILE`)
4. `<home>/service.json` and `<home>/token` written by `proxyloom serve`
5. defaults: `PROXYLOOM_API_URL=http://127.0.0.1:18788`, `PROXYLOOM_HOME=~/.proxyloom`

Variables: `PROXYLOOM_API_URL`, `PROXYLOOM_TOKEN`, `PROXYLOOM_HOME`. `.env` supports `KEY=VALUE`, optional `export `, quotes, and `#` comments. Do not commit `.env` or print its token.

Common CLI options accepted before or after a command: `--home DIR`, `--json`, `--api-url URL`, `--env-file FILE`. The token is intentionally **not** a CLI flag; use env/.env or service state.

## Long-running service

```bash
proxyloom serve                                   # default proxy http://127.0.0.1:8080, API http://127.0.0.1:18788
proxyloom serve --api-port 0 --proxy-port 0       # ephemeral ports, printed/written to service.json
proxyloom serve --https --upstream-ca corp-ca.pem
proxyloom serve --no-default-proxy                # API only; start sessions via 'proxy start'
```

`serve` options: `--api-port` (default 18788), `--proxy-host` (127.0.0.1), `--proxy-port` (8080), `--https`, `--upstream-ca PATH`, `--insecure-upstream`, `--max-body-bytes`, `--max-message-bytes`, `--max-flows`, `--timeout`, `--log-level`, `--no-default-proxy`. `--json` prints one `service_started` JSON line and then stays running.

The API is always bound to `127.0.0.1`. A token is selected from explicit/internal settings, `PROXYLOOM_TOKEN` (process env or `.env`), an existing `<home>/token`, or a newly generated random token; it is persisted to `<home>/token` (0600). `<home>/service.json` stores `api_url`, `api_port`, `pid`, `home`, `token`, `default_session_id`, etc. (0600).

`serve` also writes `<home>/proxyloom-service.log` when launched by `start`.

### Detached convenience

```bash
proxyloom --home .proxyloom-dev --json start --api-port 0 --proxy-port 0 --wait 20
proxyloom --home .proxyloom-dev --json status
proxyloom --home .proxyloom-dev stop
```

`start` spawns `proxyloom serve` detached, waits for readiness, and returns the status JSON. It accepts the same serve options plus `--wait SECONDS` (default 15). Starting a second service on a live state directory fails with `already_running`.

`status` does one health/status check: exit `0` running (JSON contains `running`, `pid`, `api`, `sessions`, `active_session_id`, ...); exit `3` with `{"running":false,...}` when unreachable/unconfigured for this home. `stop` is idempotent: `{"stopped":true}` or `{"stopped":false,"reason":"not_running"}`.

## Tool HTTP API used by CLI/MCP/SDK

- `GET /health` (unauthenticated) → service identity/version.
- `GET /v1/status` (Bearer) → same payload as `status --json`.
- `GET /v1/tools` (Bearer) → `{"tools":[MCP-compatible tool definitions]}`.
- `POST /v1/tools/<name>` (Bearer, JSON arguments) → `{"ok":true,"tool":name,"result":...}` or HTTP-200 `{"ok":false,"tool":name,"error":{"code","message","details"?}}` for domain/tool errors. Bad JSON/auth/route use normal HTTP errors.
- `POST /v1/shutdown` (Bearer) → stops the service.

Every `flows`/`proxy`/`ca`/`tools call` CLI command maps to exactly one tool POST. `flows wait` may block on the service for its timeout; other requests are handled concurrently.

## Proxy sessions (one-shot)

```bash
proxyloom --json proxy list [SESSION_ID]
proxyloom --json proxy start [--host 127.0.0.1] [--port 0] [--https] [--upstream-ca FILE] [--insecure-upstream] [--max-body-bytes N] [--max-message-bytes N] [--max-flows N] [--timeout SECONDS]
proxyloom --json proxy stop [SESSION_ID]
```

- `proxy start` calls tool `proxy_start`; default port `0` picks a free loopback port. Returns `{"session": {...}}`: `session_id` (`ps_...`), `active`, `host`, `port`, `proxy_url`, `https`, `ca_cert`, `ca_fingerprint_sha256`, `journal_path`, `created_at`, `stats`, `settings`.
- `proxy list` returns `{"sessions":[...], "active_session_id":...}`. Without an id it lists all; with an id it returns that session only.
- `proxy stop` returns `{"session": final info with active=false}`. The NDJSON `journal_path` remains on disk. Omit the id to stop the active (most recently started) session.
- If the active session is stopped, the most recently started remaining session becomes active. Start extra sessions for separate clients/tasks.

## Flows

### `flows list`

```bash
proxyloom --json flows list [--session ID | -r FILE] [--kind http|tunnel] [--method POST] [--host '*.example.test'] [--status 404] [--path /api/] [--search secret] [--replay-of f_000001] [--limit 20]
```

Returns a JSON array of summaries, newest first: `id`, `kind`, `started_at`, `duration_ms`, `method`, `url`, `path`, `status` (integer or null), `error`, `mitm`, `replay_of`, `source`, `request_body_size`, `response_body_size`. Default limit 20, maximum 5000. `--session` selects a live session; `-r/--read-flows` selects a ProxyLoom JSON or NDJSON capture file; if neither is given the active live session is used. They are mutually exclusive.

Filters: `--kind`, `--method` (case-insensitive), `--host` (case-insensitive exact or shell wildcard), `--status` (exact code), `--path` (case-insensitive substring of path+query), `--search` (case-insensitive substring in URL, headers, decoded bodies, error), `--replay-of` (original id).

Human output is a table.

### `flows get ID`

```bash
proxyloom --json flows get [--session ID | -r FILE] f_000001
```

Returns one complete Flow. Key fields: top-level `id`, `kind`, `started_at` (UTC ISO-8601), `duration_ms`, `method`, `url`, `scheme`, `host`, `port`, `path`, `status` (null on proxy failure), `error`, `mitm`, `source` (`proxy`/`replay`), `replay_of`, `rule`.

HTTP Flow `request` and `response`: `headers` (lower-case keys; duplicates joined), `body_size` (original), `body_base64` (stored raw wire bytes, up to `max_body_bytes`), `body_truncated`, `body_text` (decoded gzip/deflate-aware view; empty for binary/unknown coding), optional `body_json` (complete parseable JSON only). `response` is `null` when no upstream response was received — `status` is then also `null` and `error` explains the proxy-side failure.

Tunnel Flow: no request/response; has `bytes_client_to_server` and `bytes_server_to_client`.

Human output pretty-prints headers and bodies up to 8000 characters.

### `flows wait`

```bash
proxyloom --json flows wait [--session ID] [--after-id f_000001] [--timeout 10] [filters...]
```

One blocking HTTP request to the service. Returns the newest matching complete Flow. `--after-id` ignores flows with id numerically at or before it; use the newest known id (or `f_000000`) to wait only for new traffic. On timeout: stderr `{"error":{"code":"timeout","message":"..."}}`, empty stdout, exit `124`. Live sessions only (no `-r`). Top-level `proxyloom wait` is an alias.

### `flows replay ID`

```bash
proxyloom --json flows replay [--session ID | -r FILE] f_000002 \
  [--header "X-Debug: agent"] [--remove-header Cookie] \
  [--body '{"probe":true}' | --body-file payload.bin | --body-base64 ...] [--timeout 10]
```

Replays directly upstream (not back through the proxy) and returns the new full Flow with a new id, `source: "replay"`, `replay_of: original_id`; the original is untouched. `--header` adds/replaces case-insensitively; `--remove-header` removes. Body override choices are mutually exclusive. Truncated original request bodies require an override. Tunnels cannot be replayed. Upstream failure still returns a new Flow with `status: null` and `error`; CLI exits 0 because the replay occurred, so inspect `error`/`status`.

Source rules: without `-r`, the original is loaded from the active/target session and the new Flow is recorded in that live session. With `-r FILE` and no `--session`, an ephemeral engine performs the replay (not added to live sessions). With both `-r FILE` and `--session ID`, the original comes from the file and the new Flow is recorded in that live session. Top-level `proxyloom replay` is an alias.

### `flows clear`

```bash
proxyloom --json flows clear [--session ID]
```

Clears a live session's memory and truncates its journal. Returns `{"cleared":N,"session_id":"..."}`. Flow ids keep increasing. Offline files cannot be cleared.

### `flows export [FILE]`

```bash
proxyloom --json flows export [--session ID | -r FILE] [capture.har] [--format json|ndjson|har] [--limit 5000] [filters...]
```

- `json`: `{"service":"proxyloom","flows":[full Flows]}` (default).
- `ndjson`: one full Flow JSON per line — usable with `-r`.
- `har`: HAR 1.2; HTTP flows only (tunnels/errors without a response are not entries; binary responses use `content.encoding="base64"`).
- Filters (`--kind`, `--method`, `--host`, `--status`, `--path`, `--search`, `--replay-of`) apply before `--limit` (1..5000, default 5000).
- Omit `FILE` or use `-` to write serialized content to stdout (do not combine with `--json` for stdout parsing). With a file and `--json`, prints `{"path","format","flows","source"}`; human mode prints a one-line summary.
- Export is readable by `-r` only for `json` and `ndjson`. HAR is export-only.

## CA

```bash
proxyloom --json ca show
proxyloom --json ca init
```

These are one-shot tool calls (`ca_show`, `ca_init`) to the running service. `ca_show` returns `exists`, `cert_path`, `key_path`, `directory`, `fingerprint_sha256`. `ca_init` creates the local CA if missing (requires `cryptography`; error code `unavailable` otherwise). `serve --https`/`proxy start --https` initialize it automatically. ProxyLoom never installs it into the system trust store.

## SunnyNet Full backend

All Sunny operations are one-shot tool calls to `serve`; the native Full session and events live in the service. The bundled runtime is Windows x64 (official SunnyNet Full v1.5.2); on other platforms `sunny start` returns `sunny_unavailable` and the pure-Python commands keep working. Full parameters/events/security boundaries: [sunny.md](sunny.md).

```bash
proxyloom --json sunny start [--port 0] [--install-cert] [--set-ie-proxy] [--random-ja3]
   [--process-name chrome.exe ...] [--process-pid 123 ...] [--all-process] [--driver-mode 0|1|2]
   [--script CODE | --script-file FILE] [--proxy-url URL] [--proxy-timeout 30]
   [--dns-server IP] [--out-router-ip IP] [--must-tcp|--no-must-tcp] [--disable-tcp] [--disable-udp]
   [--hold http,websocket,wss,tcp,udp ...] [--hold-timeout-ms 5000] [--max-events 5000] [--max-body-bytes 1048576]
proxyloom --json sunny list [SESSION]
proxyloom --json sunny stop [SESSION]
proxyloom --json sunny events list [--session ID] [--protocol http|websocket|wss|tcp|udp|script]
   [--event-type request|response|send|receive|...] [--url SUBSTR] [--method M] [--pid N] [--message-type text|binary|...]
   [--search TEXT] [--after-id se_000001] [--limit 50] [--full]
proxyloom --json sunny events get [--session ID] EVENT_ID
proxyloom --json sunny events wait [--session ID] [--after-id se_000000] [filters] [--timeout 10]
proxyloom --json sunny events clear [--session ID]
proxyloom --json sunny events export [FILE] [--format json|ndjson] [--limit 5000] [filters]
proxyloom --json sunny script set [--session ID] (--code CODE | --code-file FILE) [--page PAGE]
proxyloom --json sunny release EVENT_ID [--session ID]
proxyloom --json sunny object create [--session ID] --kind cert_manager|http_client|queue [--identifier QUEUE_ID]
proxyloom --json sunny object release [--session ID] OBJECT_ID
proxyloom --json sunny call [--session ID] --target session|event|object|tcp_tools|udp_tools|websocket_tools|tools \
   --method METHOD [--args '[...]' | --args-file FILE] [--event-id ID --object event|request|response] [--object-id ID]
proxyloom --json sunny catalog [--session ID]
```

- `sunny start` returns `{"session": {...}}` with `session_id` (`ss_...`), `proxy_url`, `sdk_version` (`1.5.2`), `engine_version` (`2026-12-02`), `script_supported`, `journal_path`, `options`, `events` stats. Options `--install-cert`, `--set-ie-proxy`, process/driver capture are privileged explicit opt-ins; failures return clear error codes (`sunny_cert_failed`, `sunny_driver_failed`, `sunny_unavailable`, ...).
- `sunny events wait` returns the full event (also on timeout, exit 124 per common timeout rule). `--after-id` excludes older events. Held events are visible while paused.
- `sunny events export` with no file or `-` writes JSON/NDJSON to stdout. JSON envelope has `sdk_version`, `session_id`, `events`; NDJSON is one complete event per line. No HAR/offline Sunny import.
- `sunny call --args` is a JSON array of positional arguments. Tag bytes as `{"$bytes_text":"..."}` or `{"$bytes_base64":"..."}` and SDK objects as `{"$object_id":"so_..."}`. Use `sunny catalog --json` for all method names/signatures. `target=event` requires `--event-id`; `target=object` requires `--object-id`.
- Holds: start with `--hold http` (repeatable/comma-separated), wait for a held event, mutate via `sunny call --target event`, then `sunny release EVENT_ID`. If timeout expires, traffic continues and event has `hold_expired=true`.
- `sunny events` covers `se_` events (all protocols); it does not read `flows_*` Flow files/HAR. `sunny events` and `sunny list` accept `--session ID`; without it the active Sunny session is used.

## MCP adapter

```bash
proxyloom [--home DIR] [--api-url URL] [--env-file FILE] mcp [--log-level WARNING]
```

Speaks newline-delimited JSON-RPC 2.0 MCP on stdin/stdout. stdout is reserved for protocol messages; logs go to stderr. It forwards each `tools/call` to the local service via one authenticated HTTP request; tool lists/schemas are static so `initialize`, `tools/list`, and `ping` work even if the service is temporarily down. Stop/start the MCP adapter freely without losing service state. Supported legacy MCP revisions: `2025-11-25` and `2025-06-18` (other requested versions negotiate to `2025-11-25`).

## Tools and generic tool calls

```bash
proxyloom --json tools list
proxyloom --json tools call proxy_start --args '{"port":0}'
proxyloom --json tools call proxy_start --args-file start.json
```

`tools list` returns the 25 MCP-compatible tool definitions (name, title, description, inputSchema, annotations). `tools call` validates the JSON object locally and invokes exactly that tool via one POST. The same names are used by MCP, CLI, SDK `Workspace.call_tool`, and the HTTP API.

Tool list: `proxy_start`, `proxy_list`, `proxy_stop`, `flows_list`, `flows_get`, `flows_wait`, `flows_replay`, `flows_clear`, `flows_export`, `ca_show`, `ca_init`.

## Exit codes and errors

| Code | Meaning |
| --- | --- |
| `0` | Success |
| `1` | Runtime, configuration, authentication, service, or tool error |
| `2` | CLI usage error (argparse, invalid limit/timeout, malformed JSON arguments) |
| `3` | `status` when no service is running/unconfigured |
| `124` | `flows wait` / `wait` timeout |
| `130` | Interrupted |

With `--json`, errors are one JSON object on stderr: `{"error":{"code":"...","message":"...","details":...}}`. Common codes: `service_unavailable` (start `proxyloom serve`), `service_not_configured`, `unauthorized`, `invalid_arguments`, `unknown_tool`, `no_active_session`, `session_not_found`, `flow_not_found`, `source_conflict`, `file_not_found`, `invalid_capture_file`, `replay_failed`, `timeout`, `already_running`, `start_failed`, `stop_failed`.

## Legacy v1 compatibility

- Python `Proxy` and `ProxyClient` classes remain available and talk to the v1 control API of `proxyloom run` (legacy foreground daemon; state file `server.json`). They are not the primary v2 API.
- The `run` command still accepts v1 daemon flags (`--control-port`, etc.).
- Old CLI logs/state from `server.json` are not read by the v2 service; use `service.json`/`token` or env/.env. The old tag `v1.0.0` remains published.
