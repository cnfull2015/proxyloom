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
| 工具契约 | `tool_specs.py` | 25 个工具的 JSON Schema、描述、annotations、参数校验（含数组 items）、`ToolError`；MCP/SDK/CLI 共用 |
| 通用工具层 | `operations.py` | `OperationService`：纯 Python 会话与 Sunny 会话注册/生命周期、Flow 与 Sunny 事件查询/等待/导出、离线文件读取、CA、active session 选择、并发与错误映射 |
| 内嵌会话 | `session.py` | `ProxySession`：在独立 asyncio 线程中运行 `ProxyEngine`+`FlowStore`，提供同步 start/stop/replay/next_flow；支持共享根 CA 与独立 journal |
| 代理引擎 | `proxy.py`, `httpio.py` | HTTP/1.1 正向代理、CONNECT 隧道、HTTPS MITM、重放执行；严格头/体解析；Flow 构造 |
| Sunny Full 后端 | `sunny_backend.py`, `sunny_store.py`, `src/SunnyNet/` | 懒加载官方 SunnyNet Full v1.5.2 SDK：六类原生回调的全协议快照、hold/超时、脚本控制、全量官方 Python API 桥接；独立 `se_` 事件存储与 NDJSON journal。随包校验 Windows x64 Full DLL；官方 MIT 许可与本地兼容修正见 `src/SunnyNet/PROXYLOOM_VENDOR.md` |
| 数据 | `models.py`, `store.py`, `export.py` | `Flow` 模型与 wire 映射、统一 `filter_flows`、有界内存 + NDJSON journal、监听器、JSON/NDJSON/HAR 序列化 |
| 长生命周期服务 | `service_server.py`, `service_runtime.py` | Tool HTTP API（loopback + Bearer）、服务状态文件、隔离启动/停止、后台 `start` 辅助 |
| 客户端传输 | `service_client.py` | 配置发现（arg/env/.env/service.json/token）、`ServiceClient`：每个操作一个 HTTP 请求，统一 `ToolError` |
| MCP 适配 | `mcp.py` | 零依赖 MCP stdio Server（2025-06-18 / 2025-11-25 经典协议），每请求线程并发，工具调用转发到服务 |
| 一次性 CLI | `cli.py` | `serve/start/status/stop/mcp/tools/proxy/flows/ca/sunny`；普通命令处理一次请求、打印、退出；旧 `run` 兼容保留 |
| Python SDK | `workspace.py` | `Workspace`：`ServiceClient` 的薄封装，返回 Flow / dict 或 Sunny 事件/结果；`call_tool` 可直达未来工具；`call_sunny` 全量桥接 |
| Node.js SDK | `sdk/nodejs/` | 零 npm 依赖、Node 18+ 的异步 `Workspace`/`ServiceClient`（ESM + CommonJS + `.d.ts`），通过同一 Tool HTTP API 暴露代理、Flow、Sunny 会话/事件/脚本/全量桥接；不在 Node 内加载原生 DLL |
| v1 兼容层 | `server.py`, `control.py`, `daemon.py`, `client.py` | v1 `ProxyServer`/控制 REST/`Proxy`/`ProxyClient` 原样保留；仅旧 SDK 和 `proxyloom run` 使用 |

入口层不包含代理协议或业务逻辑：MCP 参数经 `ToolError`/`ToolCallResult` 映射，CLI 只做选项解析/人类可读渲染/退出码，SDK 只做类型转换。新增一个能力时，在 `operations.py` + `tool_specs.py` 添加 handler 和 schema，CLI 的 `tools call`、MCP 与 SDK 的 `call_tool` 自动可用；再按需为某个入口加专用命令或便捷方法即可。

## 会话模型

- `proxyloom serve` 默认创建一个代理会话（`--no-default-proxy` 可禁用）；`proxy_start` 工具可创建额外会话。默认端口 `8080`，额外会话默认 `port=0` 自动分配。
- 每个会话由 `ProxySession` 在独立 asyncio 线程中运行，拥有自己的 `FlowStore` 与 `session_dir = <home>/sessions/<session_id>`。
- 根状态目录 `<home>` 保存共享 CA（`ca/`）、token、`service.json`；`--https` 会话的 CA 在多次会话/重启间复用，客户端只需信任一次。
- 最近启动的会话为 active；`flows_*` 未指定 `session_id` 时作用于 active。停止 active 后回退到最近启动的剩余会话。
- `service` 进程生命周期内会话存在；重启服务不继承活动会话。每个会话的 `journal_path` 是 NDJSON 持久记录，可用于离线 `-r/--read-flows`。
- 请求由服务转给工具层时通过工作线程执行，所以 `flows_wait` 的阻塞不会挡住其它 API 请求。
- **Sunny 会话独立于 ProxySession**：`SunnySession` 在服务进程内直接持有官方 `SunnyNet` 原生实例（Windows x64 DLL）；会话 id 为 `ss_...`，事件 id 为 `se_...`，每个会话目录下 journal 为 `sunny_events.ndjson`。`sunny_active_id` 与纯 Python `active_id` 独立；`sunny_*` 未指定 session 时使用活动 Sunny 会话。原生回调在 C 线程进入 Python：快照在回调内同步读取，事件进入有界存储后返回；启用 hold 时回调在工作线程等待 `sunny_event_release`，超时自动继续。服务 shutdown 同时停止两类会话并释放 hold。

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

## SunnyNet Full 后端摘要（v2.1）

- 官方 SDK 由 `src/SunnyNet/` 提供，原生库仅在首次 Sunny 工具调用时懒加载（Windows x64 随包 Full DLL）；未使用 `sunny_*` 时不会加载 DLL。`sunny_catalog` 映射 10 个官方类（186 个公共方法）与 4 个工具模块（18 个函数）；`sunny_call` 覆盖 session、event（event/request/response）、object（CertManager/SunnyHTTPClient/Queue）与四个工具模块。`set_callback` 由 ProxyLoom 持有（外部调用被拒绝），`start`/`stop` 经 ProxyLoom 生命周期。
- 六类官方回调全部注册并保存快照：HTTP（request/response/error，含 headers/cookies/body）、WebSocket/WSS（connection_success/send/receive/close + 帧类型/数据）、TCP（about/ok/send/receive/close + 地址/数据）、UDP（send/receive/closed + 地址/数据）、脚本日志、脚本代码。WSS 在 v1.5.2 下 URL 可能是 `https://...`；后端以 `https://`/`wss://` 判定 `protocol=wss, secure=true`。
- 事件有界内存（`max_events`）+ 每会话 NDJSON journal；快照中请求/响应/帧存储有 `max_body_bytes` 截断标记，转发不受存储截断影响；`flows_*` 与 `sunny_events_*` 是两套模型/存储，不混用。`events_export` 仅 JSON/NDJSON，无离线导入；HAR 仅 Flow。
- 官方 Full 脚本引擎保持启用（`script_supported=true`）：`sunny_script_set`、`set_script_page`、日志/代码回调事件。证书安装、系统代理、进程/驱动（Proxifier/NFAPI/TUN）仅在显式参数/调用下执行，需管理员权限。
- 验证范围：Windows x64 上端到端覆盖 HTTP、HTTP hold 修改/超时、WS/WSS、TCP 捕获/主动发送、脚本控制、SDK 对象/工具/目录与 CLI；UDP 回调映射由伪原生事件测试，真实 UDP/驱动/TUN/进程捕获需管理员且本非管理员环境未实测。其它平台 Full 库在官方存档中存在但未随本轮包验证；非 Windows 原生测试显式 skip。

## 安全边界

- 服务 API 永远绑定 `127.0.0.1`；代理默认 `127.0.0.1`，会话 `host` 参数可改但风险自负。
- 状态目录包含 token、私钥、抓包正文；需保护。`generate` CA 不会自动安装进信任库。`--insecure-upstream` 只用于已授权本地测试。
- 浏览器/CORS/多租户/远程 MCP 均不在范围内；服务是单机单用户调试工具。
- 纯 Python 会话不实现 HTTP/2、HTTP/3、WebSocket/Upgrade、SOCKS、透明捕获、按进程/PID 捕获、UDP、Brotli 文本解码；WebSocket/WSS、TCP、UDP、脚本与进程/驱动等能力由独立的 `sunny_*` Full 后端会话按其官方 API/驱动条件提供，HTTP/3/SOCKS 代理接入不在本次已验证范围。Full 原生会话的 `install_cert`/`set_ie_proxy`/驱动/脚本是显式强权限动作；服务 token 持有人可读取敏感 Sunny 事件并调用 `sunny_call`，需保护状态目录。

## 扩展点

1. 在 `tool_specs.py` 增加 `ToolSpec` 与 JSON Schema（含 annotations）。
2. 在 `operations.py` 增加 `_tool_<name>`，必要时增加会话/引擎能力。
3. 自动获得：`/v1/tools`、`/v1/tools/<name>`、MCP `tools/list`/`tools/call`、CLI `tools list`/`tools call`、SDK `Workspace.call_tool`。需要更好的人机体验时，再在 CLI 添加专用子命令、在 `Workspace` 添加薄方法。
4. 为契约和端到端流程添加测试；更新 `docs/control-api.md`、技能参考和 CHANGELOG。
