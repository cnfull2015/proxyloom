# Node.js SDK

ProxyLoom v2.1 提供零依赖的 **Node.js 18+** 薄 SDK，源码位于 [`sdk/nodejs/`](../sdk/nodejs/README.md)，提供 **ESM + CommonJS + TypeScript 声明**。它与 Python `Workspace` 一样只调用本地 `proxyloom serve` 的 Tool HTTP API（回环 + Bearer Token），因此自动获得同一套 25 个工具，包括 SunnyNet Full 全协议事件、脚本、hold 实时修改与 `sunny_call` 全量桥接。

> **不是原生 Node 绑定**：Node SDK 不在 Node 进程内加载 SunnyNet DLL。Sunny 能力来自服务端（Windows x64 随包 Full v1.5.2）；非 Windows 服务端返回 `sunny_unavailable`，纯 Python 代理工具仍可使用。

## 安装

从源码目录或发布附件安装（未发布到 npm 公共仓库）：

```bash
npm install ./sdk/nodejs
# 或直接使用 release 附件 proxyloom-2.1.0.tgz：
# npm install ./proxyloom-2.1.0.tgz
```

服务端需通过 `proxyloom serve` / `proxyloom start` 运行。Node 18+ 自带 `fetch`/`AbortController`，运行时不下载其它 npm 依赖。

## 配置发现

顺序与 Python/CLI/MCP 一致：显式选项 → 进程环境 → `.env`（当前目录或 `envFile`）→ `<home>/service.json` + `<home>/token` → 默认值。

```js
import { Workspace } from 'proxyloom';
const ws = new Workspace({ home: '.proxyloom-dev' }); // 通常零配置即可读取 service.json/token
// 或：new Workspace({ apiUrl: 'http://127.0.0.1:18788', token: process.env.PROXYLOOM_TOKEN })
```

变量：`PROXYLOOM_HOME`（默认 `~/.proxyloom`）、`PROXYLOOM_API_URL`、`PROXYLOOM_TOKEN`、`PROXYLOOM_ENV_FILE`。选项 `timeoutMs`（默认 30000）或 `timeout`（秒）。Token 不要放进源码或日志；优先 env/.env/状态目录。

## 快速开始（HTTP 代理 + Flow）

```js
import { Workspace, ToolError } from 'proxyloom';

const ws = new Workspace({ home: '.proxyloom-dev' });
const session = await ws.startProxy({ port: 0 });
try {
  // 将测试客户端指向 session.proxy_url
  const flow = await ws.waitForFlow({
    sessionId: session.session_id, afterId: 'f_000000', method: 'POST', timeout: 10,
  });
  console.log(flow.status, flow.response?.body_json);

  const replayed = await ws.replayFlow(flow.id, {
    sessionId: session.session_id, body: Buffer.from('probe'),
  });
  console.log(replayed.replay_of, replayed.status);

  const exported = await ws.exportFlows({ sessionId: session.session_id, format: 'json' });
  console.log(exported.count, JSON.parse(exported.content));
} catch (err) {
  if (err instanceof ToolError) console.error(err.code, err.message);
  else throw err;
} finally {
  await ws.stopProxy(session.session_id);
}
```

CommonJS：`const { Workspace, ToolError } = require('proxyloom');`。所有方法都是 `async`；工具错误抛 `ToolError`（`code`、`message`、可选 `details`、`toJSON()`）。`ws.service` 是底层 `ServiceClient`（`health()`/`isRunning()`/`status()`/`listTools()`/`callTool()`/`shutdown()`）。

## SunnyNet Full

```js
const sunny = await ws.startSunny({ port: 0, maxEvents: 5000 });
try {
  console.log(sunny.sdk_version, sunny.engine_version, sunny.script_supported); // 1.5.2 2026-12-02 true

  // 将获授权客户端路由到 sunny.proxy_url（HTTP/WS/WSS/TCP/UDP...）
  const event = await ws.waitForSunnyEvent({
    sessionId: sunny.session_id, eventType: 'response', afterId: 'se_000000', timeout: 10,
  });
  console.log(event.id, event.protocol, event.status, event.response?.body_json);

  const page = await ws.sunnyEventsPage({ sessionId: sunny.session_id, protocol: 'wss', full: false });
  const all = await ws.listSunnyEvents({ sessionId: sunny.session_id, protocol: 'http', limit: 100 });
  const catalog = await ws.sunnyCatalog(sunny.session_id); // 186 个类方法 + 18 个模块函数
  const exported = await ws.exportSunnyEvents({ sessionId: sunny.session_id, format: 'ndjson' });

  await ws.setSunnyScript('// trusted Full script\n', { sessionId: sunny.session_id });

  // Buffer/Uint8Array/ArrayBuffer 自动转为 $bytes_base64
  const gz = await ws.callSunny('tools', 'GzipCompress', [Buffer.from('hello')], { sessionId: sunny.session_id });
  const restored = await ws.callSunny({
    target: 'tools', method: 'GzipUnCompress', args: [gz], sessionId: sunny.session_id,
  });
  console.log(restored.text);
} finally {
  await ws.stopSunny(sunny.session_id);
}
```

### Hold 实时修改

```js
const sunny = await ws.startSunny({
  port: 0, holdProtocols: ['http'], holdTimeoutMs: 5000,
});
const held = await ws.waitForSunnyEvent({ sessionId: sunny.session_id, eventType: 'request', timeout: 5 });
// held.held === true；快照是修改前内容
await ws.callSunny('event', 'set_header', ['X-Sunny', 'modified'], {
  sessionId: sunny.session_id, eventId: held.id, objectName: 'request',
});
await ws.callSunny('event', 'set_body', [{ $bytes_text: 'changed-body' }], {
  sessionId: sunny.session_id, eventId: held.id, objectName: 'request',
});
await ws.releaseSunnyEvent(held.id, { sessionId: sunny.session_id });
// 随后 response 事件同样可 set_status_code/set_header/set_body 后 release
```

- `holdProtocols`：`http`/`websocket`/`wss`/`tcp`/`udp`（`websocket` 覆盖 WS/WSS）；每个 held 事件释放一次，未释放会在 `holdTimeoutMs` 后自动继续并标记 `hold_expired: true`。
- `callSunny(target, method, args, options)` 或 `callSunny({ target, method, args, sessionId, eventId, objectName, objectId })`。`target` 可为 `session`/`event`/`object`/`tcp_tools`/`udp_tools`/`websocket_tools`/`tools`；`objectName` 仅 `event`/`request`/`response`。
- 字节标签：`{"$bytes_text":"..."}`、`{"$bytes_base64":"..."}`、`{"$object_id":"so_..."}`；返回字节为 `{"$bytes_base64","size","text"}`。`Buffer` 实参自动编码，返回的字节对象可直接传回（如 GzipUnCompress）。
- `createSunnyObject('cert_manager'|'http_client'|'queue', {identifier})` 创建对象（Queue 还需官方 `create()` 方法再 `push/pull`），`releaseSunnyObject` 释放。
- `startSunny` 的 JS 选项用 camelCase：`installCert`、`setIeProxy`、`randomJa3`、`processNames`、`processPids`、`processAll`、`driverMode`、`scriptCode`、`proxyUrl`、`proxyTimeout`、`dnsServer`、`outRouterIp`、`mustTcp`、`disableTcp`、`disableUdp`、`holdProtocols`、`holdTimeoutMs`、`maxEvents`、`maxBodyBytes`（snake_case 也接受）。证书安装/系统代理/进程驱动/脚本是显式强权限选项；仅授权使用。实际 UDP/驱动/TUN 需管理员。
- Sunny 事件 `se_...` 与 Flow `f_...` 分开；Sunny 导出只有 JSON/NDJSON，无离线导入；详见 [sunny.md](sunny.md)。

## 方法一览

| 区域 | `Workspace` 方法 |
| --- | --- |
| 通用 | `callTool(name,args)`、`listTools()`、`status()` |
| 代理会话 | `startProxy(options)`、`listProxies(sessionId?)`、`stopProxy(sessionId?)` |
| Flows/CA | `listFlows`、`flowsPage`、`getFlow`、`waitForFlow`、`clearFlows`、`replayFlow`、`exportFlows`、`caShow`、`caInit` |
| Sunny 会话/目录 | `startSunny`、`listSunny`、`stopSunny`、`sunnyCatalog` |
| Sunny 事件 | `sunnyEventsPage`、`listSunnyEvents`、`getSunnyEvent`、`waitForSunnyEvent`、`clearSunnyEvents`、`exportSunnyEvents` |
| Sunny 动作 | `setSunnyScript`、`releaseSunnyEvent`、`createSunnyObject`、`releaseSunnyObject`、`callSunny` |

选项用 camelCase（`sessionId`、`afterId`、`eventType`、`messageType`、`outputPath` 等），同时兼容 snake_case。文件/导出路径在本地解析为绝对路径。`flows` 与 Sunny 对象都以普通 JS 对象返回。完整签名见 [`sdk/nodejs/index.d.ts`](../sdk/nodejs/index.d.ts) 与 [`sdk/nodejs/README.md`](../sdk/nodejs/README.md)。

## 测试与发布附件

- Python 测试套件中的 `tests/test_node_sdk.py` 会启动真实 ProxyLoom 服务，再用 Node 运行 `sdk/nodejs/test/workspace.test.mjs`，覆盖配置发现、代理/Flow/重放/导出、Sunny HTTP 事件/目录/脚本/全量调用，以及 ESM 与 CommonJS 导出。Node 不在 PATH 时可设置 `PROXYLOOM_NODE` 为 Node 18+ 可执行文件。
- CI 的 Ubuntu/Windows 六组 Python 版本矩阵通过 `actions/setup-node@v4`（Node 20）安装 Node；Ubuntu 上 Sunny 原生部分 skip，Windows 上执行。
- 发布附件 `proxyloom-2.1.0.tgz`（Node SDK）与 Python wheel/源码包一起提供；不自动发布到 npm registry。可通过 `npm install ./sdk/nodejs` 或 tgz 本地安装。
