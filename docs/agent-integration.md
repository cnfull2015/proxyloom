# Agent 与应用集成指南

ProxyLoom 为四类调用方提供同一套能力：Agent Skills、命令行、Python SDK、以及任意语言都可用的本地控制 API。

## 1. 选择集成方式

| 调用方 | 推荐方式 | 入口 |
| --- | --- | --- |
| Codex、WorkBuddy、DeepSeek Harness 等 Agent | Skill + CLI `--json` | [`skills/proxyloom/SKILL.md`](../skills/proxyloom/SKILL.md) |
| Shell 脚本、CI、测试包装 | CLI | `proxyloom start/status/flows/wait/replay/stop` |
| Python 应用 | SDK | `from proxyloom import Proxy, ProxyClient` |
| Node、Go、Java 等其它应用 | 控制 API 或子进程调用 CLI | `control_url` + `server.json` Token |

## 2. 给 Agent 安装 Skill

技能包在 [`skills/proxyloom/`](../skills/proxyloom/SKILL.md)，包含：

- `SKILL.md`：触发条件、标准流程、HTTPS 授权要求、安全边界、已知限制。
- `references/cli.md`：CLI 参数、JSON 输出和退出码。
- `references/sdk.md`：SDK 与控制 API。
- `references/workflows.md`：常见调试/重放/清理配方。

通用安装步骤：

1. 在 Agent 执行命令的环境里安装 ProxyLoom（含 `mitm` 可选依赖），确认 `proxyloom --version` 或 `python -m proxyloom --version` 可用。
2. 将**整个** `skills/proxyloom/` 文件夹复制或导入到该 Agent 的 Skills 目录/管理界面。不同客户端的发现目录会随版本和 Profile 变化；常见约定是 `~/.agents/skills/<skill-name>/` 或各客户端自己的 `skills/` 目录，请以客户端实际文档或设置为准。
3. 刷新技能列表，向 Agent 提出具体任务，例如：

   > 使用 proxyloom 技能，用独立的 home 启动代理，抓取 `curl` 对 `http://127.0.0.1:9000/api/items` 的请求，确认响应 JSON 中 `status == "ok"`，然后停止代理。

客户端说明：

- **Codex**：把文件夹放到其配置的 skills 目录（使用 Agent Skills 约定的版本会读取 `SKILL.md`）；重启会话或刷新技能后使用。
- **WorkBuddy**：通过其技能/扩展管理导入该文件夹，或复制到它的本地技能目录；技能正文不依赖任何专有接口。
- **DeepSeek Harness**：让该文件夹对当前 Profile/会话的技能发现机制可见（使用其技能目录配置或导入方式）；具体路径随安装版本变化。技能只调用 `proxyloom` CLI，不依赖 DSH 内部 API。
- 其它 Agent：只要能读取本地 `SKILL.md` 或把其内容加入指令，就能使用。

环境提示：守护进程在子进程中运行，会使用启动它的 Python 环境。若 `proxyloom start --https` 报缺少 `cryptography`，请在实际运行命令的同一个 Python 环境里安装 `proxyloom[mitm]`。

## 3. 给 Agent 的任务约定

建议在提示词中明确：

- 允许调试的目标 URL/主机和授权范围。
- 用独立的 `--home`，用 `--port 0 --control-port 0` 避免端口冲突。
- 是否允许开启 HTTPS 抓包；如果允许，客户端是否允许临时信任本地 CA。
- 抓取哪些请求（method/path/host），需要检查或重放哪些字段。
- 结束时要 `stop`，并清理/导出哪些数据。

技能内置的建议流程：

```bash
proxyloom --home .proxyloom-agent --json start --port 0 --control-port 0
# 解析 proxy_url；让客户端经 proxy_url 发送请求
proxyloom --home .proxyloom-agent --json wait --after-id f_000000 --method POST --path /api --timeout 10
proxyloom --home .proxyloom-agent --json flows get f_000001
proxyloom --home .proxyloom-agent --json replay f_000001 --header "X-Debug: agent"
proxyloom --home .proxyloom-agent stop
```

多个 Agent 同时运行时，每个 Agent 使用自己的 `--home`，不要共享 `server.json`、抓包日志或 CA 目录。

## 4. Python 应用集成

```python
from proxyloom import Proxy

with Proxy(home=".proxyloom-app", port=0, https=False) as proxy:
    print(proxy.url)
    # 将 proxy.url 传给被测 HTTP 客户端，然后发请求
    flow = proxy.wait_for(lambda f: f.path.startswith("/api/"), timeout=15)
    print(flow.status, flow.response_json)
```

如果应用不是 Python 进程，可以让同一个应用生命周期管理器调用 CLI：

```text
proxyloom --home <dir> --json start --port 0 --control-port 0
proxyloom --home <dir> status --json
proxyloom --home <dir> stop
```

从 `start --json` 的 `proxy_url` 配置被测客户端，从 `control_url` 和状态文件里的 Token 调用控制 API。不要将 Token 写进日志、URL 查询参数或前端页面。

## 5. 非 Python 应用通过控制 API 接入

`start` 之后读取 `<home>/server.json`：

```json
{
  "control_url": "http://127.0.0.1:52342",
  "control_token": "<secret>",
  "proxy_url": "http://127.0.0.1:52341"
}
```

每次请求带 `Authorization: Bearer <control_token>`（只有 `/health` 不需要）。Node.js 18+ 示例：

```javascript
import fs from "node:fs";
import path from "node:path";

const home = process.env.PROXYLOOM_HOME ?? path.join(process.env.HOME ?? process.env.USERPROFILE, ".proxyloom");
const state = JSON.parse(fs.readFileSync(path.join(home, "server.json"), "utf8"));
const headers = { Authorization: `Bearer ${state.control_token}` };

const list = await (await fetch(`${state.control_url}/flows?limit=20`, { headers })).json();
console.log(list.flows.map(f => `${f.id} ${f.status} ${f.method} ${f.url}`));

const one = await (await fetch(`${state.control_url}/flows/${list.flows[0].id}`, { headers })).json();
console.log(one.flow.response?.body_json);

// 重放（body_base64 可选；不传则使用原始请求体）
const replay = await (await fetch(`${state.control_url}/replay`, {
  method: "POST",
  headers: { ...headers, "Content-Type": "application/json" },
  body: JSON.stringify({ id: list.flows[0].id, headers: { "X-Debug": "node-app" } }),
})).json();
console.log(replay.flow.id, replay.flow.replay_of);
```

接口清单与错误格式见 [control-api.md](control-api.md)。控制 API 只绑定本机回环，无 CORS 支持，不应暴露给浏览器或公网。

## 6. 让应用客户端走代理

- `curl`：`curl --proxy http://127.0.0.1:8080 http://127.0.0.1:9000/api/items`。
- Python `http.client`：连接到代理的 `host:port`，HTTP 请求行使用绝对 URL（`GET http://host:port/path HTTP/1.1`），`Host` 头指向目标；HTTPS 用 `HTTPSConnection(proxy_host, proxy_port)` + `set_tunnel(target_host, target_port)`，并给 `SSLContext` 配置需要的 CA。
- Python `urllib`/`requests`/Node 库等会读取环境或显式 `proxies` 配置，并且可能因 `NO_PROXY`/`no_proxy` 自动绕过 `localhost`、`127.0.0.1`。测试本机服务时请为被测客户端显式指定代理并临时清除/覆盖绕过规则。
- 本版本不自动改系统代理，也不建议这样做；只让需要调试的进程/客户端走代理。

HTTPS 客户端信任配置见 [https-mitm.md](https-mitm.md)。
