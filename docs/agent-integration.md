# Agent 与应用集成指南（v2.0）

ProxyLoom v2 的集成核心是“**一个本地服务 + 多个薄入口**”：

| 形态 | 生命周期 | 典型使用方 | 入口 |
| --- | --- | --- | --- |
| `proxyloom serve` | 长生命周期，持有代理会话、Flow、CA、工具 API | 部署在终端/服务管理器/本机开发环境 | `serve`（`start` 是后台便利封装） |
| MCP stdio | 会话级常驻，连接 Agent 宿主 | 支持 MCP 的 Codex、WorkBuddy、DeepSeek Harness 等 | `proxyloom mcp` |
| 一次性 CLI | 每次调用一个新进程，执行一个命令，输出后立即退出 | 任何能执行 shell 的 Agent、脚本、人工排障 | `proxyloom ...` |
| Python SDK | 进程内客户端，每次方法调用一个服务请求 | 自研 Python Agent/应用 | `Workspace(...)` |

**一次性不等于功能缩减**：CLI 可以无限次调用、可用于循环/分页/重试；只是每次调用无状态、不依赖 TTY 或常驻 shell。

## 1. 一次性 CLI 的调用模型

```powershell
proxyloom --json proxy list
proxyloom --json flows list --method POST --limit 5
proxyloom --json flows get f_000002
proxyloom --json flows replay f_000002 --header "X-Debug: agent" --body '{"probe":true}'
proxyloom --json flows wait --after-id f_000002 --timeout 10
```

每次调用会：

1. 读取 `--home` / 环境变量 / `.env` / `<home>/service.json` 与服务 Token；
2. 向本地 `proxyloom serve` API（默认 `http://127.0.0.1:18788`）发送一个 HTTP 请求（管理命令或 `tools call` 同样映射）；
3. 输出 JSON（`--json`）或可读结果；
4. 返回退出码并结束。

退出码：`0` 成功，`1` 运行/配置/API/工具错误，`2` 用法错误，`3` `status` 未运行，`124` 等待超时，`130` 中断。`--json` 错误写到 stderr：`{"error":{"code":"...","message":"..."}}`。Agent 不应解析人类表格；始终使用 `--json`。

`--api-url`、`--home`、`--env-file` 可放在命令前或后；Token 只通过 env/.env/`service.json` 提供（无 `--token` 参数，避免泄露）。

## 2. 部署配置与 `.env`

服务端（`serve`）：
- 默认 API：`127.0.0.1:18788`；默认代理会话：`127.0.0.1:8080`。
- 首次启动若未提供 `PROXYLOOM_TOKEN`，生成随机 Token，写入 `<home>/token` 和 `<home>/service.json`（0600）；以后同 home 复用。
- 如需显式部署配置，可在服务进程环境或 `.env` 中设置 `PROXYLOOM_TOKEN` 和 `PROXYLOOM_API_URL`（后者用于客户端；服务端 API 端口由 `--api-port` 控制）。

客户端（CLI / MCP / SDK）配置优先级：
`显式参数 > 进程环境 > .env（cwd 或 --env-file / PROXYLOOM_ENV_FILE）> <home>/service.json / token > 默认值`。

```dotenv
# 示例，不要提交真实 Token
PROXYLOOM_HOME=C:\work\proxyloom-state
PROXYLOOM_API_URL=http://127.0.0.1:18788
PROXYLOOM_TOKEN=replace-with-your-secret
```

- `.env` 支持 `KEY=VALUE`、可选 `export `、引号、`#` 注释。
- 不设置任何配置时，只要服务与客户端使用同一个默认 `--home`（或通过 `--env-file` 共享 `PROXYLOOM_HOME`），本地 CLI 会从 `service.json` 自动发现 URL 与 Token，零配置即可使用。
- 使用自定义 URL 时，如果 `.env` 的 URL 与本地 `service.json` 不一致，客户端不会误用本地 Token；需要同时在 env/.env 提供正确 Token。
- 永远不要将 `service.json`、`token`、`.env` 或导出的 Flow 提交到 Git。

## 3. 启动与排障流程（Agent 推荐）

```bash
proxyloom status --json            # 0=运行；3=未运行
# 若未运行且已获授权，可用后台便利（或由用户/服务管理器运行 serve）
proxyloom start --json             # 等就绪，输出 api.url、sessions、proxy_url、pid 等，不含 Token
# 或直接运行：proxyloom serve
```

- `start` 是 v2 的 detached 便利命令，启动 `serve` 子进程并等待就绪。它属于生命周期管理，不是每个工具的调用方式。若服务是用户/系统部署的，不要随意执行 `start`/`stop`。
- 默认服务已经有一个代理会话；需要独立会话时用 `proxyloom --json proxy start --port 0`，记住 `session_id` 与 `proxy_url`。
- 只让被测客户端显式走 `proxy_url`（`curl --proxy ...` / 客户端 proxies 配置）。不要改系统代理。很多客户端会因 `NO_PROXY=localhost,127.0.0.1` 绕过本机上游；测试时显式覆盖。
- 完成后 `proxy stop <id>`（若自己创建）和 `stop`（若自己启动服务）。

## 4. 给 Agent 安装 Skill

技能包：[`skills/proxyloom/`](../skills/proxyloom/SKILL.md)。结构：

```text
skills/proxyloom/
├── SKILL.md                   # 触发条件、标准流程、HTTPS 权限、安全、限制
└── references/
    ├── cli.md                 # 服务生命周期、一次性命令、JSON、退出码
    ├── sdk.md                 # Workspace / ServiceClient / Flow
    └── workflows.md           # 端到端 MCP/CLI/SDK 配方与排障
```

通用步骤：

1. 在 Agent 执行命令的环境安装 ProxyLoom（含 `mitm` 可选依赖），确认 `proxyloom --version`（或 `python -m proxyloom --version`）可用。
2. 将**整个** `skills/proxyloom/` 目录复制或导入 Agent 的 Skills 目录/管理界面。发现路径随客户端版本与配置变化；常见约定是 `~/.agents/skills/<name>/` 或客户端专属 `skills/` 目录，请以实际客户端设置为准。
3. 刷新技能列表，然后给出具体任务，例如：

> 使用 proxyloom 技能：确认本地服务在运行；通过 `proxy_url` 抓取 `curl` 对 `http://127.0.0.1:9000/api/items` 的请求；确认响应 JSON 的 `status == "ok"`；必要时重放；完成后停止你创建的会话。

- **Codex**：放入其配置的 skills 目录（支持 Agent Skills 约定的版本读取 `SKILL.md`）；同时可在其 MCP 设置里加入 `proxyloom mcp` 以获得结构化工具。
- **WorkBuddy**：通过技能管理导入该文件夹/按客户端 MCP 设置添加 stdio server；技能和 MCP 工具都会调用同一个本地服务。
- **DeepSeek Harness**：让文件夹对当前 Profile/会话的技能发现机制可见（路径随版本/Profile 变化），并在需要时配置 `proxyloom mcp`；技能也能仅依赖 CLI 工作。
- 其它 Agent：能读取本地 `SKILL.md` 或把其内容加入指令即可；不支持 MCP 时 CLI 是兜底通道。

## 5. MCP 接入

完整协议说明见 [mcp.md](mcp.md)。最小步骤：

1. `proxyloom serve`（或 `start`）。
2. 在 MCP 宿主添加 stdio server：
   ```json
   {"mcpServers":{"proxyloom":{"command":"proxyloom","args":["mcp"]}}}
   ```
   不在 PATH 的 Python 环境可用：`{"command":"python","args":["-m","proxyloom","mcp","--home","C:\\work\\proxyloom-state"]}`。
3. 宿主初始化后会看到 25 个工具：原有 11 个（`proxy_start/list/stop`、`flows_list/get/wait/replay/clear/export`、`ca_show/init`）加上 14 个 `sunny_*`（SunnyNet Full v1.5.2 全协议后端）。每个工具调用映射到一次本地服务 HTTP 请求；MCP 进程重启不会丢失代理/Sunny 会话（状态在服务里）。
4. MCP 支持经典协议 `2025-11-25` / `2025-06-18`；未知版本协商回 `2025-11-25`。不支持 resources/prompts/sampling，也不支持 2026-07-28 的新无状态协议。

## 6. Python 应用集成（SDK）

```python
from proxyloom import Workspace

ws = Workspace(home=".proxyloom-dev")        # 服务已运行
session = ws.start_proxy(port=0)
try:
    # 把 session["proxy_url"] 交给被测客户端并发送请求
    flow = ws.wait_for_flow(after_id="f_000000", path="/api/", timeout=15)
    print(flow.status, flow.response_json)
    replayed = ws.replay_flow(flow.id, headers={"X-Debug": "sdk"}, body=b"probe")
    ws.export_flows(format="har", output_path="captures/run.har")
finally:
    ws.stop_proxy(session["session_id"])
```

- 仅使用 Python 标准库；每个方法一个 HTTP 工具请求，`ToolError` 统一错误。
- 需要新/高级工具时使用 `ws.call_tool(name, arguments)`（与 MCP `tools/call` 完全一致）。
- 需要 SunnyNet Full 的 HTTP/WS/WSS/TCP/UDP/script 事件、实时修改或官方 SDK 全量能力时使用 `ws.start_sunny()` 及 `ws.list_sunny_events()/call_sunny()` 等方法，或直接调用同名工具；先阅读 [sunny.md](sunny.md)。默认发行版仅随包 Windows x64 原生库。
- 旧 `Proxy` / `ProxyClient` 类仍可用但属于 v1 legacy daemon 模式，不应与新 `serve` 混用。详见 [SDK 参考](sdk.md)。

## 7. 其它语言应用

任意能发 HTTP 或启动子进程的语言都可集成：

1. 读取配置（推荐）：进程环境中的 `PROXYLOOM_API_URL`、`PROXYLOOM_TOKEN`，或读取 `<home>/service.json` 的 `api_url`/`token`，或调用 CLI `--json`。
2. 直接 HTTP：
   - `GET /v1/status`、`GET /v1/tools`（Bearer）
   - `POST /v1/tools/{name}`，JSON 参数，响应 `{"ok":true,"result":...}` / `{"ok":false,"error":...}`
   - `POST /v1/shutdown`（通常只给管理脚本使用）
3. 详细请求/响应格式与工具表见 [control-api.md](control-api.md)。MCP 客户端可直接用 MCP；不需要 MCP 的语言直接 HTTP 或 CLI 即可。
4. 注意：API 是 loopback 单机接口，不要暴露到网络；Token 不进 URL 查询串/前端/日志。

## 8. 多 Agent/多任务约定

- 一个服务进程可管理多个代理会话：`proxy_start` 创建，`session_id` 区分，`flows_*` 传 `session_id`；未指定时作用于“最近启动的 active 会话”。不同任务最好各自 `proxy start --port 0`，结束后停掉自己的会话。
- 多实例部署（不同端口/状态）用独立 `--home` 和 `--api-port`；不要共享 `service.json`、token、journal 或 CA（除非有意共享 CA 信任）。
- `after_id` 用于并发流量下只等待自己的新 Flow；`flows clear` 只作用于指定/active 会话，不会清空其它活动会话。
- 只停止自己启动的服务；用户部署的服务保持运行。

## 9. HTTPS 信任

客户端加密流量的授权与 CA 信任细节见 [https-mitm.md](https-mitm.md)。要点：必须显式 `--https`；ProxyLoom 不自动安装 CA；只在测试客户端信任 `ca_cert`；内部上游 CA 用 `--upstream-ca`；`--insecure-upstream` 仅限受控本地测试；完成调试后移除信任并保护 `ca.key.pem`。
