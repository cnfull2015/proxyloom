# ProxyLoom workflows and troubleshooting (v2.1)

All commands below are one-shot unless marked long-running. They read connection settings from env/.env/`service.json`; `--home DIR` isolates state. On Windows PowerShell, put commands on one line or use backticks instead of backslashes.

## 1. Start the service and debug a local HTTP API

Terminal/service manager (long-running):

```bash
proxyloom --home .proxyloom-agent serve
# stderr: API http://127.0.0.1:18788, default proxy http://127.0.0.1:8080
```

For local automation you can instead start a detached service (`proxyloom --home .proxyloom-agent --json start --api-port 0 --proxy-port 0`). Read `api.url` and `sessions[0].proxy_url` from the JSON; remember to `stop` it later. Never launch a new service for every CLI call.

From any number of shells/Agents (each command is a new process, calls the local service, prints a result, exits):

```bash
curl --proxy http://127.0.0.1:8080 http://127.0.0.1:9000/api/items
proxyloom --home .proxyloom-agent --json flows list --method GET --path /api --limit 5
proxyloom --home .proxyloom-agent --json flows get f_000001
```

Inspect `status`, `response.body_truncated`, `response.body_json`, `error`. Summarize the method, URL, status, and relevant fields only; do not dump secrets or huge base64 payloads.

## 2. Wait for a specific new request

```bash
proxyloom --home .proxyloom-agent --json flows wait --after-id f_000001 --method POST --path /api --timeout 10
```

Start the waiter before (or in parallel with) sending the client request. Use the newest known flow id as `after-id` (or `f_000000` in a fresh session) to ignore existing flows. Exit `0` prints the complete Flow; exit `124` prints an error with code `timeout` to stderr. Because `flows wait` is handled in a worker on the service, other commands and MCP calls continue to work while it waits.

## 3. Multiple sessions and isolation

```bash
proxyloom --home .proxyloom-agent --json proxy start --port 0
# parse session.session_id / session.proxy_url
proxyloom --home .proxyloom-agent --json proxy list
proxyloom --home .proxyloom-agent --json flows list --session ps_xxxxxxxx
proxyloom --home .proxyloom-agent --json flows clear --session ps_xxxxxxxx
proxyloom --home .proxyloom-agent --json proxy stop ps_xxxxxxxx
```

The most recently started live session is active when `--session`/`session_id` is omitted. Stopping active falls back to the most recently started remaining session. Each session has its own journal under `<home>/sessions/<session_id>/flows.ndjson`; the shared HTTPS CA lives in `<home>/ca/`.

## 4. Capture and replay a POST hypothesis

1. Send a real request through the proxy and find its id.
2. Check `request.body_truncated`. If true, provide an explicit body override: `--body-file payload.bin` (raw bytes) or `--body '{"probe":true}'`.
3. Replay one change at a time:

```bash
proxyloom --home .proxyloom-agent --json flows replay f_000001 --header "X-Debug: agent"
proxyloom --home .proxyloom-agent --json flows replay f_000001 --body '{"probe":true}'
proxyloom --home .proxyloom-agent --json flows replay f_000001 --remove-header "Authorization"
```

Each replay records a new Flow whose `replay_of` is the original id; the original is unchanged. Replay sends directly upstream, not through the proxy. Check the returned Flow's `status` and `error`; upstream failure produces a new Flow with `status: null` and an error, and CLI exit 0 (the control operation succeeded). Keep replay volume modest; this is a debugging tool, not a load tester.

## 5. HTTPS interception

Ask the user before enabling `--https` and before modifying any system/browser trust store. Never install the CA silently.

1. Restart/start the service or an extra session with HTTPS enabled:
   ```bash
   proxyloom --home .proxyloom-agent stop
   proxyloom --home .proxyloom-agent --json start --api-port 0 --proxy-port 0 --https
   # or with a long-running service: proxyloom --home .proxyloom-agent --json proxy start --https --port 0
   ```
2. Read `proxy_url`, `ca_cert` from the session JSON, or run `proxyloom --home .proxyloom-agent --json ca show`.
3. Trust the CA only in the test client: `curl --cacert <ca_cert>` (not Windows built-in Schannel curl), Python `ssl.create_default_context(cafile=ca_cert)`, Node `NODE_EXTRA_CA_CERTS`. For a private upstream CA add `--upstream-ca <pem>` when starting the session/service. `--insecure-upstream` is only for controlled local testing.
4. `--https` attempts interception for every CONNECT; do not use it when clients connect through non-TLS CONNECT targets. Default (no `--https`) is an opaque byte-counted tunnel with no CA trust needed.
5. Stop the session/service you started, remove client trust, and protect `<home>/ca/ca.key.pem`.

## 6. Offline captures and export

```bash
proxyloom --home .proxyloom-agent --json flows export capture.json --format json
proxyloom --home .proxyloom-agent --json flows export capture.har --format har
proxyloom --home .proxyloom-agent --json flows list -r capture.json --method POST --limit 10
proxyloom --home .proxyloom-agent --json flows get -r capture.json f_000002
proxyloom --home .proxyloom-agent --json flows replay -r capture.json f_000002 --body '{"probe":true}'
proxyloom --home .proxyloom-agent --json flows export -r capture.json --format ndjson --limit 100 > copy.ndjson
```

`-r` accepts ProxyLoom JSON exports or NDJSON with full Flow objects; HAR is export-only. `capture.json`/NDJSON preserve full body/base64/metadata. CLI resolves relative paths locally before sending to the service; MCP tool paths are interpreted on the service host. Offline replay without a session uses an ephemeral engine and does not add flows to live sessions. Passing both `-r FILE` and `--session ID` during replay records the new Flow in that live session.

## 7. Use from MCP hosts

Run `proxyloom serve` (or `start`), configure the MCP host with a stdio server command `proxyloom mcp` (or `python -m proxyloom mcp`), then the host can initialize and list these tools:

`proxy_start`, `proxy_list`, `proxy_stop`, `flows_list`, `flows_get`, `flows_wait`, `flows_replay`, `flows_clear`, `flows_export`, `ca_show`, `ca_init`.

The adapter forwards each tool call to the same local service via HTTP. MCP tool call examples (arguments mirror CLI flag names in snake_case):

```json
{"name":"proxy_start","arguments":{"port":0}}
{"name":"flows_wait","arguments":{"after_id":"f_000000","method":"POST","path":"/api","timeout":10}}
{"name":"flows_replay","arguments":{"flow_id":"f_000001","headers":{"X-Debug":"mcp"},"body_text":"probe"}}
```

Tool failures return `isError: true` and `structuredContent.error.code`; unknown tools/methods are JSON-RPC errors. `initialize`, `ping`, and `tools/list` work even if the service is temporarily unavailable, but service-dependent calls return `service_unavailable` until it is running.

## 8. Python application (Workspace SDK)

```python
from proxyloom import Workspace, ToolError

ws = Workspace(home=".proxyloom-agent")        # service must be running
session = ws.start_proxy(port=0)
try:
    # send client traffic through session["proxy_url"]
    flow = ws.wait_for_flow(method="POST", after_id="f_000000", timeout=15)
    print(flow.status, flow.response_json)
    replay = ws.replay_flow(flow.id, headers={"X-Debug": "sdk"}, body=b"probe")
    exported = ws.export_flows(format="har", output_path="captures/run.har")
finally:
    ws.stop_proxy(session["session_id"])
```

See `sdk.md` for the complete method list. For custom/future tools use `ws.call_tool(name, args)`.

## 9. Configuration and deployment

```bash
export PROXYLOOM_HOME=/srv/proxyloom
export PROXYLOOM_TOKEN="<random secret from your secret manager>"
proxyloom serve --api-port 18788 --proxy-port 8080 --log-level INFO
# In clients (or a .env file):
# PROXYLOOM_API_URL=http://127.0.0.1:18788
# PROXYLOOM_TOKEN=...            (same value)
```

The service listens on loopback `127.0.0.1` only for its API. Without `PROXYLOOM_TOKEN`, it generates a random token and persists `<home>/token`; local CLI/MCP/SDK read `<home>/service.json` and work with zero env setup. Process env overrides `.env`, which overrides `service.json`. `--env-file` selects an explicit dotenv file. Keep `service.json`, `token`, `.env`, captures, and `ca/` private. Each command exits quickly and can be retried safely; write operations (`proxy_start`, `proxy_stop`, `flows_clear`, `flows_replay`, `flows_export` with path, and Sunny write operations) are not magically idempotent, so check state or use `after_id` before retrying.

## 10. When things go wrong

| Symptom | Cause / action |
| --- | --- |
| `status` exits `3` / commands return `service_unavailable` | No service at the configured API URL. Run `proxyloom status --json`, check `<home>/service.json` and `<home>/proxyloom-service.log`, then start `proxyloom serve` or `proxyloom start --json`. |
| `service_not_configured` | No token found. Start the local service under this home or set `PROXYLOOM_TOKEN` and `PROXYLOOM_API_URL` (or use `--env-file`). |
| `unauthorized` | Token mismatch. Use the state dir the service uses or correct `.env`/env. Token never appears in command output. |
| `invalid_arguments` | Tool arguments failed schema validation; inspect `proxyloom tools list --json` or the error message. |
| `no_active_session` | Start one: `proxyloom proxy start --port 0 --json`, or pass `--session`. |
| `timeout` / CLI exit `124` | No matching flow/Sunny event arrived (or replay exceeded timeout). Confirm proxy routing, protocol/session/filters, `after-id`, raise `--timeout`. |
| `replay_failed` mentioning truncated | Provide `--body`, `--body-file`, or `--body-base64`; original request bytes were truncated at capture. |
| `invalid_capture_file` | `-r` needs ProxyLoom JSON or NDJSON full Flow files. HAR is export-only. |
| Client connection refused | Use actual `session.proxy_url`; don't assume 8080 with `--port 0`. Check `NO_PROXY` bypass for localhost. |
| Client sees CA errors | Client doesn't trust the session `ca_cert`; configure `--cacert`/`cafile`; do not disable verification. |
| Proxy returns `502`/`504` | Upstream unreachable/timeout; get the error Flow, check DNS/port/TLS and `--upstream-ca`/`--timeout`. |
| `501` from pure-Python proxy | HTTP Upgrade/WebSocket is not supported by the pure-Python core (`proxy_start`); start `proxyloom sunny start` and route the client through its `proxy_url` for WS/WSS or other Sunny Full events. |
| Lost flows after restarting serve | Sessions and in-memory flows are not inherited; export NDJSON/JSON/HAR before restarting or use the saved session journal path. |
| `sunny_unavailable` | Bundled native Full runtime is Windows x64 only; on other platforms use pure-Python tools or point `PROXYLOOM_SUNNY_LIBRARY` at an official Full library (untested on those platforms). |
| `sunny_driver_failed`, `sunny_cert_failed` | Privileged Sunny option failed (not elevated/unsupported). Use only with user authorization and administrator rights, or omit the privileged flag. |
| Sunny client requests hang / events show `held: true` | A held callback is waiting. Read the held event, apply `sunny call --target event ...` if needed, then `sunny release EVENT_ID`; otherwise wait for `hold_timeout_ms` auto-continue. |
| Sunny sessions not visible in `flows list` | Expected: Sunny events use `se_...` ids, `sunny events ...` tools and `sunny_events.ndjson`; only pure-Python flows use `flows_*`. No offline Sunny import exists. |

## 11. SunnyNet Full: WS/WSS, TCP, live rewrite, scripts, full SDK calls

For all-protocol capture, start an independent Full session (bundled Windows x64): `proxyloom --json sunny start`, route only the authorized client through `session.proxy_url`, then `sunny events wait/list/get` (protocols `http`, `websocket`, `wss`, `tcp`, `udp`, `script`). All parameters/fields/value tags/platform limits are in [sunny.md](sunny.md).

```bash
# Start with HTTP callbacks held for live rewriting
proxyloom --json sunny start --hold http --hold-timeout-ms 5000
# In another shell send a request through the returned proxy_url; then:
proxyloom --json sunny events wait --event-type request --timeout 5
proxyloom --json sunny call --target event --event-id se_000001 --object request --method set_header --args '["X-Sunny","modified"]'
proxyloom --json sunny call --target event --event-id se_000001 --object request --method set_body --args '[{"$bytes_text":"changed-body"}]'
proxyloom --json sunny release se_000001
# Inspect the response event, e.g. response header/status/body, then release it too.
proxyloom sunny catalog --json
proxyloom --json sunny stop
```

Notes: (a) `sunny catalog` exposes 186 public methods + 18 module functions; use `sunny call` for `session`, `event`, `object`, or `tcp_tools/udp_tools/websocket_tools/tools`. (b) `sunny script set --code-file FILE` is Full script editing; script log/code/set events are in `sunny events list --protocol script`. (c) Certificate install, system proxy, process/driver/TUN options and script/active-send calls are privileged/strong actions; confirm authorization before use. Native UDP/driver/TUN e2e needs administrator and wasn't runnable in the non-elevated build environment. (d) Do not mix `se_` ids or Sunny exports with `flows_*`/HAR tools.

## 12. Cleanup checklist

- Stop sessions you started (`sunny stop <id>`/active and `proxy stop <id>`/active) and stop a service you started (`proxyloom stop`); leave user-managed services running.
- Remove temporary CA trust from test clients; if you explicitly enabled Sunny certificate/system proxy/driver, ensure `sunny stop` undid it and clean up any remaining trust/driver changes.
- Clear/delete captures and Sunny journals/exports containing secrets; never commit `.env`, `token`, `service.json`, `ca.key.pem`, or exports.
- Report concise findings and note any limitations hit (HTTPS, WS/WSS, truncation, single-request connections, Sunny platform/driver scope).
