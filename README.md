# ProxyLoom

**面向 Agent 的本地调试代理：纯 Python HTTP/HTTPS 内核 + 可选官方 SunnyNet Full SDK 全协议后端，统一 MCP + 一次性 CLI + 通用工具层 + Skills + Python SDK。**

[![CI](https://github.com/cnfull2015/proxyloom/actions/workflows/ci.yml/badge.svg)](https://github.com/cnfull2015/proxyloom/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.11%2B-3776AB)](https://www.python.org/)
[![License](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Release](https://img.shields.io/badge/release-v2.1.0-blue)](https://github.com/cnfull2015/proxyloom/releases/tag/v2.1.0)

[English](README.en.md) · [更新记录](CHANGELOG.md) · [MCP 接入](docs/mcp.md) · [Node.js SDK](docs/nodejs.md) · [SunnyNet Full](docs/sunny.md) · [Agent 集成](docs/agent-integration.md) · [Tool API](docs/control-api.md)

ProxyLoom 把一个长生命周期的本地代理服务，包装成 Agent 和应用程序都能稳定调用的工具集合。
它按“**一个通用工具层，多个薄入口**”设计，v2.0 重新对齐了架构：

| 形态 | 生命周期 | 用途 |
| --- | --- | --- |
| **`proxyloom serve`** | 长期运行 | 真正持有代理会话、Flow、journal、HTTPS CA 和本地 Tool HTTP API |
| **MCP stdio**（`proxyloom mcp`） | 会话级常驻适配器 | 让 Codex、WorkBuddy、DeepSeek Harness 等 MCP 宿主直接使用全部 25 个工具 |
| **一次性 CLI**（`proxyloom ...`） | 每次命令一个进程 | 读取 env/.env/`service.json` → 调用本地服务 → 输出 JSON/可读结果 → 返回退出码并结束；可无限次调用 |
| **Python SDK**（`Workspace`） | 进程内薄客户端 | 自研 Python 应用每次方法调用一个 HTTP 工具请求 |
| **Node.js SDK**（`sdk/nodejs`） | 进程内薄客户端 | Node 18+、零 npm 依赖、ESM/CJS + TypeScript 声明；同样访问全部 25 个工具与 Sunny Full 能力 |

“一次性”是调用模型，不是功能缩减：CLI 覆盖完整工具面（含代理会话、抓包、等待、重放、导出、离线文件、CA、通用 `tools call`），不依赖 TTY 或常驻 shell。**首选入口是 `serve` 服务 + 薄客户端，而不是在每个 CLI 进程里重新启动代理。**

## 核心能力

- **HTTP/1.0、HTTP/1.1 正向代理**：完整捕获方法、URL、头、原始请求/响应体；gzip/deflate 查看；chunked 与 EOF 分帧；错误 Flow 记录。
- **HTTPS 两档模式**：默认 CONNECT 不透明隧道（目标/耗时/双向字节数）；显式 `--https` 才启用本地 CA 解密正文，上游 TLS 默认严格校验。
- **SunnyNet Full v1.5.2 原生后端（v2.1 新增）**：内嵌官方 Full DLL + Python SDK，完整捕获 HTTP、WebSocket/WSS（连接/发送/接收/关闭与帧类型）、TCP、UDP 事件及脚本日志/代码事件；支持全部 186 个官方 Python SDK 类方法和 18 个工具函数、Full 脚本编辑、hold 实时修改、TCP/UDP/WebSocket 主动发送、证书/进程/驱动/代理配置。详见 [docs/sunny.md](docs/sunny.md)。
- **通用工具层**：原有 11 个纯 Python 工具 + 14 个 `sunny_*` 工具，共 25 个带 JSON Schema 的工具，统一错误码。
- **MCP stdio**：零第三方依赖、并发处理 `tools/call`、支持经典协议 `2025-11-25` 与 `2025-06-18`；工具调用转发到 `serve`，重启适配器不丢状态。
- **一次性 CLI**：`--json`、确定性退出码、离线抓包文件 `-r`、通用 `tools call`；每次调用只完成一个命令。
- **Python SDK `Workspace`**：薄封装 `ServiceClient`，支持会话、Flow 查询/等待/重放/导出、Sunny 全协议事件/脚本/全量 API 桥接和 `call_tool` 扩展口。
- **Node.js SDK**：零依赖异步 `Workspace`/`ServiceClient`（Node 18+，ESM + CommonJS + `.d.ts`），覆盖代理、Flow、Sunny 会话/事件/hold/脚本与 `callSunny` 全量桥接；[docs/nodejs.md](docs/nodejs.md)。
- **Agent Skills**：`skills/proxyloom/` 自包含操作流程与参考，可导入不同 Agent；无 MCP 的宿主也能通过 CLI 使用。
- **兼容性**：保留 v1 `Proxy`/`ProxyClient` 类、旧控制 API 与 `proxyloom run`；旧 Flow JSON/NDJSON 仍可离线读取（HAR 仅导出）。

> 纯 Python 内核是独立实现；v2.1 额外打包官方 SunnyNet Full SDK v1.5.2（MIT）作为可选原生后端。未调用 `sunny_*` 工具时不会加载 Sunny DLL。

## 安装

需要 Python **3.11+**。

```bash
git clone https://github.com/cnfull2015/proxyloom.git
cd proxyloom

# 基础版：HTTP 抓包 + HTTPS CONNECT 隧道，零第三方依赖
python -m pip install -e .

# 完整版：额外启用 HTTPS 正文解密；凭据/标准库外的测试依赖
python -m pip install -e ".[mitm]"

proxyloom --version
```

Node.js 应用侧（Node 18+，零 npm 运行时依赖）：

```bash
npm install ./sdk/nodejs          # 或从 v2.1.0 Release 下载 proxyloom-2.1.0.tgz 后 npm install 该文件
```

也可以从 [Releases](https://github.com/cnfull2015/proxyloom/releases/tag/v2.1.0) 下载 `proxyloom-2.1.0-py3-none-any.whl` / `proxyloom-2.1.0.tar.gz` 或源码归档。验证：`proxyloom --json version`。

> v2.1.0 发行包内含 **Windows x64 的 SunnyNet Full v1.5.2 原生库**（约 42.8 MB，压缩包约 14 MB）与官方 Python SDK。纯 Python 内核在其它平台仍可用；非 Windows 平台不随包提供 Sunny 原生库（官方 Full 存档含 Linux/Android/Windows 多架构库，但未在本发行版验证）。SunnyNet 的 MIT 许可证、来源与 SHA-256 见 [src/SunnyNet/PROXYLOOM_VENDOR.md](src/SunnyNet/PROXYLOOM_VENDOR.md)。

## 快速开始（30 秒）

**终端 1 / 服务管理器**（长期运行）：

```bash
proxyloom serve
# API URL:  http://127.0.0.1:18788
# Proxy:    http://127.0.0.1:8080  [ps_xxxxxxxx] (active)
# MCP:      proxyloom mcp
```

`serve` 默认创建一个代理会话（`--proxy-port 0` 可随机；`--no-default-proxy` 可禁用），把 Token 写入 `<home>/token` 与 `service.json`（0600），并在 stdout/stderr 打印连接信息（绝不打印 Token）。`<home>` 默认 `~/.proxyloom`，可用 `--home` 或 `PROXYLOOM_HOME` 指定。

**终端 2 / Agent（每条命令一次进程，立即退出）**：

```bash
# 让被测客户端显式走代理
curl --proxy http://127.0.0.1:8080 http://127.0.0.1:9000/api/items

# 查询、读取、重放、导出（全部是一行一次调用的 JSON 命令）
proxyloom --json flows list --method GET --limit 5
proxyloom --json flows get f_000001
proxyloom --json flows replay f_000001 --header "X-Debug: agent"
proxyloom flows export capture.har --format har
proxyloom --json flows clear
# SunnyNet Full：全协议/全事件（Windows x64）
proxyloom --json sunny start
proxyloom --json sunny events list --limit 20
proxyloom sunny catalog --json
proxyloom --json sunny stop
```

本地开发想要后台常驻时可用便利封装：

```bash
proxyloom --json start --api-port 0 --proxy-port 0
# JSON 含 api.url、pid、sessions[0].proxy_url、proxy_port 等，不含 Token
proxyloom --json status
proxyloom --json proxy list
proxyloom stop
```

`status` 是单次查询：运行中退出码 `0`；该配置没有运行中的服务时退出 `3`。`stop` 幂等。已经运行时再次 `start` 会返回 `already_running`（退出 `1`）。

## 配置发现与 `.env`

CLI、MCP、SDK 使用同一套发现逻辑：

```
显式参数 > 进程环境 > .env（当前目录或 --env-file）> <home>/service.json / token > 默认值
```

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `PROXYLOOM_API_URL` | `http://127.0.0.1:18788` | 本地 Tool HTTP API 地址 |
| `PROXYLOOM_TOKEN` | 自动生成/读取 `<home>/token` | Bearer Token；不要打印或提交 |
| `PROXYLOOM_HOME` | `~/.proxyloom` | 状态目录（`service.json`、`token`、`sessions/`、`ca/`、日志） |
| `PROXYLOOM_ENV_FILE` | 当前目录 `.env` | 可选 dotenv 文件 |

`.env` 示例（不要提交真实 Token）：

```dotenv
PROXYLOOM_HOME=C:\work\proxyloom-state
PROXYLOOM_API_URL=http://127.0.0.1:18788
PROXYLOOM_TOKEN=replace-with-your-secret
```

- 本地默认服务会把实际端口/Token 写到 `<home>/service.json`，所以同机 CLI/MCP/SDK 通常零配置即可用。
- 服务端若设置了 `PROXYLOOM_TOKEN`（env/.env 或 `--env-file`）则使用它，否则复用/生成 `<home>/token`。
- Token 不是 CLI 参数（避免出现在进程列表/shell 历史）。SDK/MCP 可显式传 `token=`。
- 默认 API 端口选 `18788`，避免与其它本地服务常用的 8788 冲突；可用 `--api-port` 修改。

## 面向 Agent：MCP、CLI 与 Skills

### MCP stdio

先启动 `proxyloom serve`，然后在 MCP 宿主配置：

```json
{"mcpServers":{"proxyloom":{"command":"proxyloom","args":["mcp"]}}}
```

Windows 或非全局安装：

```json
{"mcpServers":{"proxyloom":{"command":"python","args":["-m","proxyloom","mcp","--home","C:\\work\\proxyloom-state"]}}}
```

- 暴露 25 个工具：`proxy_start/list/stop`、`flows_list/get/wait/replay/clear/export`、`ca_show/init`，以及 14 个 `sunny_*` 工具（会话、全协议事件、脚本、hold、SDK 全量桥接）。
- 每个 `tools/call` 是适配器向本地服务发出的一个鉴权 HTTP 请求；`flows_wait` 阻塞在工作线程，其它工具调用不会被挡住。
- 适配器进程不持有代理状态：重启 MCP 不丢会话；服务暂时不可用时 `initialize`/`tools/list`/`ping` 仍可用，依赖服务的调用返回 `isError:true` + `service_unavailable`。
- 协议：经典 MCP `2025-11-25` / `2025-06-18`；其它版本协商回 `2025-11-25`。不含 resources/prompts/sampling；不含 2026-07-28 新无状态协议。

完整协议/工具说明见 [docs/mcp.md](docs/mcp.md)；Codex/WorkBuddy/DeepSeek Harness 的配置说明与提示词见 [docs/agent-integration.md](docs/agent-integration.md)。

### Skills

[`skills/proxyloom/`](skills/proxyloom/SKILL.md) 是一份可移植的 Agent Skill：

```text
skills/proxyloom/
├── SKILL.md                 # 触发条件、标准工作流、HTTPS 授权、安全、限制
└── references/
    ├── cli.md               # 服务生命周期、一次性 CLI、JSON、退出码
    ├── sdk.md               # Workspace / ServiceClient / Flow
    └── workflows.md         # MCP/CLI/SDK 端到端配方与排障
```

把整个文件夹导入/复制到 Agent 的技能目录或管理界面（发现路径随客户端版本和 Profile 变化，常见约定是 `~/.agents/skills/`；请以客户端文档为准）。技能在 MCP 可用时使用工具，否则通过一次性 CLI 完成同一流程。

### 典型 Agent 循环

```bash
# 1. 确认服务；没有则（已获授权时）启动
proxyloom status --json
proxyloom --json start --api-port 0 --proxy-port 0

# 2. 获取/创建代理会话；独立任务优先新建 --port 0 会话
proxyloom --json proxy list
proxyloom --json proxy start --port 0

# 3. 让客户端通过 session.proxy_url 发送请求，然后：
proxyloom --json flows wait --session <id> --after-id f_000000 --method POST --path /api/ --timeout 10
proxyloom --json flows get --session <id> f_000001
proxyloom --json flows replay --session <id> f_000001 --header "X-Debug: agent" --body '{"probe":true}'

# 4. 离线/导出与清理
proxyloom --json flows export --session <id> out.json --format json
proxyloom --json flows clear --session <id>
proxyloom --json proxy stop <id>
proxyloom --json stop      # 仅当服务是你启动的
```

所有一条命令对应一个语义操作；`flows list/get/export/replay` 支持 `-r/--read-flows FILE` 读取 ProxyLoom JSON/NDJSON 抓包文件（HAR 只导出，不能作为输入）。CLI 的 `--home`/`--api-url`/`--env-file` 可放在子命令前或后。

## CLI 命令速查

| 命令 | 作用 |
| --- | --- |
| `proxyloom serve` / `start` | 前台/后台（detached）运行长生命周期服务 |
| `proxyloom status` / `stop` | 单次检查服务（未运行退出 3）/ 幂等停止 |
| `proxyloom mcp` | 启动 MCP stdio 适配器（stdout 只走协议） |
| `proxyloom tools list` / `tools call NAME --args JSON` | 查看/直接调用通用工具层 |
| `proxyloom proxy list/start/stop` | 代理会话管理（一次一个命令） |
| `proxyloom flows list/get/wait/replay/clear/export` | Flow 工具；`-r FILE` 可离线读取 |
| `proxyloom wait` / `replay` | `flows wait` / `flows replay` 的顶层兼容别名 |
| `proxyloom ca show/init` | 通过服务查看/初始化 HTTPS CA |
| `proxyloom sunny start/list/stop` | SunnyNet Full 原生会话管理（Windows x64 随包） |
| `proxyloom sunny events list/get/wait/clear/export` | Sunny 全协议事件：HTTP/WS/WSS/TCP/UDP/script |
| `proxyloom sunny script set` / `sunny release` / `sunny object create/release` / `sunny call` / `sunny catalog` | Full 脚本、hold 放行、官方 SDK 对象、全量 API 调用与目录 |
| `proxyloom version` / `--version` | 版本 |
| `proxyloom run` | v1 旧前台守护进程（兼容，仅旧 SDK/旧控制 API 用） |

`--json` 输出稳定 JSON；错误写到 stderr：`{"error":{"code":"...","message":"..."}}`。退出码：`0` 成功，`1` 运行/配置/API/工具错误，`2` 用法错误，`3` `status` 未运行，`124` 等待超时，`130` 中断。完整参数、JSON 形状和错误码见 [docs/cli.md](docs/cli.md) 与 [skills/proxyloom/references/cli.md](skills/proxyloom/references/cli.md)。

## 通用工具层

25 个工具同时暴露给 MCP、`/v1/tools/<name>`、CLI、SDK。定义在 `tool_specs.py`，实现在 `operations.py` / `sunny_backend.py`。原有 11 个工具不变：

| 工具 | 说明 |
| --- | --- |
| `proxy_start` | 启动内嵌代理会话；`port=0` 自动分配，`https` 显式开启 MITM |
| `proxy_list` | 列出活动会话/统计（可按 `session_id` 过滤） |
| `proxy_stop` | 停止会话并返回最终信息，journal 保留 |
| `flows_list` | 摘要或 `full=true` 完整 Flow；过滤 + 搜索；在线或 `file` |
| `flows_get` | 完整 Flow：headers、`body_base64`、`body_text`/`body_json`、截断标记、错误 |
| `flows_wait` | 等待匹配的新 Flow；`after_id` 排除旧记录；`timeout` |
| `flows_replay` | 直接上游重放，Header 覆盖/删除，`body_text` 或 `body_base64`；新 Flow `replay_of` |
| `flows_clear` | 清空在线会话内存与 journal |
| `flows_export` | `json`/`ndjson`/`har`；返回 `content` 或写入 `output_path` |
| `ca_show` / `ca_init` | 查看/创建本地 HTTPS CA |

v2.1 新增的 14 个 Sunny 工具：`sunny_start/list/stop`、`sunny_events_list/event_get/events_wait/events_clear/events_export`、`sunny_script_set`、`sunny_event_release`、`sunny_object_create/release`、`sunny_call`、`sunny_catalog`。它们由独立的 `SunnySession` 与 `SunnyEventStore` 实现，详见 [docs/sunny.md](docs/sunny.md)。

- MCP 工具定义含 `inputSchema`、`annotations`（`readOnlyHint`/`destructiveHint`/`idempotentHint`/`openWorldHint`）。
- 添加新工具只需在 `tool_specs.py` 加 schema、在 `operations.py` 加 `_tool_<name>`，立即获得 HTTP/MCP/CLI `tools call`/SDK `call_tool`。详见 [架构说明](docs/architecture.md) 与 [control-api.md](docs/control-api.md)。
- 离线来源规则：`flows_list/get/export` 的 `session_id` 与 `file` 二选一；`flows_replay` 仅 `file` 用临时引擎，`file + session_id` 将新 Flow 记入在线会话，不传 `file` 则从会话加载原始 Flow。HAR 仅导出。

## Python SDK（Workspace）

```python
from proxyloom import Workspace

ws = Workspace(home=".proxyloom-dev")         # 服务已运行（proxyloom serve / start）
session = ws.start_proxy(port=0)             # dict：session_id, proxy_url, ...
try:
    # 把 session["proxy_url"] 交给被测 HTTP 客户端并发送请求
    flow = ws.wait_for_flow(method="POST", after_id="f_000000", path="/api/", timeout=15)
    print(flow.status, flow.response_json)

    replayed = ws.replay_flow(flow.id, headers={"X-Debug": "sdk"}, body=b"probe")
    print(replayed.id, replayed.replay_of, replayed.status)

    exported = ws.export_flows(format="har", output_path="captures/run.har")
finally:
    ws.stop_proxy(session["session_id"])
```

- `Workspace` 方法：`start_proxy/list_proxies/stop_proxy`、`list_flows/flows_page/get_flow/wait_for_flow/clear_flows/replay_flow/export_flows`、`ca_show/ca_init`、`status/list_tools/call_tool`。
- Sunny 扩展：`start_sunny/list_sunny/stop_sunny`、`list_sunny_events/sunny_events_page/get_sunny_event/wait_for_sunny_event/clear_sunny_events/export_sunny_events`、`set_sunny_script`、`release_sunny_event`、`create_sunny_object/release_sunny_object`、`call_sunny`、`sunny_catalog`。`call_sunny` 自动把 `bytes` 参数编码为 `$bytes_base64`。
- 所有方法都是对本地服务的一个工具请求，统一抛 `ToolError(code, message, details)`；每次调用不用重新加载代理核心。
- 旧 `Proxy` / `ProxyClient` 类仍导出但属于 v1 legacy daemon（`proxyloom run` / `server.json`）。新应用请用 `Workspace` 或 `ServiceClient`。完整 API 见 [docs/sdk.md](docs/sdk.md)。
- Node.js 应用可使用 [`sdk/nodejs/`](sdk/nodejs/README.md)：`new Workspace({ home })`，提供同名 camelCase 方法（`startProxy`、`waitForFlow`、`startSunny`、`waitForSunnyEvent`、`callSunny` 等），详见 [docs/nodejs.md](docs/nodejs.md)。

## HTTPS 抓包

默认 HTTPS 是**不透明 CONNECT 隧道**：只记录 host/port、耗时、双向字节数，不解密。需要正文时由用户显式授权开启：

```bash
# 服务默认会话启用：proxyloom serve --https（或 proxyloom start --https）
# 或在已有服务上新增 HTTPS 会话：
proxyloom --json proxy start --https --port 0
proxyloom --json ca show
```

会话结果会给出 `proxy_url` 与 `ca_cert`（通常 `<home>/ca/ca.cert.pem`）。**ProxyLoom 不会自动把 CA 安装进系统或浏览器信任库。** 只让测试客户端临时信任它：

- Python：`ssl.create_default_context(cafile=ca_path)`，把 context 传给 `HTTPSConnection` 并经代理 CONNECT。
- curl（OpenSSL 后端）：`curl --proxy <proxy_url> --cacert <ca_path> https://...`。Windows 自带 Schannel `curl.exe` 通常不读 `--cacert`，请用 Python/OpenSSL curl，或经明确授权安装信任并在结束后移除。
- Node：`NODE_EXTRA_CA_CERTS=<ca_path>`；其它 OpenSSL 系客户端可能用 `SSL_CERT_FILE`。

上游 TLS 默认严格校验。内部私有 CA 可用 `--upstream-ca <pem>`（`serve`/`start`/`proxy start` 均支持）；`--insecure-upstream` 仅用于受控本地测试。开启 `--https` 后所有 CONNECT 都尝试 TLS 终止，非 TLS CONNECT 会失败并被记为错误隧道；不需要解密时不要启用。共享 `<home>/ca/` 在多个会话/重启间复用，重新生成需删除该 `ca/` 后重启并重新建立客户端信任。详见 [docs/https-mitm.md](docs/https-mitm.md)。

## Flow 数据模型

`flows get f_000001 --json` 返回（节选）：

```json
{
  "id": "f_000001",
  "kind": "http",
  "started_at": "2026-12-17T01:23:45.123Z",
  "duration_ms": 12.4,
  "method": "POST",
  "url": "http://127.0.0.1:9000/api/items",
  "scheme": "http",
  "host": "127.0.0.1",
  "port": 9000,
  "path": "/api/items",
  "status": 200,
  "mitm": false,
  "source": "proxy",
  "replay_of": null,
  "error": null,
  "request": {
    "headers": {"content-type": "application/json"},
    "body_size": 15,
    "body_truncated": false,
    "body_base64": "eyJuYW1lIjoibG9vbSJ9",
    "body_text": "{\"name\":\"loom\"}",
    "body_json": {"name": "loom"}
  },
  "response": {
    "headers": {"content-type": "application/json; charset=utf-8"},
    "body_size": 8,
    "body_truncated": false,
    "body_base64": "eyJpZCI6MX0=",
    "body_text": "{\"id\":1}",
    "body_json": {"id": 1}
  }
}
```

- `body_base64` 是捕获的原始线上字节（截断时是前 `max_body_bytes` 字节）；`body_text` 为解码/解压后的可读视图；`body_json` 仅在完整且可解析时出现。
- `body_size` 是原始大小；`body_truncated=true` 时捕获体不是完整消息。**转发流量不受存储截断影响**，但离线/在线读取时必须尊重该标记；truncated 的请求重放需显式 body 覆盖。
- `status=null` + `error` 非空表示代理侧失败（连接失败/超时/协议错误）；`kind="tunnel"` 表示 CONNECT 隧道，含 `bytes_client_to_server`/`bytes_server_to_client`，没有 `request`/`response`。
- 过滤 `--kind/--method/--host（支持通配）/--status/--path/--search/--replay-of` 在线/离线语义一致。

## 架构、扩展与边界

```text
MCP stdio ─┐
一次性 CLI ─┼─► ServiceClient / HTTP (127.0.0.1:18788, Bearer) ─► OperationService (tool_specs + operations)
Workspace SDK┘                                                            │
                                                                          ▼
                                                      ProxySession(s) [asyncio thread]
                                          ┌───────────┴────────────┐
                                          ▼                        ▼
                              ProxyEngine / FlowStore / CA   SunnySession (native Full)
                                                                 SunnyEventStore / Native SDK bridge
                                                                          │
                                                                          ▼
                                                                  upstream HTTP/HTTPS
```

- 分层、扩展步骤、并发/错误模型见 [架构说明](docs/architecture.md)；完整 Tool API 见 [control-api.md](docs/control-api.md)。
- **纯 Python 会话范围**：HTTP/1.0、HTTP/1.1 正向代理 + CONNECT；可选 HTTPS 正文解密；无 HTTP 代理认证；不支持 HTTP/2、HTTP/3、WebSocket/Upgrade（返回 501）、SOCKS、透明劫持、按进程/PID 捕获、UDP。Sunny Full 会话（`sunny_start`）提供 WS/WSS、TCP、UDP、脚本与进程/驱动等原生能力；官方 Python SDK 未暴露的原始 C 导出、其它语言绑定及 HTTP/3、SOCKS 代理接入不在本次桥接范围（详见 [docs/sunny.md](docs/sunny.md)）。
- 纯 Python HTTP 会话请求/响应完整缓冲后转发：默认单方向消息上限 16 MiB（`max_message_bytes`），存储正文默认截断到 1 MiB（`max_body_bytes`），每会话内存最多保留最近 1000 条（`max_flows`）。不是流媒体/大文件下载代理。
- 纯 Python 会话 Brotli 文本解码不可用，原始字节仍保存并转发；Sunny 后端提供官方 Full 的压缩/解压与 Protobuf 工具。
- 服务重启不继承活动会话；journal 保留在各会话目录。MCP 支持经典两版协议，不含 2026-07-28 新无状态协议。
- 服务 API 仅 loopback 单用户模型；默认不自动安装 Sunny CA、不改系统代理、不自动装驱动/依赖。`sunny_start --install-cert/--set-ie-proxy/--process-*/--driver-mode` 或 `sunny_call` 显式调用时才会触发相应系统级动作；需要授权和足够权限。

## 与 v1 / 参考项目的关系

- **v1.0.0** 为旧守护式 CLI/SDK（`server.json` + 第二控制端口）。其 tag/release 保留不改。v2 **保留** `Proxy`/`ProxyClient` 类、旧控制 REST API 与 `proxyloom run` 作为兼容层（测试覆盖）；`ProxyClient` 不连接 v2 服务，新代码请用 `Workspace`/`ServiceClient`。
- v2 CLI 的 `start/status/stop` 管理新 `serve` 服务；`flows/replay/wait/ca` 等改为通过 v2 工具 API（旧 v1 CLI 的守护进程不由这些命令管理）。
- 参考项目 `E:\code\generic-sniffer` 启发了规则过滤、Flow 模型、NDJSON 和重放思路；纯 Python 核心仍独立，不宣称兼容 `.syn/.syn3` 格式。v2.1 改为从官方 v1.5.2 Release 直接取得 Full DLL 与 Python 包装，不复制参考项目里的旧版 DLL；哈希与来源已核对。

## 安全与合规

- 默认代理绑定 `127.0.0.1`，服务 API 永远绑定回环地址；Token 存于 env/.env 或 `<home>/token`、`service.json`（0600），不打印到 CLI 输出/日志，不作为 CLI 参数。
- 抓包内容和状态目录可能含密码、Cookie、Token、私钥与个人数据。只捕获你有权调试的流量；不要提交 `service.json`、`token`、`.env`、导出文件或 `ca/`。
- 开启 HTTPS、修改系统/浏览器信任必须得到明确授权；完成后移除信任、保护 `ca.key.pem`。`--insecure-upstream` 仅限受控本地测试。
- Sunny Full 的 `install_cert`、`set_ie_proxy`、`open_drive`（Proxifier/NFAPI/TUN）、脚本引擎与 `sunny_call` 都是强能力：默认关闭；只在授权系统上启用，结束后 `sunny stop` 并清理驱动/系统代理/证书。Sunny 事件 journal 与导出含敏感流量，请保护 `<home>/sessions/`。
- 详见 [SECURITY.md](SECURITY.md)。

## 开发与测试

```bash
python -m pip install -e ".[mitm]"
python -m compileall -q src tests examples
python -m unittest discover -s tests -v
# 可选静态检查（排除 vendored 官方 SunnyNet 源码）：python -m pip install pyflakes && python -m pyflakes src/proxyloom tests examples
```

测试覆盖：核心代理/HTTPS/CONNECT/重放（含 v1 兼容类）、通用工具层契约与校验、在线/离线 Flow 工具、会话隔离、Tool HTTP API 鉴权/错误、一次性 CLI 生命周期与全部命令、MCP 协议/并发/stdio、Workspace Python SDK、**Node.js SDK 真实服务集成**、文档与打包，以及 Sunny Full 的 HTTP 快照/导出、hold 实时改写与超时、WS/WSS 帧事件、TCP 事件与主动发送、脚本/辅助对象/全量 API 目录和 CLI 工作流。若无 `cryptography`，HTTPS/CA 相关及 WSS 测试跳过并说明原因；Sunny 原生测试仅在 Windows x64 运行，其它平台显式 skip；Node 测试在无 Node 18+ 时 skip，CI 安装 Node 20。UDP 原生回调映射有测试，真实驱动/TUN/进程捕获需管理员，未在本环境端到端实测。

- 贡献指南：[CONTRIBUTING.md](CONTRIBUTING.md)；发布步骤：[docs/releasing.md](docs/releasing.md)。
- 可运行本地示例：[examples/quickstart.py](examples/quickstart.py)（无需外网：启动合成 API 与本地服务，经代理发请求、等待 Flow、重放、导出并清理）。

## 许可证

[MIT](LICENSE) © 2026 cnfull2015
