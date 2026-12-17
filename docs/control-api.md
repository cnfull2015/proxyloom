# 本地 Tool HTTP API（v2）

`proxyloom serve` 在回环地址上同时提供代理会话和 **Tool HTTP API**。MCP 适配器、一次性 CLI、Python SDK 都只是这个 API 的薄客户端。

- **绑定地址**：始终 `127.0.0.1`，不提供对外监听选项。
- **默认端口**：`18788`（`--api-port` 可改；`0` 自动分配）；实际 URL/端口写入 `<home>/service.json`。
- **鉴权**：除 `GET /health` 外全部要求 `Authorization: Bearer <token>`。Token 来自 `PROXYLOOM_TOKEN`（env/.env），否则复用/生成 `<home>/token` 并写入 `service.json`；两者均 0600。
- **响应**：JSON、`Content-Length`、`Connection: close`、`Cache-Control: no-store`。

## 端点

| 方法 | 路径 | 鉴权 | 说明 |
| --- | --- | --- | --- |
| GET | `/health` | 否 | `{"ok":true,"service":"proxyloom","version":"2.0.0"}` |
| GET | `/v1/status` | 是 | 服务状态：`running`、`version`、`pid`、`started_at`、`uptime_ms`、`home`、`api{url,host,port}`、`default_session_id`、`sessions[]`、`active_session_id` |
| GET | `/v1/tools` | 是 | `{"tools":[MCP 兼容的工具定义...]}`（11 个） |
| POST | `/v1/tools/{name}` | 是 | 请求体是工具参数 JSON 对象（省略/空体视为 `{}`）；调用通用工具层 |
| POST | `/v1/shutdown` | 是 | 返回 `{"ok":true,"stopping":true}` 后优雅停止服务 |

### 工具调用信封

成功（HTTP 200）：

```json
{"ok": true, "tool": "flows_list", "result": {"flows": [], "total": 0, "returned": 0, "source": {"type": "session", "session_id": "ps_ab12cd34"}}}
```

工具/参数/业务错误（HTTP 200，便于客户端统一解析）：

```json
{"ok": false, "tool": "flows_get", "error": {"code": "flow_not_found", "message": "flow not found: f_999999"}}
```

参数 `details` 可能存在（例如 replay 错误的 `status`）。`invalid_arguments`、`unknown_tool`、`flow_not_found`、`no_active_session`、`timeout`、`replay_failed`、`file_not_found`、`invalid_capture_file` 等都通过该信封返回；MCP 中映射为 `isError: true`，CLI 中打印 JSON 错误到 stderr 并返回退出码。

其它错误：

- `400` `invalid_json`/`invalid_request`：请求体不是 JSON 对象等。
- `401` `unauthorized`：Token 缺失或错误。
- `404`/`405`：路径或方法错误。
- `500` `internal_error`：服务内部错误（检查日志）。

成功信封中的 `result` 与 MCP `structuredContent`、`Workspace`/`ServiceClient` 返回值是同一 payload。

## 工具清单

完整 JSON Schema 以 `/v1/tools` 或 `proxyloom --json tools list` 为准。摘要：

| 工具 | 参数（`?` 可选） | 结果 payload |
| --- | --- | --- |
| `proxy_start` | `host=127.0.0.1`, `port=0`, `https=false`, `upstream_ca_file`, `insecure_upstream=false`, `max_body_bytes=1048576`, `max_message_bytes=16777216`, `max_flows=1000`, `timeout=30` | `{"session": info}` |
| `proxy_list` | `session_id?` | `{"sessions":[...], "active_session_id": "ps_..."}` |
| `proxy_stop` | `session_id?`（默认活动会话） | `{"session": final info}` |
| `flows_list` | `session_id?`, `file?`, `kind?`, `method?`, `host?`, `status?`, `path?`, `search?`, `replay_of?`, `limit=20`, `full=false` | `{"flows":[...], "total": N, "returned": N, "source": {...}}` |
| `flows_get` | `flow_id`, `session_id?`, `file?` | `{"flow": full Flow}` |
| `flows_wait` | `session_id?`, `after_id?`, `timeout=10`, 过滤字段 | `{"flow": full Flow}`；超时 `error.code="timeout"` |
| `flows_replay` | `flow_id`, `session_id?`, `file?`, `headers?`, `body_text?`, `body_base64?`, `timeout?` | `{"flow": new full Flow}` |
| `flows_clear` | `session_id?` | `{"cleared": N, "session_id": "..."}` |
| `flows_export` | `session_id?`, `file?`, `format=json`, `output_path?`, `limit=5000`, 过滤字段 | `{"format", "count", "source", "content"}` 或 `{"format","count","source","path"}` |
| `ca_show` | — | `{"exists", "cert_path", "key_path", "directory", "fingerprint_sha256"}` |
| `ca_init` | — | 同 `ca_show`（必要时创建） |

`session info` 字段：`session_id`（`ps_` 前缀）、`active`、`host`、`port`、`proxy_url`、`https`、`ca_cert`、`ca_fingerprint_sha256`、`journal_path`、`created_at`、`stats`、`settings`。

### 来源选择规则

- 在线/离线通用：`session_id` 选择活动会话，`file` 选择 ProxyLoom JSON 导出或 NDJSON 抓包文件；**两者不能同时提供**（`source_conflict`）。都不提供时使用当前活动会话（无活动会话时 `no_active_session`）。
- 离线 `file` 的路径在服务主机上解析；CLI 会在发送前把本地相对路径转成绝对路径。MCP 调用者请传服务机上的绝对路径或确认服务工作目录。HAR 只能作为导出格式，不能作为 `file` 输入（`invalid_capture_file`）。
- `flows_wait` 仅支持在线会话。
- `flows_replay` 单独传 `file` 时：从文件加载原始 Flow，使用临时引擎重放，不写入任何在线会话；`file` + `session_id`：原始 Flow 来自文件，新 Flow 写入该在线会话；不传 `file`：从目标会话按 id 加载并写入目标会话。
- 离线过滤与在线会话使用同一个 `filter_flows` 实现和相同的参数语义。

### `flow_id` / `after_id`

Flow id 形如 `f_000001`，每个会话内部单调递增（清空后继续递增）。`flows_wait.after_id` 必须是 `f_` 加数字，忽略数值小于等于它的 Flow。`replay_of` 指向原始 Flow id。

## 并发与阻塞

API 服务器为每个连接创建任务；工具调用通过工作线程执行，因此 `flows_wait`、`flows_replay`、`proxy_start` 等阻塞操作不会阻塞 `/v1/status` 或其它工具调用。`flows_wait` 在等待循环中检查服务关闭与目标会话是否仍存活；客户端超时前若收到响应则正常返回。工具调用默认最多等待直到其自身超时（ServiceClient 自动给 HTTP 超时增加余量）。

## 错误与安全边界

- 服务只有单机单用户模型：loopback、Bearer Token、无 TLS、无 CORS、无限流。不要暴露到网络；保护 `<home>/service.json`、`token`、`.env`。
- `output_path` 允许写到服务进程有权限写入的路径；MCP 宿主调用时尤其要注意避免任意文件覆盖，建议 Agent 只导出到明确的工作目录。
- 在线代理默认绑定 `127.0.0.1`（可在会话 `host` 参数中改为其它地址，风险由使用者承担）。HTTPS CA 私钥在 `<home>/ca/`，不要分享。
- 服务重启不会继承活动会话；journal 文件保留在每个会话的 `journal_path`，可用离线工具读取。

## 旧版 v1 Control API（兼容保留）

v1 的 `ProxyServer`（由旧版 Python SDK `Proxy` 使用，通过 `proxyloom run` 启动）仍提供另一套 REST 控制 API：`GET /health`、`/status`、`/flows`、`/flows/{id}`、`DELETE /flows`、`POST /replay`、`/shutdown`，以及旧 CLI 的 `server.json` 控制端口模型。它位于**独立的 legacy 守护进程**中，不是 v2 `serve` API；新应用应使用本文档的 `/v1/tools` 接口。旧 `ProxyClient` 不能连接 v2 服务；请使用 `ServiceClient`/`Workspace`。
