---
name: proxyloom
description: Capture, inspect, wait for, replay, and export local HTTP/HTTPS traffic through a ProxyLoom service using MCP tools or stateless one-shot CLI commands. Use when debugging an application's API calls, verifying request or response payloads, reproducing failed HTTP requests, or inspecting saved ProxyLoom captures. Only intercept traffic you are authorized to inspect.
---

# ProxyLoom

ProxyLoom is a local HTTP/HTTPS debugging proxy built as a **long-running local service plus thin clients**:

- `proxyloom serve` (or the optional detached `proxyloom start`) owns proxy sessions, captured flows, and the local HTTPS CA.
- **MCP stdio** (`proxyloom mcp`) and the **one-shot CLI** are thin clients. Every tool call or CLI command performs an HTTP request to the local service, prints a result, and exits. The CLI never needs a TTY or REPL, and commands can be repeated or retried freely for read-only operations.
- The Python SDK (`Workspace`) is the same thin client in process form.

Use MCP tools when the host exposes them; otherwise use the CLI. Both call the same 11 tools with the same semantics.

## Prerequisites and configuration

- Check the CLI: `proxyloom --version` (or `python -m proxyloom` from a source checkout).
- Check the service: `proxyloom status --json`. Exit code `0` = running, `3` = not running for this configuration, `1` = configuration/authentication error.
- If no service is running and the user has authorized starting one, run `proxyloom start --json` (detached, waits for readiness) or `proxyloom serve` in a persistent terminal/service manager. `start` is a convenience for local development; remember that you started it and stop it with `proxyloom stop` when finished. Do not launch a fresh proxy for every command.
- Connection discovery is automatic: CLI/MCP/SDK read process environment, then `.env` (current directory or `--env-file`), then `<home>/service.json` and `<home>/token` written by the service. Supported variables: `PROXYLOOM_API_URL` (default `http://127.0.0.1:18788`), `PROXYLOOM_TOKEN`, `PROXYLOOM_HOME` (default `~/.proxyloom`). Never print the token or `service.json`.

## Standard workflow (CLI, one command per invocation)

1. **Find or create a proxy session.**

   ```bash
   proxyloom --json proxy list
   proxyloom --json proxy start --port 0
   ```

   `serve` normally starts a default proxy on `http://127.0.0.1:8080`; `proxy start --port 0` creates an additional session on a free port. Parse `session.proxy_url` and `session.session_id` from the JSON result. The most recently started live session is the active default; pass `--session <session_id>` when more than one exists.

2. **Route only the client under test through `proxy_url`.**

   ```bash
   curl --proxy "http://127.0.0.1:8080" http://127.0.0.1:9000/api/items
   ```

   Configure the client explicitly. Do not change OS/system proxy settings unless the user asked. A client with `NO_PROXY=localhost,127.0.0.1` may bypass a local upstream; override that for the test client only.

3. **List, wait for, and inspect flows — each command exits immediately.**

   ```bash
   proxyloom --json flows list --method POST --limit 10
   proxyloom --json flows wait --after-id f_000000 --method POST --path /api --timeout 10
   proxyloom --json flows get f_000002
   ```

   `flows wait` is one blocking request handled by the service; it returns a complete Flow or exits `124` with error code `timeout`. Use `after_id` from the newest known flow to ignore old flows. Filters: `--session`, `--kind`, `--method`, `--host`, `--status`, `--path`, `--search`, `--replay-of`. Inspect the smallest useful fields. Prefer `response.body_json` / `body_text`; avoid dumping large `body_base64` or secret headers into the answer.

4. **Replay with explicit overrides.**

   ```bash
   proxyloom --json flows replay f_000002 --header "X-Debug: agent" --body '{"probe":true}'
   ```

   Replay sends a fresh upstream request and records a new flow with `replay_of` pointing at the original; the original is unchanged. `--body-file` sends raw bytes; `--body-base64` sends decoded bytes. If `request.body_truncated` is true, plain replay is rejected (`replay_failed`); always provide a body override in that case. Tunnels cannot be replayed.

5. **Use offline captures when needed.**

   ```bash
   proxyloom --json flows export capture.json --format json
   proxyloom --json flows list -r capture.json --method POST
   proxyloom --json flows get -r capture.json f_000002
   proxyloom --json flows replay -r capture.json f_000002 --body '{"probe":true}'
   ```

   `-r/--read-flows` accepts ProxyLoom JSON exports or NDJSON files containing full Flow objects. HAR is **export-only** and cannot be read back. Relative paths passed to the CLI are resolved locally before sending to the service; MCP `file`/`output_path` values are resolved on the service host. Offline replay without `--session` uses an ephemeral engine and does not pollute a live session.

6. **Export, clear, clean up.**

   ```bash
   proxyloom --json flows export capture.har --format har
   proxyloom --json flows clear
   proxyloom --json proxy stop <session_id>   # optional; omit id to stop active session
   proxyloom stop                              # only if you started the service
   ```

   Always stop sessions you created and any service you started for the task. Only clear flows you own.

## MCP tools

When the host loads `proxyloom mcp`, the same workflow uses tools directly:

`proxy_start`, `proxy_list`, `proxy_stop`, `flows_list`, `flows_get`, `flows_wait`, `flows_replay`, `flows_clear`, `flows_export`, `ca_show`, `ca_init`.

- `proxy_start` default port `0` picks a free loopback port. Arguments mirror the CLI session flags (`host`, `port`, `https`, `upstream_ca_file`, `insecure_upstream`, limits, `timeout`).
- `flows_wait` blocks on the service, not the MCP transport: other tool calls continue to work concurrently.
- `flows_get`/`flows_list`/`flows_export` accept `file` instead of `session_id`.
- `flows_replay` accepts `file` for an offline original; when combined with `session_id` the new flow is recorded in that live session, otherwise it uses an ephemeral engine.
- Tool errors come back as `isError: true` with a structured `error.code`/`error.message`; fix arguments and retry when appropriate.

## HTTPS interception

Ask the user before enabling `--https`, because it decrypts TLS traffic, and ask separately before modifying any system/browser trust store or installing a CA. Never install the CA silently.

1. Ensure the service was started with HTTPS-enabled sessions (`proxyloom serve --https`, or `proxyloom start --https`), or start an additional HTTPS session: `proxyloom --json proxy start --https --port 0`.
2. The session JSON or `proxyloom --json ca show` gives `ca_cert` / `cert_path` (normally `<home>/ca/ca.cert.pem`).
3. Trust that CA **only in the test client** if possible: `curl --cacert <cert_path>`, Python `ssl.create_default_context(cafile=cert_path)`, Node `NODE_EXTRA_CA_CERTS`, etc. On Windows, built-in `curl.exe` uses Schannel and usually ignores `--cacert`; use another client or only install trust with explicit user approval.
4. Upstream certificates are verified against system CAs by default. For a private test CA use `--upstream-ca <pem>` on session start. Use `--insecure-upstream` only for controlled local testing and with user acceptance.
5. Without `https=true`, CONNECT is an opaque tunnel (metadata + byte counts only). Do not enable HTTPS interception for non-TLS CONNECT targets.

Never share the `ca/` directory, `ca.key.pem`, `token`, or `service.json`. Remove client trust when finished.

## Safety and privacy

- Only capture traffic you own or have explicit permission to inspect. Do not use ProxyLoom for surveillance, credential theft, or third-party interception.
- Flow data may contain passwords, tokens, cookies, and personal data. Keep exports private, never commit captured data or service state, and redact secrets in reports.
- Keep the service on loopback (API is fixed to `127.0.0.1`). Do not expose the API or proxy to untrusted networks.
- Do not read/print `PROXYLOOM_TOKEN`, `token`, or `service.json`. Do not change unrelated config, system proxy, or trust stores.
- Do not clear another task's flows or stop a service you did not start without user confirmation.

## Known limits (v2.0)

- HTTP/1.0 and HTTP/1.1 only; no HTTP/2, HTTP/3, SOCKS, transparent capture, process-targeted capture, or UDP.
- HTTP Upgrade/WebSocket is rejected with `501` and recorded as an error flow.
- Bodies are buffered: default 16 MiB maximum message and 1 MiB stored body per direction. Truncated captures are marked; never treat stored bytes as complete.
- One request per client connection; upstream connections close after each request. Clients must handle `Connection: close`.
- Memory keeps the latest `max_flows` per session (default 1000). Session journals are NDJSON under `<home>/sessions/<session_id>/`; service restart does not inherit live sessions.
- Brotli text decoding is unavailable; raw bytes are still stored and forwarded.

## Troubleshooting

| Symptom | What to do |
| --- | --- |
| `status` exits `3`; commands fail `service_unavailable` | No service at the configured URL. Inspect `service.json`/`.env` or start `proxyloom serve` / `proxyloom start --json`. Check `<home>/proxyloom-service.log`. |
| `service_not_configured` | No token found. Start the local service (`service.json`/`token` written under the same home) or set `PROXYLOOM_TOKEN` + `PROXYLOOM_API_URL` in env/.env. |
| `unauthorized` | Token does not match the running service. Fix env/.env or use the state directory the service actually uses. |
| `invalid_arguments` | The tool/CLI argument failed JSON Schema validation. Read `proxyloom tools list --json` or the error message. |
| `no_active_session` | Start a session with `proxyloom proxy start --port 0 --json` or pass `--session <id>`. |
| `timeout` (CLI exit `124`) | The flow did not arrive or replay exceeded its timeout. Verify proxy routing and filters, or raise `--timeout`. |
| `replay_failed` with truncation message | Original request body was truncated; supply `--body`, `--body-file`, or `--body-base64`. |
| Client sees certificate errors | The client does not trust the session's `ca_cert`; configure the client, do not disable verification. Regenerate trust if the CA directory changed. |
| Client gets connection refused | Use the actual `session.proxy_url`; do not assume 8080 when `--port 0` was used. Check `NO_PROXY` bypass for localhost. |
| `502` / `504` from proxy | Upstream unreachable or timed out; inspect the error Flow and target DNS/port/TLS. Use `--upstream-ca` for private CAs. |

## References

- [CLI reference](references/cli.md): service lifecycle, one-shot commands, JSON shapes, exit codes.
- [SDK reference](references/sdk.md): Workspace SDK, ServiceClient, tools, Flow.
- [Workflows and troubleshooting](references/workflows.md): end-to-end recipes and MCP/CLI/SDK examples.
