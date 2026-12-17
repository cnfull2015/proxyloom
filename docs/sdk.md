# ProxyLoom Python SDK reference

```python
from proxyloom import (
    Proxy, ProxyClient, Flow,
    ProxyNotRunningError, ProxyAPIError, FlowWaitTimeout,
    DaemonAlreadyRunning, DaemonStartError,
)
```

Importing `proxyloom` only needs the standard library. `cryptography` is needed only when starting a proxy with `https=True` or using `ca init`.

## `Proxy` — managed daemon

```python
with Proxy(port=0, https=False, home=".proxyloom-demo") as proxy:
    configure_my_client(proxy.url)
    flow = proxy.wait_for(lambda f: f.path.startswith("/api/"), timeout=10)
    print(flow.status, flow.response_json)
```

Constructor keyword arguments (all optional): `home` (default `PROXYLOOM_HOME` or `~/.proxyloom`), `port=8080` (`0` = ephemeral), `control_port=None` (default `port + 1`, or `0` when `port=0`), `host="127.0.0.1"`, `https=False`, `upstream_ca_file=None`, `upstream_verify=True`, `max_body_bytes=1048576`, `max_message_bytes=16777216`, `max_flows=1000`, `timeout=30.0`, `log_level="INFO"`.

| Method / property | Result |
| --- | --- |
| `start(wait=10.0)` | Launch a detached child process, wait for the authenticated control API, return `self`. Raises `DaemonAlreadyRunning` or `DaemonStartError`. |
| `stop()` | Ask the daemon to stop. Returns `{"stopped": true, "pid": ...}` or a no-op dict if this `Proxy` was not started. |
| `url` / `proxy_url` | Proxy URL to give to the client under test, e.g. `http://127.0.0.1:52341`. |
| `client` | Underlying `ProxyClient`. |
| `env()` | Dict with `HTTP_PROXY`, `HTTPS_PROXY`, `http_proxy`, `https_proxy` set to `proxy.url`. It does not modify `os.environ`. |
| `flows(**filters)` | `list[Flow]`, newest first; filters: `kind`, `method`, `host`, `status`, `path`, `search`, `replay_of`, `limit=1000`. |
| `get(flow_id)` | One `Flow`. |
| `clear()` | Clear flows; returns number removed. |
| `replay(flow_id, headers=None, body=None, timeout=None)` | Send a fresh upstream request; returns the new `Flow`. `headers` maps names to string values or `None` to remove. `body` may be `str` (UTF-8), `bytes`, or `bytearray`. |
| `wait_for(predicate=None, *, timeout=10.0, poll=0.05, after_id=None, **filters)` | Return newest matching `Flow`. `predicate` receives a `Flow`; `after_id` ignores older ids. Raises `FlowWaitTimeout`. |
| `export(path, format="json", limit=5000, **filters)` | Write `json`, `ndjson`, or `har`; returns exported Flow count. |

Use a dedicated `home` for each managed instance. `Proxy(...).start()` refuses to launch if a healthy daemon already owns that state directory. `with Proxy(...)` calls `start()` on enter and `stop()` on exit.

Important: `env()` / `proxy.url` only give a client the address. Many HTTP clients automatically bypass proxies for `localhost`/`127.0.0.1` or honor `NO_PROXY`; configure the client explicitly for tests against local services.

## `ProxyClient` — attach to a running instance

```python
from proxyloom import ProxyClient

client = ProxyClient(home=".proxyloom-agent")  # home optional; see CLI defaults
print(client.status()["proxy"]["url"])
flows = client.flows(method="POST", path="/api")
flow = client.get(flows[0].id)
new_flow = client.replay(flow.id, headers={"X-Test": "1"}, body=b"probe")
client.stop()
```

`ProxyClient` reads `control_url` and the bearer token from `<home>/server.json`. It bypasses environment proxies when calling loopback. Methods: `health(timeout=1.0)`, `is_running()`, `status()`, `stop()`, `flows(...)`, `summaries(**filters)`, `get(id)`, `clear()`, `replay(id, *, headers=None, body=None, timeout=None)`, `wait_for(...)`, `export(...)`.

`summaries()` returns compact dicts (no bodies/headers); `flows()` always returns full `Flow` objects. Control timeout for replay is automatically extended to cover the upstream timeout plus five seconds.

## `Flow`

Fields on the dataclass: `id`, `kind`, `method`, `url`, `scheme`, `host`, `port`, `path`, `status` (`int | None`), `started_at`, `duration_ms`, `request_headers`, `request_body` (`bytes`), `request_body_size`, `request_body_truncated`, `response_headers`, `response_body` (`bytes`), `response_body_size`, `response_body_truncated`, `error`, `rule`, `mitm`, `replay_of`, `source`, `bytes_client_to_server`, `bytes_server_to_client`.

Useful properties:

- `flow.request_text` / `flow.response_text` — decoded text view (gzip/deflate-aware when complete); `""` for binary or truncated compressed bodies.
- `flow.request_json` / `flow.response_json` — parsed JSON or `None`.
- `flow.ok` — true only when there is no `error`, a status exists, and it is below 400.
- `flow.to_dict()` — canonical JSON wire format used by the CLI and control API.
- `flow.summary()` — compact list representation.
- `Flow.from_dict(data)` / `Flow.from_json(text)` — rebuild a Flow.

`request_body_size` / `response_body_size` are the original message sizes. `request_body` / `response_body` hold only the captured prefix when the corresponding `*_truncated` flag is true. Never treat a truncated body as complete.

## Exceptions

- `ProxyLoomError` — base.
- `ProxyNotRunningError` — no state file or control API unreachable.
- `ProxyAPIError` — control API returned an error. Attributes: `status`, `code`, `message`. Examples: `404` missing flow; `409` replay of a truncated body without an override; `400` bad replay headers or tunnel replay.
- `FlowWaitTimeout` — wait deadline passed.
- `DaemonAlreadyRunning` — carries the existing `state` dict.
- `DaemonStartError` — child exited or did not become healthy; message includes a log tail.
- `TypeError` for invalid body argument types; `ValueError` for an invalid export format or replay header name.

## Control API for non-Python applications

Base URL: `control_url` from `start --json` or `<home>/server.json`; always loopback. Add `Authorization: Bearer <control_token>` (the token is in `server.json`; never log it). All routes return JSON.

| Method and path | Purpose |
| --- | --- |
| `GET /health` | Unauthenticated liveness (`ok`, `service`, `version`). |
| `GET /status` | Full daemon status and stats. |
| `GET /flows` | Summaries by default; add `full=1` for complete Flow objects. Filters: `kind`, `method`, `host`, `status`, `path`, `search`, `replay_of`, `limit` (1..5000). Response: `{"flows":[...],"returned":N,"in_memory":N}`. |
| `GET /flows/{id}` | `{"flow": <full Flow>}` or `404`. |
| `DELETE /flows` | Clear session flows; `{"cleared":N}`. |
| `POST /replay` | JSON body `{"id":"f_...","headers":{...},"body_base64":"...","timeout":10}`; returns `{"flow": <new Flow>}`. |
| `POST /shutdown` | Graceful stop; returns `{"ok":true,"stopping":true}`. |

Errors: `{"error":{"code":"...","message":"..."}}` with 400/401/404/405/409/500 statuses. The API is intentionally loopback-only and is not a public multi-user service.
