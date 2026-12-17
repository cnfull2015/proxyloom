# 架构与实现说明（v2.0）

ProxyLoom v2 按“**一个通用工具层，多个薄入口**”组织，目标是让 Agent、脚本和自研应用共享同一套稳定能力。

```text
                         ┌──────────────────────────┐
                         │   proxyloom serve        │
                         │  (long-running, 1 user)  │
                         │                          │
  MCP stdio adapter ────►│  Tool HTTP API (127.0.0.1:18788)
  (proxyloom mcp)        │        │                 │
                         │        ▼                 │
  one-shot CLI ─────────►│  OperationService        │
  (proxyloom ...)        │  (common tool layer)     │
                         │        │                 │
  Python Workspace SDK ─►│        ▼                 │
  (ServiceClient)        │  ProxySession(s)         │
                         │  ProxyEngine / FlowStore │
                         │  CA / journals / sessions│
                         └──────────────────────────┘
                                     │
                                     ▼
                             upstream HTTP/HTTPS
```

## 分层

| 层 | 模块 | 责任 |
| --- | --- | --- |
| 工具契约 | `tool_specs.py` | 11 个工具的 JSON Schema、描述、annotations、参数校验、`ToolError`；MCP/SDK/CLI 共用 |
| 通用工具层 | `operations.py` | `OperationService`：会话注册/生命周期、Flow 查询/等待/重放/导出、离线文件读取、CA、active session 选择、并发与错误映射 |
| 内嵌会话 | `session.py` | `ProxySession`：在独立 asyncio 线程中运行 `ProxyEngine`+`FlowStore`，提供同步 start/stop/replay/next_flow；支持共享根 CA 与独立 journal |
| 代理引擎 | `proxy.py`, `httpio.py` | HTTP/1.1 正向代理、CONNECT 隧道、HTTPS MITM、重放执行；严格头/体解析；Flow 构造 |
| 数据 | `models.py`, `store.py`, `export.py` | `Flow` 模型与 wire 映射、统一 `filter_flows`、有界内存 + NDJSON journal、监听器、JSON/NDJSON/HAR 序列化 |
| 长生命周期服务 | `service_server.py`, `service_runtime.py` | Tool HTTP API（loopback + Bearer）、服务状态文件、隔离启动/停止、后台 `start` 辅助 |
| 客户端传输 | `service_client.py` | 配置发现（arg/env/.env/service.json/token）、`ServiceClient`：每个操作一个 HTTP 请求，统一 `ToolError` |
| MCP 适配 | `mcp.py` | 零依赖 MCP stdio Server（2025-06-18 / 2025-11-25 经典协议），每请求线程并发，工具调用转发到服务 |
| 一次性 CLI | `cli.py` | `serve/start/status/stop/mcp/tools/proxy/flows/ca`；普通命令处理一次请求、打印、退出；旧 `run` 兼容保留 |
| Python SDK | `workspace.py` | `Workspace`：`ServiceClient` 的薄封装，返回 Flow / dict；`call_tool` 可直达未来工具 |
| v1 兼容层 | `server.py`, `control.py`, `daemon.py`, `client.py` | v1 `ProxyServer`/控制 REST/`Proxy`/`ProxyClient` 原样保留；仅旧 SDK 和 `proxyloom run` 使用 |

入口层不包含代理协议或业务逻辑：MCP 参数经 `ToolError`/`ToolCallResult` 映射，CLI 只做选项解析/人类可读渲染/退出码，SDK 只做类型转换。新增一个能力时，在 `operations.py` + `tool_specs.py` 添加 handler 和 schema，CLI 的 `tools call`、MCP 与 SDK 的 `call_tool` 自动可用；再按需为某个入口加专用命令或便捷方法即可。

## 会话模型

- `proxyloom serve` 默认创建一个代理会话（`--no-default-proxy` 可禁用）；`proxy_start` 工具可创建额外会话。默认端口 `8080`，额外会话默认 `port=0` 自动分配。
- 每个会话由 `ProxySession` 在独立 asyncio 线程中运行，拥有自己的 `FlowStore` 与 `session_dir = <home>/sessions/<session_id>`。
- 根状态目录 `<home>` 保存共享 CA（`ca/`）、token、`service.json`；`--https` 会话的 CA 在多次会话/重启间复用，客户端只需信任一次。
- 最近启动的会话为 active；`flows_*` 未指定 `session_id` 时作用于 active。停止 active 后回退到最近启动的剩余会话。
- `service` 进程生命周期内会话存在；重启服务不继承活动会话。每个会话的 `journal_path` 是 NDJSON 持久记录，可用于离线 `-r/--read-flows`。
- 请求由服务转给工具层时通过工作线程执行，所以 `flows_wait` 的阻塞不会挡住其它 API 请求。

## 配置与鉴权

`serve` 解析顺序：环境变量 > `.env`（cwd 或 `--env-file`）> 既有 `<home>/token` > 新生成随机 Token。Token 写入 `<home>/token`（0600），并随 `service.json`（0600）保存实际 API 端口、pid、默认会话 id 等。CLI/MCP/SDK 用同一 `resolve_client_config`：显式参数 > 进程环境 > `.env` > `service.json`/`token` > 默认 `http://127.0.0.1:18788`。Token 永不出现在 JSON 输出或日志中；CLI 不提供 `--token` 参数（避免进程列表/历史泄露），SDK 可显式传 token。

Tool API 除 `/health` 外全部校验 `Authorization: Bearer <token>`（`hmac.compare_digest`）。API 只绑定回环地址。

## 一次性 CLI 与其他入口的关系

- 普通 CLI 命令（`status/flows/proxy/ca/tools/mcp` 除外）每次调用：读配置 → 构造 `ServiceClient` → 发送一个 HTTP 请求（`/v1/status`、`/v1/tools` 或 `/v1/tools/<name>`）→ 输出 JSON/人类可读结果 → 立刻退出。没有守护/会话上下文保存在 CLI 进程中，不依赖 TTY；读操作可重复调用。
- MCP stdio 是 Agent 宿主持有的常驻适配进程，但本身不持有代理或 Flow 状态；每次 `tools/call` 是一个服务 HTTP 请求。它支持多个并发调用（例如等待 Flow 的同时列出会话）。
- SDK `Workspace` 是 `ServiceClient` 的薄封装；每次方法调用同样是一个工具请求。`call_tool` 可用于未来扩展。
- 唯一的 CLI 例外是生命周期管理：`serve` 本身就是长生命周期服务；`start/status/stop` 是可选的本机控制便利；`run` 是 v1 兼容。旧 `Proxy`/`ProxyClient` 仍走 v1 守护进程/控制 API，不与 v2 服务混用。

## 服务端 HTTP API 细节

- `GET /health`（无鉴权）、`GET /v1/status`、`GET /v1/tools`、`POST /v1/tools/{name}`、`POST /v1/shutdown`。
- 工具调用应答信封：`{"ok":true,"tool":name,"result":payload}` 或 HTTP 200 `{"ok":false,"tool":name,"error":{code,message,details?}}`；参数/业务错误统一 `ToolError`，MCP 映射 `isError:true`，CLI 输出到 stderr 并按 `timeout` 映射 124。
- 完整端点、Schema 与来源选择规则见 [control-api.md](control-api.md)。

## 代理引擎摘要（沿自 v1）

- 仅 HTTP/1.0、HTTP/1.1；每客户端连接一条请求后 `Connection: close`；上游连接也在每次请求后关闭。请求/响应完整缓冲（默认 max_message 16 MiB），存储正文默认截断到 1 MiB 并标记 `body_truncated`；转发不受存储截断影响。
- 请求体支持 Content-Length/chunked、100-continue；响应支持 Length/chunked/EOF、HEAD/204/304/205；跳过 interim 1xx；拒绝协议升级（501，记录错误 Flow）。
- CONNECT 默认不透明中继并计字节；`--https` 时使用本地 CA 按主机签发叶证书、终止 TLS、校验上游（系统库 + 可选 `--upstream-ca` / `--insecure-upstream`），然后使用同一 HTTP 交换逻辑并标记 `mitm=true`。
- 重放直接连原上游，不经过本地代理；`ProxyEngine.replay_flow(original)` 支持离线加载的 Flow，产生新的 `replay_of` Flow，不修改原 Flow；截断的原始请求体必须显式提供覆盖。隧道不可重放。
- 记录模型/Flow wire 格式保持 v1，仅 HAR creator 版本随 `2.0.0`；因此旧导出的 JSON/NDJSON 仍可被离线工具阅读（要求完整 Flow 对象且含 `id/kind`）。

## 安全边界

- 服务 API 永远绑定 `127.0.0.1`；代理默认 `127.0.0.1`，会话 `host` 参数可改但风险自负。
- 状态目录包含 token、私钥、抓包正文；需保护。`generate` CA 不会自动安装进信任库。`--insecure-upstream` 只用于已授权本地测试。
- 浏览器/CORS/多租户/远程 MCP 均不在范围内；服务是单机单用户调试工具。
- 不实现 HTTP/2、HTTP/3、WebSocket/Upgrade、SOCKS、透明捕获、按进程/PID 捕获、UDP、Brotli 文本解码；参考项目 `generic-sniffer` 的 WS/WSS/进程捕获能力仍由其自身提供，ProxyLoom 是独立实现，不打包 SunnyNet DLL。

## 扩展点

1. 在 `tool_specs.py` 增加 `ToolSpec` 与 JSON Schema（含 annotations）。
2. 在 `operations.py` 增加 `_tool_<name>`，必要时增加会话/引擎能力。
3. 自动获得：`/v1/tools`、`/v1/tools/<name>`、MCP `tools/list`/`tools/call`、CLI `tools list`/`tools call`、SDK `Workspace.call_tool`。需要更好的人机体验时，再在 CLI 添加专用子命令、在 `Workspace` 添加薄方法。
4. 为契约和端到端流程添加测试；更新 `docs/control-api.md`、技能参考和 CHANGELOG。
