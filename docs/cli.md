# ProxyLoom CLI reference

Invocation: `proxyloom` (installed) or `python -m proxyloom` (source checkout). `--version` prints the version.

## Global options

| Option | Meaning |
| --- | --- |
| `--home DIR` | State directory. Default: `PROXYLOOM_HOME`, else `~/.proxyloom`. May appear before or after the subcommand. |
| `--json` | Machine-readable JSON output. May appear before or after the subcommand. Errors are JSON on stderr. |

The control API token is generated per daemon and stored only in `<home>/server.json`. CLI JSON output never includes it.

## Starting and stopping

```bash
proxyloom --home .proxyloom-agent --json start --port 0 --control-port 0
proxyloom --home .proxyloom-agent --json status
proxyloom --home .proxyloom-agent stop
proxyloom --home .proxyloom-agent run          # foreground; Ctrl+C stops
```

`start` options: `--host` (default `127.0.0.1`), `--port` (default 8080; `0` = ephemeral), `--control-port` (default proxy port + 1; `0` = ephemeral), `--https`, `--upstream-ca PATH`, `--insecure-upstream`, `--max-body-bytes N` (default 1048576), `--max-message-bytes N` (default 16777216), `--max-flows N` (default 1000), `--timeout SECONDS` (default 30), `--log-level LEVEL`, `--wait SECONDS` (start readiness timeout, default 10).

`start --json` prints the public daemon state, including:

```json
{
  "pid": 1234,
  "proxy_url": "http://127.0.0.1:52341",
  "proxy_port": 52341,
  "control_url": "http://127.0.0.1:52342",
  "control_port": 52342,
  "home": "E:\\work\\task\\.proxyloom-agent",
  "https": false,
  "ca_cert": null
}
```

`status --json` while running adds `stats` (`captured_total`, `in_memory`, `dropped`, `cleared`, `by_kind`, `journal_path`), `settings`, `https`, and `uptime_ms`. While stopped it prints `{"running":false,"home":"..."}` and exits `3`.

`stop` is idempotent. Human output is a single line; `--json` gives `{"stopped":true,"pid":1234}` or `{"stopped":false,"reason":"not_running"}`.

## Flows

### `flows list`

```bash
proxyloom --home .proxyloom-agent --json flows list --method POST --host '*.example.test' --limit 20
```

Filters: `--kind http|tunnel`, `--method METHOD`, `--host PATTERN` (shell wildcard; exact when no wildcard), `--status CODE`, `--path SUBSTRING` (case-insensitive), `--search TEXT` (case-insensitive over URL, headers, and decoded text bodies), `--limit N` (1..5000, default 20). Results are newest first.

`--json` outputs a JSON array of summaries:

```json
[
  {
    "id": "f_000002",
    "kind": "http",
    "started_at": "2026-12-17T01:23:45.123Z",
    "duration_ms": 12.4,
    "method": "POST",
    "url": "http://127.0.0.1:9000/api/items",
    "path": "/api/items",
    "status": 200,
    "error": null,
    "mitm": false,
    "replay_of": null,
    "source": "proxy",
    "request_body_size": 15,
    "response_body_size": 8
  }
]
```

Summaries do not include bodies or headers. Use `flows get` for the complete Flow.

### `flows get ID`

`--json` prints one complete Flow object. Important fields:

- Top level: `id`, `kind` (`http` or `tunnel`), `started_at` (UTC ISO-8601), `duration_ms`, `method`, `url`, `scheme`, `host`, `port`, `path`, `status` (integer or `null`), `mitm`, `source` (`proxy` or `replay`), `replay_of`, `rule`, `error`.
- HTTP `request` and `response`: `headers` (lower-case keys; duplicates joined), `body_size` (actual bytes), `body_base64` (captured raw bytes, at most `max_body_bytes`), `body_truncated`, `body_text` (decoded view, `""` for binary/unknown compression), and `body_json` when complete and parseable. `response` is `null` when no upstream response was received.
- Tunnel only: `bytes_client_to_server`, `bytes_server_to_client`; no `request`/`response`.

A non-null `error` with `status: null` means the proxy could not complete the exchange.

### `flows clear`

Clears in-memory flows and truncates the current session's `flows.ndjson`. Flow ids keep increasing within the daemon's lifetime. `--json` gives `{"cleared":N}`.

### `flows export [FILE]`

```bash
proxyloom --home .proxyloom-agent flows export capture.har --format har
proxyloom --home .proxyloom-agent flows export --format ndjson --limit 100 > capture.ndjson
```

Formats: `json` (default; `{"service":"proxyloom","flows":[...]}`), `ndjson` (one full Flow per line), `har` (HAR 1.2; HTTP flows only). `--kind http|tunnel` and `--limit N` (default 5000) filter. Omit `FILE` or use `-` to write to stdout. With a file and `--json`, prints `{"path":"...","format":"har","flows":3}`. Do not mix stdout export data with `--json`.

## Waiting

```bash
proxyloom --home .proxyloom-agent --json wait --after-id f_000002 --method POST --path /api --timeout 10
```

Filters are the same as `flows list` without `--limit`: `--kind`, `--method`, `--host`, `--status`, `--path`, `--search`. `--after-id ID` ignores flows numerically at or before that id. On success prints one full Flow object and exits `0`. On timeout prints `{"error":{"code":"timeout","message":"..."}}` to stderr and exits `124`.

## Replay

```bash
proxyloom --home .proxyloom-agent --json replay f_000002 \
  --header "X-Debug: agent" --remove-header "Cookie" \
  --body '{"probe":true}' --timeout 10
```

- Replays the stored HTTP method, URL, headers, and complete request body **directly upstream**; it does not send the call through the proxy again.
- `--header "Name: value"` adds or replaces (case-insensitive) a request header; `--remove-header Name` removes one.
- Body override choices are mutually exclusive: `--body TEXT` (UTF-8), `--body-file PATH` (raw bytes), `--body-base64 BASE64`.
- `--timeout SECONDS` overrides the upstream timeout for this replay.
- `--json` prints the new full Flow. It has a new `id`, `source: "replay"`, and `replay_of: <original id>`. The original Flow is unchanged.
- If the original `request.body_truncated` is true, replay without a body override fails; provide one of the body overrides.
- Tunnels cannot be replayed. Upstream failure is recorded as a new Flow with `status: null` and `error`.

## Local CA

```bash
proxyloom --home .proxyloom-agent --json ca init
proxyloom --home .proxyloom-agent --json ca show
```

`ca init` creates `<home>/ca/ca.cert.pem`, `ca.key.pem`, `leaf.key.pem` and host certificates. Requires `cryptography` (`pip install "proxyloom[mitm]"`). `ca show` reports `exists`, `cert_path`, `key_path`, `directory`, `fingerprint_sha256` and does not require a running daemon. Starting with `--https` initializes the CA automatically if needed. ProxyLoom never installs the CA into an OS trust store.

## Exit codes and errors

| Code | Meaning |
| --- | --- |
| `0` | Success |
| `1` | Runtime/API error (not running, replay rejected, daemon failed to start, validation error from API) |
| `2` | Command-line usage error (also returned for invalid `--limit`/`--timeout` in some flow commands) |
| `3` | `status --json` (or human `status`) when no daemon is running |
| `124` | `wait` timed out |
| `130` | Interrupted foreground process |

With `--json`, runtime errors are a single JSON object on stderr: `{"error":{"code":"...","message":"..."}}`. `wait` timeout uses code `timeout`.
