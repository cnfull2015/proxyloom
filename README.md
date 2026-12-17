# ProxyLoom

**面向 Agent 的本地可编程调试代理：SDK + 可移植 Skills + 机器可读 CLI。**

[![CI](https://github.com/cnfull2015/proxyloom/actions/workflows/ci.yml/badge.svg)](https://github.com/cnfull2015/proxyloom/actions/workflows/ci.yml)
[![Python](https://img.shields.io/badge/python-3.11%2B-3776AB)](https://www.python.org/)
[![License](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Release](https://img.shields.io/badge/release-v1.0.0-blue)](https://github.com/cnfull2015/proxyloom/releases/tag/v1.0.0)

[English](README.en.md) · [更新记录](CHANGELOG.md) · [Agent 集成](docs/agent-integration.md) · [控制 API](docs/control-api.md)

ProxyLoom 把你本机或测试环境里的 HTTP 流量，变成 Agent 和应用程序都能稳定消费的结构化数据。
核心只用 Python 标准库，无需管理员权限、无需安装驱动；HTTPS 解密是可选的显式开关。

它是为 **Codex、WorkBuddy、DeepSeek Harness 等 Agent**，以及**你自己的应用**设计的集成层：

- **CLI**：`proxyloom start / status / flows / wait / replay / export / stop`，所有查询支持 `--json`。
- **Python SDK**：`Proxy` 管理守护进程，`ProxyClient` 连接已有实例，返回类型化的 `Flow` 对象。
- **Agent Skills**：遵循 `SKILL.md` 约定，一份技能可导入不同 Agent，用命令行完成抓包、等待、检查、重放闭环。
- **本地控制 API**：仅监听 `127.0.0.1`，Bearer Token 鉴权，方便非 Python 应用集成。

> ProxyLoom 是受参考项目 `generic-sniffer` 启发的独立实现，不打包或依赖 SunnyNet DLL。

## 核心能力

| 能力 | 说明 |
| --- | --- |
| HTTP/1.0、HTTP/1.1 正向代理 | 完整记录方法、URL、请求/响应头、原始请求/响应体 |
| HTTPS CONNECT 隧道 | 默认行为：不解密，记录目标主机、端口、耗时、双向字节数 |
| HTTPS 抓包（可选） | `--https` 开启；自动生成本地 CA 与按主机签发的证书；上游 TLS 默认严格校验 |
| 结构化 Flow | 稳定 JSON；`body_base64` 保留原始字节，`body_text` / `body_json` 提供解码视图 |
| 查询、等待、重放 | 过滤、文本搜索、`wait` 阻塞等待、Header/Body 覆写后重放 |
| 导出 | JSON、NDJSON、HAR 1.2 |
| 面向 Agent | CLI `--json`、确定性退出码、`proxyloom wait`、可移植 `skills/proxyloom/` |
| 安全默认值 | 代理和控制端口仅监听本机；控制 API 强制 Token；CA 不会被自动安装进系统信任库 |

## 安装

需要 Python 3.11 或更新版本（HTTPS 拦截使用 3.11 起提供的 `StreamWriter.start_tls`）。

```bash
git clone https://github.com/cnfull2015/proxyloom.git
cd proxyloom

# 基础版：HTTP 抓包 + HTTPS CONNECT 隧道，零第三方依赖
python -m pip install -e .

# 完整版：额外启用 HTTPS 正文解密
python -m pip install -e ".[mitm]"

proxyloom --version
```

也可以从 [Releases](https://github.com/cnfull2015/proxyloom/releases) 下载 wheel / 源码包。
验证安装：`proxyloom version --json`。

## 60 秒上手（CLI）

终端 A 启动守护进程：

```bash
proxyloom start --json
# "proxy_url": "http://127.0.0.1:8080"
# 控制 API 默认在同机 8081 端口，Token 仅写入状态文件
```

让被调试的客户端显式使用代理，然后照常发请求：

```bash
curl --proxy http://127.0.0.1:8080 http://127.0.0.1:9000/api/items
proxyloom flows list
# f_000001  http  200  GET  12.4 ms  1.2 KiB  http://127.0.0.1:9000/api/items

proxyloom flows get f_000001 --json
proxyloom replay f_000001 --header "X-Debug: agent" --json
proxyloom stop
```

给 Agent 的自动化调用：

```bash
# 启动并获取实际端口（port=0 时自动分配）
proxyloom --home .proxyloom-task --json start --port 0 --control-port 0

# 发送测试请求之后，等待一条新 Flow；超时退出码为 124
proxyloom --home .proxyloom-task --json wait --after-id f_000000 --method POST --path /api --timeout 10

# 读取、导出、重放、清理、停止
proxyloom --home .proxyloom-task --json flows get f_000001
proxyloom --home .proxyloom-task flows export capture.har --format har
proxyloom --home .proxyloom-task --json replay f_000001 --body-file payload.bin
proxyloom --home .proxyloom-task flows clear
proxyloom --home .proxyloom-task stop
```

`--home` 也可以放在子命令后面，例如 `proxyloom flows list --home .proxyloom-task --json`。
不指定时使用环境变量 `PROXYLOOM_HOME`，再退回 `~/.proxyloom`。每个任务使用独立 `--home` 可避免端口、状态和抓包数据互相干扰。

## HTTPS 抓包

默认情况下，HTTPS 走不透明的 CONNECT 隧道，只记录连接元数据。要查看 HTTPS 正文，需要显式开启 `--https`：

```bash
proxyloom start --https
proxyloom ca show
# CA certificate: C:\Users\<you>\.proxyloom\ca\ca.cert.pem
```

首次启用会生成仅属于本机的 CA 私钥和证书。**ProxyLoom 不会自动把 CA 安装进操作系统或浏览器的信任库。**
只在你有权测试的环境里，让测试客户端临时信任它：

```bash
# curl
curl --proxy http://127.0.0.1:8080 \
     --cacert ~/.proxyloom/ca/ca.cert.pem \
     https://api.example.test/v1/items
```

> Windows 自带的 `curl.exe` 使用 Schannel 后端，不读取 `--cacert`。请在 Windows 上使用下文的 Python 示例，或经明确授权将 CA 导入当前用户信任库，完成后移除；不要使用 `--insecure` 绕过校验。

Python 客户端信任 ProxyLoom CA 的示例：

```python
import ssl

context = ssl.create_default_context(cafile=r"C:\Users\<you>\.proxyloom\ca\ca.cert.pem")
# 把 context 传给 http.client.HTTPSConnection / urllib / 你的 TLS 客户端
```

- 上游 HTTPS 服务默认使用系统信任库校验。内部自签服务可加 `--upstream-ca <pem>`；仅本地测试可加 `--insecure-upstream`。
- 客户端必须信任 ProxyLoom CA；Node 可用 `NODE_EXTRA_CA_CERTS` 指向该证书，OpenSSL 系客户端一般支持 `SSL_CERT_FILE`。
- 证书和密钥位于状态目录的 `ca/` 下。不要提交、共享或泄露私钥；完成调试后注销/删除你对 CA 的信任。
- 需要重新生成 CA 时，先 `proxyloom stop`，删除该状态目录下的 `ca/`，再次启动或执行 `proxyloom ca init`，然后重新信任新证书。
- 开启 `--https` 后，代理会尝试解密所有 CONNECT（包括非 TLS 的 CONNECT 目标）。如果只需要隧道，请不要启用它。

更完整的信任方式、故障排查和安全说明见 [docs/https-mitm.md](docs/https-mitm.md)。

## Python SDK

`Proxy` 负责拉起和停止独立守护进程，适合在应用、测试或 Agent 工具里使用：

```python
from proxyloom import Proxy

with Proxy(port=0, https=False, home=".proxyloom-demo") as proxy:
    # 把被测 HTTP 客户端的代理地址设为 proxy.url；
    # 不要通过环境变量代理访问本机回环地址时，请在客户端里显式指定。
    print(proxy.url)  # 例如 http://127.0.0.1:52341

    # ... 客户端经代理访问被测 API ...

    flow = proxy.wait_for(lambda f: f.path.startswith("/api/"), timeout=15)
    print(flow.id, flow.status, flow.response_json)

    replayed = proxy.replay(flow.id, headers={"X-Debug": "1"})
    print(replayed.id, replayed.replay_of, replayed.status)

    proxy.export("capture.har", format="har")
```

- 连接已经由 CLI 启动的实例：`client = ProxyClient(home=".proxyloom-task")`。
- 异步等待不轮询：`proxy.wait_for(predicate, after_id="f_000001", timeout=10)`。
- 管理后台进程时请使用独立 `home`，并在结束时 `stop()`；`with Proxy(...)` 会自动清理。
- 完整 API、Flow 字段和示例见 [SDK 指南](docs/sdk.md) 与 [examples/](examples/)。

## 给 Agent 使用 Skills

技能包位于 [`skills/proxyloom/`](skills/proxyloom/SKILL.md)：

```text
skills/proxyloom/
├── SKILL.md                 # 触发条件、标准操作流程、安全边界
└── references/
    ├── cli.md               # CLI 参数、JSON 输出、退出码
    ├── sdk.md               # Python SDK 速查
    └── workflows.md         # HTTPS、调试、重放、清理配方
```

将整个 `skills/proxyloom/` 目录导入或复制到所用 Agent 的 Skills 目录（例如支持 Agent Skills 约定的 `~/.agents/skills/`；Codex、WorkBuddy、DeepSeek Harness 等版本的具体发现路径以其客户端设置为准）。
技能只依赖 `proxyloom` CLI 和 Python，不绑定特定模型或框架。也建议将 `pip install -e ".[mitm]"` 写入执行该技能的环境。

各客户端的导入方式、提示词示例和控制 API 接入见 [docs/agent-integration.md](docs/agent-integration.md)。

## CLI 命令速查

| 命令 | 作用 |
| --- | --- |
| `proxyloom run` | 前台运行，适合容器或进程管理器 |
| `proxyloom start [--https] [--port N] [--control-port N]` | 启动后台守护进程并等待就绪 |
| `proxyloom status` / `stop` | 状态查询（未运行退出码 3）与优雅停止 |
| `proxyloom flows list` | 查询 Flow 摘要，支持 `--kind --method --host --status --path --search --limit` |
| `proxyloom flows get ID` | 查看完整 Flow；`--json` 输出稳定格式 |
| `proxyloom flows clear` | 清空内存与当前会话的 `flows.ndjson` |
| `proxyloom flows export [FILE]` | 导出 JSON / NDJSON / HAR 到文件或标准输出 |
| `proxyloom wait` | 阻塞等待新的匹配 Flow；超时退出码 124 |
| `proxyloom replay ID` | 重放 HTTP 请求，支持 `--header`、`--remove-header`、`--body*` |
| `proxyloom ca show` / `ca init` | 查看或初始化本地 HTTPS CA |

所有面向机器的输出使用 `--json`；错误详情输出为 `{"error":{"code":"...","message":"..."}}`。
退出码：`0` 成功，`1` 运行/API 错误，`2` 用法错误，`3` 未运行，`124` 等待超时。
详见 [docs/cli.md](docs/cli.md)。

## Flow 数据模型

`flows get f_000001 --json` 返回的核心结构（有删节）：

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

- `body_base64` 是抓到的原始线上字节（截断时是前 `max_body_bytes` 字节），用于无损重放/分析。
- `body_text` 是解码后的可读文本；`gzip` / `deflate` 响应会被解码用于查看，但转发与 `body_base64` 保持原始压缩字节。
- `body_json` 仅在内容未截断且可解析时出现。
- `status == null` 且 `error` 非空表示代理侧失败（连接失败、超时、协议错误等）。
- `kind == "tunnel"` 的 Flow 表示不透明 CONNECT 隧道，包含 `bytes_client_to_server` / `bytes_server_to_client`，不包含正文。

## 架构与边界

```text
Agent / 应用 / CLI / SDK
        │  HTTP JSON（Bearer Token，仅 127.0.0.1）
        ▼
  Control API ────── FlowStore（有界内存 + NDJSON）
        │
        ▼
  代理引擎（asyncio）──► 上游 HTTP/HTTPS 服务
        │
        ├─ HTTP 明文：解析、记录、转发
        ├─ CONNECT：默认不透明隧道，仅计字节
        └─ CONNECT + --https：本地 CA 签发证书、TLS 终止、上游 TLS 校验
```

**v1.0 范围与限制（明确不做的事）**

- 仅支持 HTTP/1.0、HTTP/1.1 与 HTTP 代理/CONNECT；不支持 HTTP/2、HTTP/3、透明网卡劫持、SOCKS 代理、VPN 或系统级抓包。
- 不支持 WebSocket 或其它 HTTP Upgrade；带 `Upgrade` 的请求会得到 `501` 并记录错误 Flow。
- 不支持按进程名/PID 选择流量；它只处理显式经代理的连接。需要进程级捕获或 WebSocket 帧级解析时，请继续使用参考项目或其它专用工具。
- 请求和响应在转发前完整缓冲，默认单方向消息上限 `16 MiB`（`--max-message-bytes`）；存储正文默认截断到 `1 MiB`（`--max-body-bytes`）。这是调试代理，不是流媒体/大文件下载代理。
- 不支持 Brotli 等非标准库压缩正文的文本解码，原始字节仍会保存并转发。
- 内存只保留最近 `--max-flows` 条（默认 1000）；当前会话的 `flows.ndjson` 持久记录所有 Flow，但控制 API 查询的是内存窗口。跨进程重启不继承旧 Flow。
- 不做 CA 信任库修改、不自动配置系统代理、不自动安装依赖。

## 安全与合规

- 默认绑定 `127.0.0.1`。若改成 `0.0.0.0`，代理会成为局域网可见的开放代理，风险由使用者承担。
- 控制 API 绑定 `127.0.0.1`，Token 位于状态文件 `server.json`（权限尽量设为仅当前用户可读写）。不要打印 Token，不要把状态目录放到版本控制或共享目录。
- 抓包内容可能包含密码、Cookie、Token、个人数据。只捕获你有权调试的流量，按需清理，不要提交导出文件。
- 状态目录中的 `ca/ca.key.pem` 是 CA 私钥。不要分享它；不使用 HTTPS 抓包时请停止代理并删除该 CA 信任。
- 详见 [SECURITY.md](SECURITY.md)。

## 开发与测试

```bash
python -m pip install -e ".[mitm]"
python -m unittest discover -s tests -v
```

- 测试覆盖：Flow 模型、Buffer/截断、gzip、chunked、上游失败/超时、SDK、CLI 生命周期、鉴权、CONNECT 隧道、HTTPS 解密、重放与导出。
- 如果环境没有 `cryptography`，HTTPS 测试会跳过，HTTP/CONNECT 测试仍可运行。
- 贡献指南：[CONTRIBUTING.md](CONTRIBUTING.md)；发布步骤：[docs/releasing.md](docs/releasing.md)。

## 与参考项目的关系

参考项目 `E:\code\generic-sniffer` 提供了验证过的规则过滤、Flow 模型、NDJSON 记录和命令行思路。本仓库保留这些好想法，但为 Agent/多应用集成重新设计了边界：纯 Python、跨平台、显式 HTTPS 开关、本地受鉴权控制 API、可重放与可移植 Skills。ProxyLoom 不复制其 SunnyNet DLL、不要求 Windows 驱动、也不宣称兼容 `.syn/.syn3` 文件格式。

## 许可证

[MIT](LICENSE) © 2026 cnfull2015
