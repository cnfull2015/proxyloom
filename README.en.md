# ProxyLoom

**Agent-native local debugging proxy: pure-Python HTTP/HTTPS core plus embedded official SunnyNet Full SDK (all protocols/events), with MCP + one-shot CLI + shared tool layer + portable Skills + Python SDK.**

[中文](README.md) · [MCP guide](docs/mcp.md) · [Node.js SDK](docs/nodejs.md) · [SunnyNet Full](docs/sunny.md) · [Agent integration](docs/agent-integration.md) · [Tool API](docs/control-api.md) · [SDK](docs/sdk.md)

ProxyLoom v2 is a long-running local service with thin clients:

| Form | Lifetime | Purpose |
| --- | --- | --- |
| `proxyloom serve` | long-running | Owns proxy sessions, flows, journals, HTTPS CA and the loopback Tool HTTP API |
| MCP stdio (`proxyloom mcp`) | per host connection | Forwards all 25 MCP tools to the service; restart-safe adapter |
| One-shot CLI (`proxyloom ...`) | one process per command | Reads env/.env/`service.json`, calls the service, prints JSON/text, exits — repeatable and TTY-free |
| Python `Workspace` SDK | in-process thin client | One HTTP tool request per method call |
| Node.js SDK (`sdk/nodejs`) | in-process thin client | Zero-dependency async Workspace/ServiceClient for Node 18+, ESM + CommonJS + TypeScript declarations; all 25 tools including Sunny Full |

## Install

```bash
git clone https://github.com/cnfull2015/proxyloom.git
cd proxyloom
python -m pip install -e ".[mitm]"   # omit [mitm] for HTTP + CONNECT only
proxyloom --version
```

Requires Python 3.11+. Base core has no third-party runtime dependencies. Wheels and source archives are attached to [Releases](https://github.com/cnfull2015/proxyloom/releases/tag/v2.1.0).

**v2.1.0** bundles the official **SunnyNet Full SDK v1.5.2** (Windows x64 native DLL + official Python wrapper, MIT) as an optional backend. Pure-Python sessions remain available on all platforms without loading SunnyNet; non-Windows native Sunny tests skip and no native library is bundled for those platforms in this release.

For Node.js applications (Node 18+, no runtime npm dependencies): `npm install ./sdk/nodejs` or install the `proxyloom-2.1.0.tgz` release asset. See [docs/nodejs.md](docs/nodejs.md) and [`sdk/nodejs/README.md`](sdk/nodejs/README.md).

## Quick start

Terminal 1 / service manager:

```bash
proxyloom serve
# Tool API: http://127.0.0.1:18788 (loopback + Bearer token)
# Default proxy session: http://127.0.0.1:8080
```

Terminal 2 / Agent (every command is a new stateless process):

```bash
curl --proxy http://127.0.0.1:8080 http://127.0.0.1:9000/api/items
proxyloom --json flows list --limit 5
proxyloom --json flows get f_000001
proxyloom --json flows replay f_000001 --header "X-Debug: agent" --body '{"probe":true}'
proxyloom flows export capture.har --format har

# SunnyNet Full backend (Windows x64): HTTP, WS/WSS, TCP, UDP, script events
proxyloom --json sunny start
proxyloom --json sunny events list --limit 20
proxyloom sunny catalog --json
proxyloom --json sunny stop
```

Local convenience: `proxyloom --json start --api-port 0 --proxy-port 0` launches `serve` detached and waits until ready; `proxyloom status --json` checks it (exit 3 if not running); `proxyloom stop` stops it.

## Configuration

Discovery order: explicit option/argument → process env → `.env` (cwd or `--env-file`) → `<home>/service.json` + `<home>/token` → defaults. Variables: `PROXYLOOM_API_URL` (default `http://127.0.0.1:18788`), `PROXYLOOM_TOKEN`, `PROXYLOOM_HOME` (default `~/.proxyloom`), optional `PROXYLOOM_ENV_FILE`. `serve` writes `service.json`, `token`, and per-session journals under `<home>` with private permissions; tokens are never printed or accepted as CLI flags. See [docs/cli.md](docs/cli.md) and [README.md](README.md) (Chinese, full docs).

## MCP

Start `proxyloom serve`, then configure an MCP stdio server:

```json
{"mcpServers":{"proxyloom":{"command":"proxyloom","args":["mcp"]}}}
```

Windows / module form: `{"command":"python","args":["-m","proxyloom","mcp","--home","C:\\work\\proxyloom-state"]}`.

The adapter speaks classic MCP revisions `2025-11-25` and `2025-06-18` on newline-delimited JSON-RPC stdio. It exposes 25 tools: the original 11 (`proxy_start/list/stop`, `flows_list/get/wait/replay/clear/export`, `ca_show/init`) plus 14 Sunny Full tools (`sunny_start/list/stop`, `sunny_events_list/event_get/events_wait/events_clear/events_export`, `sunny_script_set`, `sunny_event_release`, `sunny_object_create/release`, `sunny_call`, `sunny_catalog`). Tool calls are concurrent and forwarded to the local service; `initialize`/`tools/list`/`ping` work even if the service is temporarily unavailable. See [docs/mcp.md](docs/mcp.md).

## One-shot CLI and offline files

`proxyloom --home DIR --json flows list -r capture.json`, `flows get -r capture.json f_000001`, and `flows replay -r capture.json f_000001 --body ...` read ProxyLoom JSON exports or NDJSON full-Flow captures. HAR is export-only. Online tools target the active session unless `--session ID` is passed. `proxyloom --json tools list` / `tools call NAME --args JSON` expose the common tool layer directly. Every command maps to one service tool call (except `serve`/lifecycle helpers/`version`).

## Python SDK

```python
from proxyloom import Workspace

ws = Workspace(home=".proxyloom-dev")          # service already running
session = ws.start_proxy(port=0)
try:
    # route your client through session["proxy_url"]
    flow = ws.wait_for_flow(method="POST", after_id="f_000000", timeout=15)
    print(flow.status, flow.response_json)
    new_flow = ws.replay_flow(flow.id, headers={"X-Debug": "sdk"}, body=b"probe")
finally:
    ws.stop_proxy(session["session_id"])
```

`Workspace` is a thin `ServiceClient` wrapper; every method is one tool HTTP request and raises `ToolError` on failure. Legacy v1 `Proxy`/`ProxyClient` classes and the v1 `proxyloom run` daemon remain available for compatibility (see [docs/sdk.md](docs/sdk.md)).

Node.js has a parallel `Workspace`/`ServiceClient` implementation under [`sdk/nodejs/`](sdk/nodejs/README.md) with async camelCase methods (`startProxy`, `waitForFlow`, `replayFlow`, `startSunny`, `waitForSunnyEvent`, `callSunny`, ...), environment/state-directory discovery, ESM/CommonJS entry points, and `.d.ts` declarations. It is a thin client to the same live service; `Buffer`/`Uint8Array` call arguments are base64-tagged for you. See [docs/nodejs.md](docs/nodejs.md).

Sunny methods: `start_sunny/list_sunny/stop_sunny`, `list_sunny_events/sunny_events_page/get_sunny_event/wait_for_sunny_event/clear_sunny_events/export_sunny_events`, `set_sunny_script`, `release_sunny_event`, `create_sunny_object/release_sunny_object`, `call_sunny`, `sunny_catalog`. `call_sunny` base64-tags Python `bytes` arguments automatically.

## SunnyNet Full backend

`sunny_start` starts an independent embedded native SunnyNet Full engine. It captures HTTP request/response/error, WebSocket/WSS connection_success/send/receive/close (text/binary/close/ping/pong/invalid), TCP about/ok/send/receive/close, UDP send/receive/closed, and script log/code/set events. Events have `se_` ids and are journaled as `sunny_events.ndjson` under the session directory.

- `hold_protocols` (http/websocket/wss/tcp/udp) pauses native callbacks up to `hold_timeout_ms`; `sunny_events_wait` exposes held events, `sunny_call target=event object=request|response|event` performs official mutations, and `sunny_event_release` continues the callback. Timeout automatically continues the traffic and marks `hold_expired`.
- `sunny_catalog` lists the complete official Python SDK surface (186 public class methods across 10 classes plus 18 module functions). `sunny_call` reaches session methods, event objects, `tcp_tools`/`udp_tools`/`websocket_tools`/`tools`, and auxiliary objects from `sunny_object_create` (`CertManager`, `SunnyHTTPClient`, `Queue`).
- Full script editing: `sunny_script_set` wraps official `set_script_code` / optional `set_script_page` and records script callbacks. `install_cert`, `set_ie_proxy`, process names/PIDs/all, and driver modes (Proxifier/NFAPI/TUN) are explicit opt-in, may require administrator privileges, and fail clearly when unavailable.
- Scope of “full”: the official Full v1.5.2 native engine + the complete official Python wrapper surface (186 public class methods + 18 module functions) + all six callback families. Raw C exports not wrapped by the official Python SDK (e.g. Redis/WebP/WebSocket-client/GoMap helpers), and the C#/C++/Java wrappers, are not bridged by `sunny_call`.
- Pure-Python `flows_*` tools and Sunny `sunny_*` tools use separate stores; Sunny export is JSON/NDJSON only (not HAR). See the detailed [SunnyNet Full guide](docs/sunny.md) (Chinese).

## HTTPS

Default CONNECT is an opaque tunnel (metadata + byte counts). Opt in to HTTPS body interception with `serve --https`/`start --https` or `proxy start --https --port 0`; read `ca_cert` from the session or `ca show`. Trust that CA only in test clients (Python `ssl.create_default_context(cafile=...)`, OpenSSL curl `--cacert`, Node `NODE_EXTRA_CA_CERTS`). ProxyLoom never installs the CA into OS/browser trust stores. Upstream TLS verification is on by default; `--upstream-ca` adds a private CA bundle, and `--insecure-upstream` is for controlled local testing only. Full details: [docs/https-mitm.md](docs/https-mitm.md).

## Scope and limitations

- **Pure-Python sessions:** HTTP/1.0 and HTTP/1.1 forward proxy + CONNECT tunnels; opt-in HTTPS MITM; no HTTP/2, HTTP/3, WebSocket/Upgrade (returns 501), SOCKS, transparent interception, UDP, or process-targeted capture. Use `sunny_start` for the SunnyNet Full backend's protocols/events.
- **SunnyNet Full sessions:** all public Sunny callbacks/events and official Python SDK APIs, verified end-to-end for HTTP, WS/WSS and TCP; real UDP/process/TUN capture requires an elevated Sunny driver/TUN and was not runnable in the non-elevated build environment (UDP callback mapping is unit-tested). Native runtime is bundled/validated for Windows x64 only. See [docs/sunny.md](docs/sunny.md).
- Pure-Python HTTP requests/responses are buffered; defaults are 16 MiB max message and 1 MiB stored body per direction; truncation flags are authoritative. Sunny events are capped by `max_events` and `max_body_bytes`; each session keeps its bounded in-memory window.
- Loopback single-user model: API always `127.0.0.1` with bearer token; no CORS/TLS/multi-tenant. MCP supports classic protocol revisions only (not the 2026-07-28 stateless revision).
- Flow/Sunny event data and state can contain secrets. Only intercept authorized traffic, never commit `.env`, `service.json`, `token`, captures, or CA private keys. Sunny Full certificate installation, system proxy changes, drivers and script execution are privileged opt-ins: use only with explicit authorization and clean up afterward.

## Test

```bash
python -m unittest discover -s tests -v
```

MIT licensed. Full Chinese documentation is in [README.md](README.md).
