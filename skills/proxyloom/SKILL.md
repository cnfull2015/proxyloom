---
name: proxyloom
description: Capture, inspect, replay, and export local HTTP/HTTPS traffic with ProxyLoom, a loopback debugging proxy with a JSON CLI and Python SDK. Use when debugging an application's API calls, verifying request or response payloads, reproducing failed HTTP requests, or setting up a temporary proxy workflow for an agent. Only intercept traffic you are authorized to inspect.
---

# ProxyLoom

ProxyLoom is a local debugging forward proxy. It captures HTTP exchanges as structured `Flow` objects and exposes them through a machine-readable CLI, a Python SDK, and an authenticated loopback API. HTTPS is an opaque CONNECT tunnel by default; body decryption requires an explicit `--https` opt-in and a trusted local CA.

## Before you start

- Check availability with `proxyloom --version`. From a source checkout, use `python -m proxyloom` in place of `proxyloom`.
- Use a dedicated state directory per task and pass the same `--home` to every command, for example `.proxyloom-agent`. `--home` works before or after the subcommand.
- Prefer `--port 0 --control-port 0` when starting so the OS assigns free ports. Parse `proxy_url` from the JSON result instead of assuming 8080.
- Use `--json` for every command whose output you will parse. Read `references/cli.md` for exact flags and exit codes.

## Standard workflow

1. **Start a temporary daemon.**

   ```bash
   proxyloom --home .proxyloom-agent --json start --port 0 --control-port 0
   ```

   The result includes `proxy_url`, `control_url`, `pid`, and `https`. Never print or ask for `control_token`; it stays in `<home>/server.json`.

2. **Route only the client under test through `proxy_url`.**

   ```bash
   curl --proxy "$PROXY_URL" http://127.0.0.1:9000/api/items
   ```

   Configure your application/client explicitly. Environment proxy variables or OS proxy settings must not be changed unless the user asked for that. A client with `NO_PROXY=localhost,127.0.0.1` may bypass a local upstream; override that for the test client only.

3. **Wait for the relevant new flow, then inspect it.**

   ```bash
   proxyloom --home .proxyloom-agent --json wait --after-id f_000000 --method POST --path /api --timeout 10
   proxyloom --home .proxyloom-agent --json flows get f_000002
   ```

   `wait` returns one complete Flow and exits `124` on timeout. Use `--after-id <last-known-id>` to ignore old flows, or `flows clear` first. Filter with `--host`, `--path`, `--method`, `--status`, `--search`, `--kind`.

   Inspect the smallest useful fields. Prefer `response.body_json` or `body_text`; do not dump large `body_base64` or headers containing credentials into your answer. Summarize status, URL, key headers, and relevant payload fields.

4. **Replay with explicit overrides when testing a hypothesis.**

   ```bash
   proxyloom --home .proxyloom-agent --json replay f_000002 --header "X-Debug: agent" --body '{"probe":true}'
   ```

   Replay sends a fresh upstream request and records a new flow with `replay_of` pointing at the original. The original flow is not modified. If the original request body was truncated (`request.body_truncated == true`), plain replay is rejected with exit `1` / API status `409`; pass `--body`, `--body-file`, or `--body-base64`.

5. **Export or clear, then stop.**

   ```bash
   proxyloom --home .proxyloom-agent flows export capture.har --format har
   proxyloom --home .proxyloom-agent --json flows clear
   proxyloom --home .proxyloom-agent stop
   ```

   Always stop a daemon you started when the task is over, unless the user explicitly wants it kept running.

## HTTPS interception

Ask the user before enabling `--https`, because it decrypts TLS traffic, and ask separately before modifying any system/browser trust store or installing a CA. Never install the CA silently.

1. Restart with HTTPS enabled: `proxyloom --home <dir> stop`, then `proxyloom --home <dir> --json start --port 0 --control-port 0 --https`.
2. Get the CA certificate path from `proxyloom --home <dir> --json ca show` (`cert_path`, normally `<home>/ca/ca.cert.pem`).
3. Trust that CA **only in the test client** if possible:
   - curl: `curl --proxy "$PROXY_URL" --cacert <cert_path> https://api.example.test/...`
   - Python: `ssl.create_default_context(cafile=cert_path)`
   - Node/OpenSSL clients may respect `NODE_EXTRA_CA_CERTS` / `SSL_CERT_FILE`; verify in that client.
4. Upstream certificates are verified against system CAs by default. For an internal test server with a private CA add `--upstream-ca <pem>` when starting. Use `--insecure-upstream` only for a local test server and only when the user accepts that risk.
5. `--https` intercepts every CONNECT, including non-TLS tunnels. Stop the proxy and restart without `--https` for opaque tunneling.

Do not share the `ca/` directory, `ca.key.pem`, or `server.json`. Remove client trust and stop the daemon when finished.

## Safety and privacy

- Only capture traffic you own or have explicit permission to inspect. Do not use ProxyLoom for surveillance, credential theft, or third-party interception.
- Flow data may contain passwords, tokens, cookies, and personal data. Keep exports private, do not commit captured data or `server.json`, and redact secrets in reports. Clear state if the user asks.
- Keep default loopback binds. Do not start with `--host 0.0.0.0` or expose the control API without explicit user authorization.
- Do not remove unrelated files, change system proxy settings, or clear another task's state directory.
- If you open a pull request or share output, include only synthetic/minimal examples.

## Known limits (v1.0)

- HTTP/1.0 and HTTP/1.1 only; no HTTP/2, HTTP/3, SOCKS, transparent capture, process-targeted capture, or UDP.
- HTTP Upgrade / WebSocket is rejected with `501` and recorded as an error flow. Use another tool for frame-level WebSocket debugging.
- Request and response bodies are buffered. Defaults: 16 MiB maximum buffered message, 1 MiB stored body per direction. Truncated captures are marked; never assume stored bytes are complete.
- One request per client connection; upstream connections close after each request. Clients must handle `Connection: close`.
- Memory keeps only the latest `max_flows` (default 1000). Query results come from that window. `flows.ndjson` in the state directory is a session journal; a restart starts a fresh session.
- Brotli text decoding is unavailable; raw bytes are still stored and forwarded.

## Troubleshooting

- `exit 3` on `status`: daemon is not running for this `--home`; check the path and start it.
- `exit 1` with `not_running`: state missing or control API unreachable. Inspect `<home>/proxyloom.log` and `proxyloom --home <dir> status --json`.
- "already running": reuse the live instance for that home or stop it; do not start a second daemon on the same home.
- HTTPS start fails mentioning `cryptography`: install `pip install "proxyloom[mitm]"` in the Python environment that launches the proxy, or run without HTTPS interception.
- Client reports CA untrusted: the client is not trusting ProxyLoom's CA. Do not disable verification; configure `--cacert`/`cafile`.
- Response is `502` or `504`: inspect the error flow with `flows get`; verify upstream host/port and `--timeout`.
- `wait` hit `124`: make the request after the waiter is active, check method/path filters, or raise `--timeout`.

## References

- [CLI reference](references/cli.md): commands, JSON shapes, exit codes.
- [SDK reference](references/sdk.md): Python `Proxy`, `ProxyClient`, `Flow`.
- [Workflows and troubleshooting](references/workflows.md): end-to-end recipes and client configuration.
