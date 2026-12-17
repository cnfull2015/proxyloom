# ProxyLoom Python SDK reference (v2.0)

The v2 SDK is a **thin client over the local ProxyLoom service**. Start `proxyloom serve` (or the detached `proxyloom start`) first, then use `Workspace`; every method performs one authenticated JSON HTTP request to the shared tool layer. The legacy in-process `Proxy` and control-API `ProxyClient` remain exported for v1 compatibility (they use the legacy `proxyloom run` daemon and `server.json`).

```python
from proxyloom import (
    Workspace, ServiceClient, ToolError, Flow,
    ClientConfig, resolve_client_config, MCPServer,
)
```

## Configuration

`Workspace(...)` / `ServiceClient(...)` keyword arguments: `home=None`, `api_url=None`, `token=None`, `env_file=None`, `timeout=30.0`. Discovery order: explicit argument → process env → `.env` (cwd or `env_file`) → `<home>/service.json` and `<home>/token` → default `http://127.0.0.1:18788`, home `~/.proxyloom`. Environment variables: `PROXYLOOM_HOME`, `PROXYLOOM_API_URL`, `PROXYLOOM_TOKEN`, `PROXYLOOM_ENV_FILE`. A token is required only when an authenticated request is made.

## `Workspace` — primary SDK

```python
from proxyloom import Workspace

ws = Workspace(home=".proxyloom-dev")       # service already running
session = ws.start_proxy(port=0)            # dict: session_id, proxy_url, https, ca_cert, journal_path, ...
try:
    # Route the client under test through session["proxy_url"].
    flow = ws.wait_for_flow(method="POST", path="/api/", timeout=15)
    print(flow.status, flow.response_json)

    replayed = ws.replay_flow(flow.id, headers={"X-Debug": "sdk"}, body=b"probe")
    print(replayed.id, replayed.replay_of, replayed.status)

    ws.export_flows(format="har", output_path="captures/run.har")
finally:
    ws.stop_proxy(session["session_id"])
```

### Methods

| Method | Returns / behavior |
| --- | --- |
| `call_tool(name, arguments=None)` | Raw payload from any tool (future-proof escape hatch). |
| `list_tools()` | List of MCP-compatible tool definitions. |
| `status()` | Service status dict (`running`, `sessions`, `api`, ...). |
| `start_proxy(*, host="127.0.0.1", port=0, https=False, upstream_ca_file=None, insecure_upstream=False, max_body_bytes=None, max_message_bytes=None, max_flows=None, timeout=None)` | Session info dict. Default port 0 picks a free loopback port. |
| `list_proxies(session_id=None)` | `{"sessions":[...], "active_session_id":...}`. |
| `stop_proxy(session_id=None)` | Final session info dict (`active=False`); omit id for active session. |
| `list_flows(*, session_id=None, file=None, limit=1000, kind=None, method=None, host=None, status=None, path=None, search=None, replay_of=None)` | `list[Flow]` complete objects, newest first. |
| `flows_page(*, session_id=None, file=None, limit=20, full=False, **filters)` | Raw payload: `flows` (summaries or full dicts), `total`, `returned`, `source`. |
| `get_flow(flow_id, *, session_id=None, file=None)` | `Flow`. |
| `wait_for_flow(*, session_id=None, after_id=None, timeout=10.0, kind=None, method=None, host=None, status=None, path=None, search=None, replay_of=None)` | `Flow`; blocks on the service. Raises `ToolError(code="timeout")`. Use `after_id` to ignore old flows. |
| `clear_flows(session_id=None)` | `{"cleared":n,"session_id":...}`. |
| `replay_flow(flow_id, *, session_id=None, file=None, headers=None, body=None, timeout=None)` | New `Flow` with `replay_of`. `headers` values `str` or `None` (remove). `body` may be `str` (UTF-8), `bytes`, or `bytearray`. |
| `export_flows(*, format="json", output_path=None, session_id=None, file=None, limit=5000, kind=None, method=None, host=None, status=None, path=None, search=None, replay_of=None)` | Raw payload with `content` (no output_path) or `path`, plus `format`, `count`, `source`. |
| `ca_show()` / `ca_init()` | CA info dict (`exists`, `cert_path`, `key_path`, `directory`, `fingerprint_sha256`). |

`file` and `output_path` strings are resolved locally to absolute paths before the request. The service normally runs on the same machine on loopback, so those paths are directly accessible.

Source rules for `flows_*` methods: provide `session_id` or `file`, not both (except `replay_flow`, where `file` supplies the original and `session_id` optionally selects a live session to record the new flow). If neither is given, live tools use the active session. `file` accepts ProxyLoom JSON exports or NDJSON full-Flow captures; HAR is export-only.

## `ServiceClient` — lower-level transport + generic tools

`Workspace.service` is a `ServiceClient`, usable directly or standalone:

```python
from proxyloom import ServiceClient, ToolError

client = ServiceClient(home=".proxyloom-dev")
print(client.api_url)
print(client.health())
print(client.status())
print(len(client.list_tools()))
result = client.call_tool("proxy_list", {})
try:
    client.call_tool("flows_get", {"flow_id": "f_999999"})
except ToolError as exc:
    print(exc.code, exc.message, exc.details)
```

Methods: `health(timeout=1.5)`, `is_running()`, `status(timeout=5.0)`, `list_tools(timeout=5.0)`, `call_tool(name, arguments=None)`, `shutdown(timeout=5.0)`. `call_tool` validates arguments locally, then sends one POST `/v1/tools/<name>`. For `flows_wait` / `flows_replay` it automatically extends the HTTP timeout to cover the tool timeout plus 15 seconds. On success it returns the tool's `result` payload; on tool failure it raises `ToolError(code, message, details=...)`. Transport/unreachable errors become `ToolError(code="service_unavailable", ...)`; missing auth becomes `ToolError(code="service_not_configured", ...)`; invalid tokens become `code="unauthorized"`.

`resolve_client_config(home=..., api_url=..., token=..., env_file=...)` returns a frozen `ClientConfig(api_url, token, home)` using the discovery rules above.

## `Flow`

Fields: `id`, `kind` (`http` or `tunnel`), `method`, `url`, `scheme`, `host`, `port`, `path`, `status` (`int | None`), `started_at`, `duration_ms`, `request_headers`, `request_body` (`bytes`), `request_body_size`, `request_body_truncated`, `response_headers`, `response_body` (`bytes`), `response_body_size`, `response_body_truncated`, `error`, `rule`, `mitm`, `replay_of`, `source`, `bytes_client_to_server`, `bytes_server_to_client`.

Useful properties: `request_text` / `response_text` (decoded view, gzip/deflate-aware when complete; empty for binary/unknown coding), `request_json` / `response_json`, `ok` (no error, status < 400), `to_dict()` (canonical wire JSON), `summary()`. Class methods `Flow.from_dict(data)`, `Flow.from_json(text)`.

Original message sizes are `*_body_size`; captured bytes are `*_body` and marked by `*_body_truncated` when limited by `max_body_bytes`. Raw wire bytes are preserved in JSON as `body_base64`; `body_json` appears only when complete and parseable. Proxy-side failures have `status=None`, `error` set, and response `None`.

## Errors

`ToolError` has `code`, `message`, optional `details` dict, and `to_dict()` → `{"error":{"code","message","details"?}}`. CLI maps `timeout` to exit 124 and other `ToolError`s to exit 1. Common codes: `service_unavailable`, `service_not_configured`, `unauthorized`, `invalid_arguments`, `unknown_tool`, `no_active_session`, `session_not_found`, `flow_not_found`, `source_conflict`, `file_not_found`, `invalid_capture_file`, `replay_failed`, `timeout`.

Other exported exceptions: `ProxyLoomError`, `ProxyNotRunningError`, `ProxyAPIError`, `FlowWaitTimeout`, `DaemonError`, `DaemonAlreadyRunning`, `DaemonStartError` (legacy v1 classes kept for compatibility).

## MCP server objects

`MCPServer(service: ServiceClient)` exposes `handle_message(message)` and `serve_stdio(stdin=None, stdout=None)`. `initialize` negotiates MCP revisions `2025-11-25` or `2025-06-18`; `tools/list` and `tools/call` return standard MCP results with `content[0].text` JSON plus `structuredContent`. Tool errors use `isError: true`; unknown tools/methods are JSON-RPC errors. `tools/list`, `initialize`, and `ping` work without a running service; tool calls that need the service return `isError: true` with `service_unavailable`.

## Legacy v1 SDK (compatibility only)

```python
from proxyloom import Proxy, ProxyClient, FlowWaitTimeout, ProxyAPIError
```

- `Proxy(...)` manages its own detached v1 daemon (`python -m proxyloom run`) and state (`server.json`), with methods `start/stop/url/env()/flows/get/clear/replay/wait_for/export`. Its control API is the old REST surface (`/flows`, `/replay`, `/shutdown` on a second loopback port).
- `ProxyClient(home=...)` attaches to that v1 daemon. It is **not** a client for the v2 `serve` API; use `ServiceClient` or `Workspace` for v2.
- These classes remain useful for existing v1 code. New applications should use `Workspace` and `ToolError`.
