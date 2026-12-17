# ProxyLoom

**Agent-native local HTTP/HTTPS debugging proxy: MCP + stateless one-shot CLI + shared tool layer + portable Skills + Python SDK.**

[中文](README.md) · [MCP guide](docs/mcp.md) · [Agent integration](docs/agent-integration.md) · [Tool API](docs/control-api.md) · [SDK](docs/sdk.md)

ProxyLoom v2 is a long-running local service with thin clients:

| Form | Lifetime | Purpose |
| --- | --- | --- |
| `proxyloom serve` | long-running | Owns proxy sessions, flows, journals, HTTPS CA and the loopback Tool HTTP API |
| MCP stdio (`proxyloom mcp`) | per host connection | Forwards 11 MCP tools to the service; restart-safe adapter |
| One-shot CLI (`proxyloom ...`) | one process per command | Reads env/.env/`service.json`, calls the service, prints JSON/text, exits — repeatable and TTY-free |
| Python `Workspace` SDK | in-process thin client | One HTTP tool request per method call |

## Install

```bash
git clone https://github.com/cnfull2015/proxyloom.git
cd proxyloom
python -m pip install -e ".[mitm]"   # omit [mitm] for HTTP + CONNECT only
proxyloom --version
```

Requires Python 3.11+. Base core has no third-party runtime dependencies. Wheels and source archives are attached to [Releases](https://github.com/cnfull2015/proxyloom/releases/tag/v2.0.0).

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

The adapter speaks classic MCP revisions `2025-11-25` and `2025-06-18` on newline-delimited JSON-RPC stdio. It exposes 11 tools: `proxy_start/list/stop`, `flows_list/get/wait/replay/clear/export`, `ca_show/init`. Tool calls are concurrent and forwarded to the local service; `initialize`/`tools/list`/`ping` work even if the service is temporarily unavailable. See [docs/mcp.md](docs/mcp.md).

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

## HTTPS

Default CONNECT is an opaque tunnel (metadata + byte counts). Opt in to HTTPS body interception with `serve --https`/`start --https` or `proxy start --https --port 0`; read `ca_cert` from the session or `ca show`. Trust that CA only in test clients (Python `ssl.create_default_context(cafile=...)`, OpenSSL curl `--cacert`, Node `NODE_EXTRA_CA_CERTS`). ProxyLoom never installs the CA into OS/browser trust stores. Upstream TLS verification is on by default; `--upstream-ca` adds a private CA bundle, and `--insecure-upstream` is for controlled local testing only. Full details: [docs/https-mitm.md](docs/https-mitm.md).

## Scope and limitations

- HTTP/1.0 and HTTP/1.1 forward proxy + CONNECT tunnels; opt-in HTTPS MITM; no HTTP/2, HTTP/3, WebSocket/Upgrade (returns 501), SOCKS, transparent interception, UDP, or process-targeted capture.
- Requests/responses are buffered; defaults are 16 MiB max message and 1 MiB stored body per direction; truncation flags are authoritative. Each session keeps the latest `max_flows` (default 1000) in memory.
- Loopback single-user model: API always `127.0.0.1` with bearer token; no CORS/TLS/multi-tenant. MCP supports classic protocol revisions only (not the 2026-07-28 stateless revision).
- Flow data and state can contain secrets. Only intercept authorized traffic, never commit `.env`, `service.json`, `token`, captures, or CA private keys.

## Test

```bash
python -m unittest discover -s tests -v
```

MIT licensed. Full Chinese documentation is in [README.md](README.md).
