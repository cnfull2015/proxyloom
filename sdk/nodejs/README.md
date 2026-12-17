# ProxyLoom Node.js SDK

Zero-dependency thin Node.js client for the local **ProxyLoom** Tool HTTP API. Requires **Node.js 18+** (global `fetch`, `AbortController`, `node:http`); CommonJS and ESM are both supported, with TypeScript declarations.

This is a local-service SDK: it talks to a running `proxyloom serve` / `proxyloom start` (HTTP, normally `http://127.0.0.1:18788`, Bearer token). It does **not** embed a second native SunnyNet binding. Starting a Sunny session through this SDK uses the bundled Windows x64 Full SDK inside the ProxyLoom service, so Node gets HTTP/WS/WSS/TCP/UDP/script events, holds, scripts and the full official Python API bridge through the same authenticated tools as Python/MCP/CLI.

## Install from this repository

```bash
npm install ./sdk/nodejs
# or in this repository: import / require ./sdk/nodejs directly
```

The package is also attached to the [v2.1.0 release](https://github.com/cnfull2015/proxyloom/releases/tag/v2.1.0) as a `.tgz` (if npm registry publishing is not desired, install the tgz or local directory). No npm packages are downloaded at runtime.

## Configuration

Same discovery as Python/CLI/MCP: explicit options → process env → `.env` (cwd or explicit `envFile`) → `<home>/service.json` + `<home>/token` → defaults.

- `home` / `PROXYLOOM_HOME` (default `~/.proxyloom`)
- `apiUrl` / `PROXYLOOM_API_URL` (default from `service.json`, otherwise `http://127.0.0.1:18788`)
- `token` / `PROXYLOOM_TOKEN` / `<home>/service.json` / `<home>/token`
- `envFile` / `PROXYLOOM_ENV_FILE`
- `timeoutMs` (default `30000`) or `timeout` in seconds

Keep tokens out of source, logs, and command history. The CLI never accepts `--token`; in Node prefer environment variables or the state directory.

## Quick start

```js
import { Workspace, ToolError } from 'proxyloom';

const ws = new Workspace({ home: '.proxyloom-dev' }); // service already running

try {
  const session = await ws.startProxy({ port: 0 });
  try {
    // Route the authorized test client through session.proxy_url.
    const flow = await ws.waitForFlow({
      sessionId: session.session_id, afterId: 'f_000000', method: 'POST', timeout: 10,
    });
    console.log(flow.status, flow.response?.body_json);

    const replay = await ws.replayFlow(flow.id, {
      sessionId: session.session_id, body: Buffer.from('probe'),
    });
    console.log(replay.id, replay.replay_of, replay.status);
    const exported = await ws.exportFlows({ sessionId: session.session_id, format: 'json' });
    console.log(exported.count);
  } finally {
    await ws.stopProxy(session.session_id);
  }
} catch (err) {
  if (err instanceof ToolError) console.error(err.code, err.message);
  else throw err;
}
```

CommonJS:

```js
const { Workspace, ToolError } = require('proxyloom');
```

All methods are async. Domain/tool errors are rejected as `ToolError` with `.code`, `.message`, optional `.details`, and `.toJSON()`. `ws.service` is a lower-level `ServiceClient` (`health`, `isRunning`, `status`, `listTools`, `callTool`, `shutdown`).

## SunnyNet Full (Windows x64 service-side native bundle)

```js
import { Workspace } from 'proxyloom';

const ws = new Workspace();
const sunny = await ws.startSunny({ port: 0, holdProtocols: [], maxEvents: 5000 });
try {
  console.log(sunny.sdk_version, sunny.engine_version, sunny.script_supported); // 1.5.2 2026-12-02 true

  // Route the authorized client through sunny.proxy_url (HTTP/WS/WSS/TCP/UDP...)
  // Then inspect all-protocol events:
  const response = await ws.waitForSunnyEvent({
    sessionId: sunny.session_id, eventType: 'response', afterId: 'se_000000', timeout: 10,
  });
  console.log(response.id, response.protocol, response.status, response.response?.body_json);

  const full = await ws.getSunnyEvent(response.id, { sessionId: sunny.session_id });
  const all = await ws.listSunnyEvents({ sessionId: sunny.session_id, protocol: 'http', limit: 100 });
  const page = await ws.sunnyEventsPage({ sessionId: sunny.session_id, protocol: 'wss', full: false });
  const catalog = await ws.sunnyCatalog(sunny.session_id); // 186 public class methods + 18 module functions
  console.log(all.length, page.total, catalog.classes.session.methods.length);

  const exported = await ws.exportSunnyEvents({ sessionId: sunny.session_id, format: 'ndjson' });
  console.log(exported.content);

  // Full scripts (trusted code only):
  await ws.setSunnyScript('// trusted Sunny Full script\n', { sessionId: sunny.session_id });

  // Call any official Python SDK method through the service bridge.
  // Buffer / Uint8Array / ArrayBuffer arguments are automatically encoded.
  const gz = await ws.callSunny('tools', 'GzipCompress', [Buffer.from('hello')], { sessionId: sunny.session_id });
  const restored = await ws.callSunny({
    target: 'tools', method: 'GzipUnCompress', args: [gz], sessionId: sunny.session_id,
  });
  console.log(restored.text);
} finally {
  await ws.stopSunny(sunny.session_id);
}
```

### Live rewriting with holds

```js
const sunny = await ws.startSunny({ port: 0, holdProtocols: ['http'], holdTimeoutMs: 5000 });
// ... send a request through sunny.proxy_url in another task/tool ...
const held = await ws.waitForSunnyEvent({
  sessionId: sunny.session_id, eventType: 'request', timeout: 5,
});
// held.held === true
await ws.callSunny('event', 'set_header', ['X-Sunny', 'modified'], {
  sessionId: sunny.session_id, eventId: held.id, objectName: 'request',
});
await ws.callSunny('event', 'set_body', [{ $bytes_text: 'changed-body' }], {
  sessionId: sunny.session_id, eventId: held.id, objectName: 'request',
});
await ws.releaseSunnyEvent(held.id, { sessionId: sunny.session_id });
// wait for the response event, mutate response status/header/body, release it too.
```

- Hold protocols: `http`, `websocket`, `wss`, `tcp`, `udp` (`websocket` covers WS/WSS). Each held event must be released once with `releaseSunnyEvent`; unreleased callbacks auto-continue at `holdTimeoutMs` and set `hold_expired: true` on the event. Event snapshots show pre-modification data.
- Value tags in `sunny_call` args: bytes `{"$bytes_text":"..."}` / `{"$bytes_base64":"..."}`, SDK object `{"$object_id":"so_..."}`. Buffers passed to `callSunny` are converted to `$bytes_base64` automatically. Returned bytes appear as `{ "$bytes_base64", "size", "text" }`. Results are JSON-safe; ctypes pointers are returned as integers.
- `callSunny(target, method, args, options)` targets: `session`, `event` (set `eventId` and `objectName: 'event'|'request'|'response'`), `object` (set `objectId` from `createSunnyObject`), `tcp_tools`, `udp_tools`, `websocket_tools`, `tools`. Object kinds: `cert_manager`, `http_client`, `queue`; a created Queue still needs the official `create` method before `push`/`pull`.
- `sunny_start` options use camelCase in JS and map to the tool's snake_case: `port`, `installCert`, `setIeProxy`, `randomJa3`, `processNames`, `processPids`, `processAll`, `driverMode`, `scriptCode`, `proxyUrl`, `proxyTimeout`, `dnsServer`, `outRouterIp`, `mustTcp`, `disableTcp`, `disableUdp`, `holdProtocols`, `holdTimeoutMs`, `maxEvents`, `maxBodyBytes`. Snake_case names are also accepted.
- Privileged options (`installCert`, `setIeProxy`, process/driver capture) and scripts are explicit opt-ins; use only with authorization and administrator rights where required. The service must be running on Windows x64 with the bundled Full DLL (other platforms return `sunny_unavailable`; pure-Python methods still work). Real UDP/process/TUN capture needs the official Sunny driver and elevation.
- Sunny events (`se_...`) are separate from pure-Python flows (`f_...`); no offline Sunny import exists. See the full [SunnyNet backend guide](../../docs/sunny.md) and [Node.js SDK guide](../../docs/nodejs.md).

## Workspace method summary

| Area | Methods |
| --- | --- |
| Generic | `callTool(name, args)`, `listTools()`, `status()` |
| Proxy sessions | `startProxy(options)`, `listProxies(sessionId?)`, `stopProxy(sessionId?)` |
| Flows | `listFlows`, `flowsPage`, `getFlow`, `waitForFlow`, `clearFlows`, `replayFlow`, `exportFlows`; `caShow`, `caInit` |
| Sunny sessions/catalog | `startSunny`, `listSunny`, `stopSunny`, `sunnyCatalog` |
| Sunny events | `sunnyEventsPage`, `listSunnyEvents`, `getSunnyEvent`, `waitForSunnyEvent`, `clearSunnyEvents`, `exportSunnyEvents` |
| Sunny actions | `setSunnyScript`, `releaseSunnyEvent`, `createSunnyObject`, `releaseSunnyObject`, `callSunny` |

Options use camelCase (`sessionId`, `afterId`, `eventType`, `holdProtocols`, etc.); snake_case also works. Flow/file/export paths are resolved locally to absolute paths (the service normally runs on loopback on the same machine). `flows` and Sunny exports retain their native JSON shapes; Node methods return plain JS objects (no Python-style typed wrapper classes).

## Tests

The integration test lives in `test/workspace.test.mjs` and uses Node's built-in `node:http`, `node:assert`, and (from the repo) a live Python ProxyLoom service. It is run by the Python test suite `tests/test_node_sdk.py`:

```bash
python -m unittest tests.test_node_sdk -v
```

Set `PROXYLOOM_NODE` if your Node binary is not on PATH, and start the service with a task-local home as in the test. No npm dependencies are installed.

MIT License; see the repository LICENSE and third-party notices for bundled SunnyNet.
