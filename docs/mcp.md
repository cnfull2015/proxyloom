# MCP 接入指南

ProxyLoom v2 提供零第三方依赖的 **MCP stdio Server**，作为本地 `proxyloom serve` 服务的薄适配层。它适用于支持 MCP（Model Context Protocol）的 Agent 宿主，如 Codex、WorkBuddy、DeepSeek Harness 及其它兼容客户端。不使用 MCP 的 Agent 可改用同样能力的一次性 CLI。

## 工作方式

```text
Agent host (MCP client)
   │  newline-delimited JSON-RPC 2.0 over stdio
   ▼
proxyloom mcp  (short-lived adapter process, per host connection)
   │  authenticated HTTP JSON (127.0.0.1)
   ▼
proxyloom serve  (long-lived: proxy sessions, flows, journals, CA, tool layer)
```

- `proxyloom mcp` 不直接持有代理或抓包状态；每个 `tools/call` 向本地服务发送一个带 Bearer Token 的 HTTP 请求。重启 MCP 适配器（或 Agent 重连）不会丢失正在运行的代理会话与 Flow。
- 服务未启动时，`initialize`、`ping`、`tools/list` 仍可完成（工具定义是静态的）；需要服务的工具调用会返回 `isError: true`、`error.code: "service_unavailable"`。启动 `proxyloom serve` 后重试即可。
- stdout 只用于 MCP 协议消息，日志写 stderr。不要在 `mcp` 命令上期待普通 CLI 的 `--json` 输出；该标志会被忽略，不会污染 stdout。
- MCP 适配器与 CLI/SDK 使用同一份配置发现（env/.env/`service.json`）。`--home`、`--api-url`、`--env-file` 可用于指定连接。

## 启动

先启动长生命周期服务：

```bash
proxyloom serve
# 或开发时：proxyloom start --json
```

然后在 MCP 宿主中配置一个 stdio server。

通用 JSON 配置（不同客户端的字段名可能略有差异，按客户端 MCP 设置页面调整）：

```json
{
  "mcpServers": {
    "proxyloom": {
      "command": "proxyloom",
      "args": ["mcp"]
    }
  }
}
```

Windows 上若 `proxyloom` 不在宿主 PATH 中，可使用：

```json
{
  "mcpServers": {
    "proxyloom": {
      "command": "python",
      "args": ["-m", "proxyloom", "mcp", "--home", "C:\\Users\\<you>\\.proxyloom"]
    }
  }
}
```

- **Codex**：在其 MCP server 配置（如 `config.toml` 的 `[mcp_servers.proxyloom]` 或对应版本的 MCP 设置）中配置上述命令/参数。字段名以所用 Codex 版本文档为准。
- **WorkBuddy / DeepSeek Harness**：在客户端的 MCP 服务器管理/配置文件中新增 stdio server，命令为 `proxyloom`、参数 `mcp`；或使用 Python 模块形式。客户端版本不同配置路径会变化。
- 如果你的宿主同时支持 Skills，把 `skills/proxyloom/` 导入后可让 Agent 按标准流程使用这些工具；技能也提供 CLI 兜底。

启动后可用支持 MCP 的客户端或测试脚本验证 `initialize` → `tools/list` → `tools/call`。

## 协议版本与能力

- 支持经典有状态 MCP 协议修订：**`2025-11-25`** 与 **`2025-06-18`**。`initialize` 会回显客户端请求的这两个版本之一；其它版本（包括未知未来版本）会协商返回 `2025-11-25`，由客户端决定是否继续。
- 仅声明 `tools` 能力（`{"tools":{"listChanged":false}}`），不提供 resources、prompts、sampling、elicitation、logging、任务或 HTTP 传输。
- 传输为 MCP stdio：每条消息是一行 UTF-8 JSON-RPC 2.0，不允许嵌入换行。不支持 JSON-RPC batch 数组（返回 `-32600`）。
- 服务端支持并发的 `tools/call`：每个请求在独立工作线程中处理，因此长时间的 `flows_wait` 不会阻塞 `proxy_list` 等其它调用；响应可以乱序到达，通过 JSON-RPC `id` 关联。
- 不实现 2026-07-28 的无状态核心（stateless core / header routing 等）；需要它的宿主请使用仍支持经典 `initialize` 的传输/设置，或使用一次性 CLI/SDK。

协议方法：

| 方法 | 行为 |
| --- | --- |
| `initialize` | 返回 `protocolVersion`、`capabilities.tools`、`serverInfo`（name=`proxyloom`）、`instructions`（简要工作流）。 |
| `notifications/initialized` | 通知，无响应；标记会话已初始化。 |
| `ping` | 返回 `{}`。 |
| `tools/list` | 返回 25 个工具（见下），每个包含 `name`、`title`、`description`、`inputSchema`、`annotations`；不分页。 |
| `tools/call` | 参数 `{name, arguments}`。成功时返回 `content:[{type:"text",text:<JSON>}]`、`structuredContent:<result>`、`isError:false`。工具/参数/业务错误返回 `isError:true`，`structuredContent` 为 `{"error":{"code","message","details"?}}`。未知工具返回 JSON-RPC `-32602`。 |
| 未知请求 | JSON-RPC `-32601 Method not found`。通知没有响应。 |

标准 JSON-RPC 错误码：`-32700` 解析错误、`-32600` 无效请求、`-32601` 方法不存在、`-32602` 参数错误、`-32603` 内部错误。工具执行错误按 MCP 约定放在 `result.isError` 中，而不是 JSON-RPC error。

## 工具列表

| 工具 | 用途 |
| --- | --- |
| `proxy_start` | 启动一个内嵌代理会话，返回 `session_id`、`proxy_url` 等。可选 `host`、`port`（默认 0 自动分配）、`https`、`upstream_ca_file`、`insecure_upstream`、`max_body_bytes`、`max_message_bytes`、`max_flows`、`timeout`。 |
| `proxy_list` | 列出活动会话及统计；可选 `session_id` 只查看一个。 |
| `proxy_stop` | 停止指定或当前活动会话，返回最终信息；NDJSON 日志保留在磁盘。 |
| `flows_list` | 查询活动会话或离线文件中的 Flow 摘要/完整对象；过滤 `kind/method/host/status/path/search/replay_of`，`limit` 1..5000，`full` 默认 false。 |
| `flows_get` | 按 `flow_id` 返回一条完整 Flow（请求/响应、base64 原始体、解码文本/JSON、截断标记、错误）。 |
| `flows_wait` | 等待活动会话中出现匹配 Flow（`after_id`、过滤、`timeout`）。由服务阻塞执行，不阻塞其它工具。 |
| `flows_replay` | 重放 HTTP Flow，可覆盖 `headers`（值 null 表示删除）以及 `body_text` 或 `body_base64` 二选一；返回带 `replay_of` 的新 Flow。 |
| `flows_clear` | 清空活动会话内存并截断其 NDJSON 日志。 |
| `flows_export` | 导出 `json` / `ndjson` / `har`；不传 `output_path` 时在 `content` 返回文本，传时写入服务机上的路径并返回 `path`。 |
| `ca_show` | 查看本地 HTTPS CA 是否存在、证书/私钥路径、SHA-256 指纹。 |
| `ca_init` | 如不存在则创建本地 CA（需要安装 `cryptography`）。不会安装进系统信任库。 |
| `sunny_start` / `sunny_list` / `sunny_stop` | 启动/查看/停止 SunnyNet Full v1.5.2 原生会话（默认自动回环端口；可显式开启脚本、hold、进程/驱动、证书安装、系统代理等）。 |
| `sunny_events_list` / `sunny_event_get` / `sunny_events_wait` / `sunny_events_clear` / `sunny_events_export` | 查询/读取/等待/清空/导出全部 Sunny 事件：HTTP、WebSocket/WSS、TCP、UDP、script。等待在工作线程阻塞，不阻塞其它工具。 |
| `sunny_script_set` | 设置 Full 脚本代码（可选 script page），记录脚本事件。 |
| `sunny_event_release` | 放行被 hold 的 Sunny 回调（在 `sunny_call target=event` 完成修改后调用）。 |
| `sunny_object_create` / `sunny_object_release` | 创建/释放官方 `CertManager`、`SunnyHTTPClient`、`Queue` 对象。 |
| `sunny_call` / `sunny_catalog` | 全量官方 Python SDK 方法桥接与目录（186 个类方法、18 个模块函数）；调用 session/event/object/tools。 |

所有工具的完整 JSON Schema 可通过 `tools/list` 或 `proxyloom --json tools list` 查看。参数错误与工具错误在 MCP 中为 `isError:true`；可读的 `content[0].text` 是完整 JSON。

Sunny 工具与原有工具共用同一个工具层/鉴权/MCP 传输，但使用独立的 Sunny 会话与 `se_` 事件存储；不会出现在 `flows_*` 中。实时修改流程：`sunny_start` 配 `hold_protocols` → `sunny_events_wait` 取 held 事件 → `sunny_call target=event` 修改 → `sunny_event_release` 放行；超时会自动继续。完整参数、事件字段、值标签与平台/安全边界见 [sunny.md](sunny.md)。

### 来源选择（在线/离线）

- `flows_list`、`flows_get`、`flows_export`：提供 `session_id`（在线）或 `file`（离线 ProxyLoom JSON/NDJSON 抓包文件），不能同时提供；都不提供时使用活动会话。`proxy_start` 的默认会话 / 新会话使“当前活动会话”通常无需显式指定。
- `flows_replay` 比较特殊：**仅 `file`** 表示从文件加载原始 Flow，用临时引擎重放，不会写入任何在线会话；**`file` + `session_id`** 表示原始 Flow 从文件加载、新 Flow 写入该在线会话；**不传 `file`** 表示从目标会话按 id 加载并写入该会话。
- MCP 的 `file` / `output_path` 路径在服务进程所在主机上解析；如果服务和 MCP 在同一台机器（通常情况），可使用绝对路径。相对路径由服务的工作目录决定。CLI 会先在本地解析成绝对路径。
- HAR 只能导出，不能作为 `file` 输入；输入不合法时返回 `invalid_capture_file`。

## 示例：完整 MCP 消息流

```json
{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25","capabilities":{},"clientInfo":{"name":"demo","version":"1.0"}}}
{"jsonrpc":"2.0","method":"notifications/initialized"}
{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}
{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"proxy_start","arguments":{"port":0}}}
```

结果示例（节选）：

```json
{
  "jsonrpc": "2.0",
  "id": 3,
  "result": {
    "content": [{"type": "text", "text": "{\"session\":{\"session_id\":\"ps_ab12cd34\",\"proxy_url\":\"http://127.0.0.1:52341\",...}}"}],
    "structuredContent": {
      "session": {
        "session_id": "ps_ab12cd34",
        "active": true,
        "proxy_url": "http://127.0.0.1:52341",
        "port": 52341
      }
    },
    "isError": false
  }
}
```

后续典型调用（通过 `proxy_url` 发送被测客户端请求后）：

```json
{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"flows_wait","arguments":{"session_id":"ps_ab12cd34","after_id":"f_000000","method":"POST","timeout":10}}}
{"jsonrpc":"2.0","id":5,"method":"tools/call","params":{"name":"flows_get","arguments":{"session_id":"ps_ab12cd34","flow_id":"f_000001"}}}
{"jsonrpc":"2.0","id":6,"method":"tools/call","params":{"name":"flows_replay","arguments":{"session_id":"ps_ab12cd34","flow_id":"f_000001","headers":{"X-Debug":"mcp"},"body_text":"probe"}}}
{"jsonrpc":"2.0","id":7,"method":"tools/call","params":{"name":"proxy_stop","arguments":{"session_id":"ps_ab12cd34"}}}
```

## 安全与限制

- MCP 适配器只连接本地服务 API；不监听端口，不接受远程 MCP 连接。需要远程/HTTP MCP 请通过本地 Agent 宿主或安全隧道另行封装（本版本不含）。
- 控制令牌来自 env/.env/`service.json`；永远不要把令牌写进 MCP 配置的 `args` 或工具参数；用环境变量或 `.env`。
- 只捕获你有权调试的流量。HTTPS 拦截必须由用户明确授权，且客户端必须信任返回的 CA 证书；ProxyLoom 不会自动安装 CA。
- 没有 MCP resources/prompts/sampling/logging/tasks；没有 `tools/list_changed` 动态通知。工具集合变更需要重启适配器（当前 25 个工具固定）。
- 纯 Python 会话范围同主文档：HTTP/1.1、无 WebSocket/Upgrade（501）、有缓冲上限、请求/响应体截断标记等；Sunny Full 会话由 `sunny_*` 工具提供 HTTP/WS/WSS/TCP/UDP/script 全量回调，但本发行版仅验证 Windows x64 且驱动/TUN 需管理员，详见 [sunny.md](sunny.md)。
