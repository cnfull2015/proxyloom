# ProxyLoom workflows and troubleshooting

All examples use an isolated state directory. Replace `.proxyloom-agent` with your own path if needed. On Windows PowerShell, line continuations differ; run the commands on one line or use backticks.

## 1. Debug a local HTTP API

Goal: a test client calls `http://127.0.0.1:9000/api/items`; confirm the outgoing request and inspect the server response.

```bash
proxyloom --home .proxyloom-agent --json start --port 0 --control-port 0
```

Read `proxy_url` from the result. Then:

```bash
# Terminal/agent: start the waiter first (it blocks), or wait after sending with --after-id.
curl --proxy "http://127.0.0.1:REPLACE_PORT" http://127.0.0.1:9000/api/items
proxyloom --home .proxyloom-agent --json wait --after-id f_000000 --host 127.0.0.1 --path /api --timeout 10
```

If `wait` returns `f_000001`, inspect only what matters:

```bash
proxyloom --home .proxyloom-agent --json flows get f_000001
```

Check `status`, `response.body_truncated`, `response.body_json`, and `error`. When summarizing for a user, include the method, URL, status, and relevant fields, not entire payloads or cookies.

Cleanup:

```bash
proxyloom --home .proxyloom-agent --json flows clear
proxyloom --home .proxyloom-agent stop
```

## 2. Capture a POST body and replay a hypothesis

1. Send a real request through the proxy and read the new flow.
2. Check `request.body_truncated`. If it is true, use `--body-file` or a smaller probe; plain replay cannot reconstruct missing bytes.
3. Replay with one change at a time:

```bash
proxyloom --home .proxyloom-agent --json replay f_000001 --header "X-Debug: agent"
proxyloom --home .proxyloom-agent --json replay f_000001 --body '{"probe":true}'
proxyloom --home .proxyloom-agent --json replay f_000001 --remove-header "Authorization"
```

Each replay creates a new Flow whose `replay_of` is `f_000001`. Compare the new `status` and selected response fields with the original. A replay with upstream failure still returns from the CLI with exit `0` when the replay was processed, but the new Flow has `status: null` and a non-empty `error`; check `error` before claiming success.

Replaying is not fuzzing or load testing. Keep request volume modest and within authorization.

## 3. Capture HTTPS bodies

First explain to the user that HTTPS interception decrypts TLS and requires trusting a local CA. Ask for permission before changing trust.

```bash
proxyloom --home .proxyloom-agent stop
proxyloom --home .proxyloom-agent --json start --port 0 --control-port 0 --https
proxyloom --home .proxyloom-agent --json ca show
```

Use the returned `cert_path` as the CA for the test client only:

```bash
curl --proxy "http://127.0.0.1:REPLACE_PORT" \
     --cacert /path/to/.proxyloom-agent/ca/ca.cert.pem \
     https://api.example.test/v1/items
```

For a Python test client:

```python
import ssl

ca_path = r"<home>/ca/ca.cert.pem"
context = ssl.create_default_context(cafile=ca_path)
# HTTPSConnection(..., context=context), with set_tunnel(proxy_host, proxy_port)
# if sending directly to the proxy, or explicit proxy support in your client.
```

If the upstream API uses a private/self-signed CA, add `--upstream-ca <pem>` to the **start** options. `--insecure-upstream` exists only for controlled local testing; it disables upstream verification, not proxy-to-client TLS.

Resulting Flow: `mitm: true`, `scheme: "https"`, URL `https://...`, with request/response bodies. The proxy never installs the CA for you. Stop the daemon and remove client trust when done; keep `ca/ca.key.pem` private.

## 4. Opaque HTTPS tunnel only

Default `start` without `--https` forwards CONNECT traffic without decrypting it. The Flow has `kind: "tunnel"`, `status: 200`, byte counters, target host/port, and no HTTP bodies. Client TLS verification remains between the client and the upstream server's real certificate. No CA trust is involved. To inspect bodies, explicitly restart with `--https`.

## 5. Use from application code (Python SDK)

```python
from proxyloom import Proxy

with Proxy(home=".proxyloom-app", port=0, https=False) as proxy:
    # Give proxy.url to your HTTP client under test.
    # Send a request using that client here.
    flow = proxy.wait_for(
        lambda f: f.method == "POST" and f.path.startswith("/api/"),
        after_id=None,
        timeout=15,
    )
    assert flow.status == 200, flow.error
    data = flow.response_json
    replay = proxy.replay(flow.id, headers={"X-Debug": "1"})
    proxy.export("captures/app.har", format="har")
```

`Proxy` starts a detached child process, so it works in scripts/test runners that keep running. See `sdk.md` for all methods and exceptions. Pass `after_id=<last id>` to ignore old flows in a busy session.

## 6. HAR / NDJSON export and handoff

```bash
proxyloom --home .proxyloom-agent flows export capture.har --format har --limit 1000
proxyloom --home .proxyloom-agent flows export capture.ndjson --format ndjson
```

HAR includes HTTP flows only. Tunnels and proxy-side errors are not response-bearing HAR entries. NDJSON/JSON include full Flow objects (including tunnels and errors). Exports can contain secrets and personal data; store them privately, redact before sharing, and delete them when no longer needed.

## 7. When things go wrong

| Symptom | Likely cause and action |
| --- | --- |
| `status` exits `3`, or `wait`/`flows` says `not_running` | No live daemon for that `--home`. Start one there first. Check `proxyloom --home <dir> status --json` and `<home>/proxyloom.log`. |
| `start` fails "already running" | A healthy daemon owns that state directory. Reuse its `proxy_url`/token or stop it; use a separate `--home` for another instance. |
| `start` fails with a log tail | Port conflict, missing dependency, invalid option, or permission issue. Retry with `--port 0 --control-port 0`; install `cryptography` for `--https`. |
| Start fails with "HTTPS body capture needs the optional 'cryptography' package" | Install `python -m pip install "proxyloom[mitm]"` for the Python that runs the daemon, or start without `--https`. |
| Client says proxy refused connection | Use actual `proxy_url` from `start --json`; do not assume 8080 when port `0` was requested. Ensure the client is not bypassing localhost due to `NO_PROXY`. |
| Request returns `501` | HTTP Upgrade/WebSocket is out of scope for v1.0. Use a different proxy/tool. |
| Request returns `502`/`504` | Proxy could not reach upstream or timed out. Get the error Flow; check target port/DNS/TLS and `--timeout`. For private upstream CA use `--upstream-ca`; do not disable verification unless explicitly approved and local. |
| Client TLS error when `--https` is on | Client does not trust ProxyLoom CA. Give the test client `--cacert`/`cafile` pointing to `ca_cert`. Clear stale CA trust if the CA directory was regenerated. |
| `replay` fails with status `409` | Original request body was truncated. Provide `--body`, `--body-file`, or `--body-base64`; or restart with a larger `--max-body-bytes` before capturing again. |
| `wait` exits `124` | No matching new Flow before deadline. Confirm request actually went through the proxy, method/path/after-id filters, and try a larger timeout. |
| Response bodies look truncated | `body_truncated: true` means capture limit was hit while forwarding still succeeded. Use `max_body_bytes` up to the message limit, or view only headers/metadata. |
| Stale state after a crash | `status` exits `3`; `stop` removes stale state. If necessary after confirming no live daemon, remove only that task's `<home>/server.json`. Do not kill unrelated processes. |

## 8. End-of-task checklist

- Stop any daemon you started.
- Remove any temporary CA trust you added to clients; never export `ca.key.pem`.
- Clear or delete captured traffic that contains secrets.
- Report concise findings, not raw sensitive payloads.
- Mention any limitation hit (HTTPS, WebSocket, truncation, scope).
