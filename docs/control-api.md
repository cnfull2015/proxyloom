# 本地控制 API

ProxyLoom 的守护进程同时监听两个回环地址：

- **代理端口**：`proxy_url`，例如 `http://127.0.0.1:8080`，供被测客户端使用。
- **控制端口**：`control_url`，例如 `http://127.0.0.1:8081`，**只绑定 `127.0.0.1`**，用于查询和控制。

控制 API 是同步的 HTTP/1.1 JSON 接口，每个请求返回后关闭连接。SDK 和 CLI 都是它的客户端。

## 鉴权

`start --json` 输出不会包含 Token。Token 存储在 `<home>/server.json` 的 `control_token` 字段，权限在支持的平台尽量设为仅当前用户可读写。

除 `GET /health` 外，每个请求必须带：

```http
Authorization: Bearer <control_token>
```

缺少或错误 Token 返回 `401`，不会回显 Token。不要把 Token 放在 URL、浏览器代码、日志、截图或 Git 仓库中。

## 路由

| 方法 | 路径 | 请求体 | 成功响应 |
| --- | --- | --- | --- |
| GET | `/health` | — | `{"ok":true,"service":"proxyloom","version":"1.0.0"}`（不需要鉴权） |
| GET | `/status` | — | 守护进程状态，同 `status --json` |
| GET | `/flows` | — | `{"flows":[...],"returned":N,"in_memory":N}` |
| GET | `/flows/{id}` | — | `{"flow":{...完整 Flow...}}` |
| DELETE | `/flows` | — | `{"cleared":N}` |
| POST | `/replay` | JSON（见下） | `{"flow":{...重放产生的新 Flow...}}` |
| POST | `/shutdown` | 任意/空 | `{"ok":true,"stopping":true}`，随后退出 |

`GET /flows` 默认返回摘要。查询参数：

| 参数 | 说明 |
| --- | --- |
| `full=1` | 返回完整 Flow 对象（SDK 的 `flows()` 使用）；省略/`0` 为摘要 |
| `kind=http\|tunnel` | 按 Flow 类型过滤 |
| `method=POST` | 方法不区分大小写 |
| `host=PATTERN` | 主机名，不区分大小写；支持 `*`/`?` shell 通配（例如 `*.example.test`） |
| `status=200` | 精确 HTTP 状态码；代理失败 Flow 的 `status` 为 `null`，无法用该参数匹配 |
| `path=TEXT` | 路径+查询串的大小写不敏感子串；**不是**通配符 |
| `search=TEXT` | URL、头、解码正文、错误信息的大小写不敏感子串 |
| `replay_of=f_000001` | 只返回该原始 Flow 的重放结果（`replay_of` 精确匹配） |
| `limit=N` | 1..5000，默认 50；结果按最新在前 |

响应示例：

```json
{
  "flows": [
    {
      "id": "f_000001",
      "kind": "http",
      "status": 200,
      "method": "GET",
      "url": "http://127.0.0.1:9000/api/items",
      "path": "/api/items",
      "duration_ms": 12.4,
      "request_body_size": 0,
      "response_body_size": 8
    }
  ],
  "returned": 1,
  "in_memory": 1
}
```

完整 Flow 的字段说明见 [README](../README.md#flow-数据模型) 和 [CLI 参考](cli.md)。

## 重放请求体

```json
{
  "id": "f_000001",
  "headers": {
    "X-Debug": "1",
    "Authorization": null,
    "Content-Type": "application/json"
  },
  "body_base64": "eyJwcm9iZSI6dHJ1ZX0=",
  "timeout": 10
}
```

- `id` 必填。只支持 `kind == "http"`；隧道返回 `400 replay_failed`。
- `headers` 可选。键大小写不敏感地覆盖原请求头；值为 `null` 表示删除该头。非法头名返回 `400`。
- `body_base64` 可选。省略时用原始完整请求体；原始请求体被 `max_body_bytes` 截断时必须提供该字段或通过 CLI/SDK 的 body 覆盖。
- `timeout` 可选，数值，`0.05..300` 秒。
- 响应 `200` 表示控制请求已处理并产生了一条新 Flow。上游失败时仍返回 `200`，新 Flow 的 `status` 为 `null`、`error` 有值；调用方必须检查 Flow。
- 失败状态：`404` Flow 不存在；`409` 截断请求体未提供覆盖；`400` 参数/头/超时无效；`413` 覆盖正文超过 `max_message_bytes`；`500` 内部错误。

## 错误格式

所有非 2xx 响应的 JSON：

```json
{
  "error": {
    "code": "replay_failed",
    "message": "original request body was truncated by max_body_bytes; supply an explicit body override"
  }
}
```

| HTTP 状态 | `code` 示例 | 含义 |
| --- | --- | --- |
| 400 | `invalid_request` / `replay_failed` | 查询参数、JSON、头、路径、超时或重放对象无效 |
| 401 | `unauthorized` | Bearer Token 缺失或错误 |
| 404 | `flow_not_found` / `not_found` | Flow 或路由不存在 |
| 405 | `method_not_allowed` | 已知路径使用了不支持的方法 |
| 409 | `replay_failed` | 原始请求正文被截断，无法无损重放 |
| 413 | `replay_failed` | 覆盖后的正文超过上限 |
| 500 | `internal_error` | 控制 API 内部错误；检查日志 |

## 安全模型

- 控制 API 无法通过 `--host` 修改绑定地址，始终是 `127.0.0.1`。
- 设计目标是单用户、单机、短生命周期的调试代理，不是多租户服务；没有 CORS、TLS、速率限制或角色模型。
- 任何能读取 `<home>/server.json` 的本机进程都能控制代理并读取抓包（其中本来也可能包含敏感数据）。请保护该目录，不要将其放在共享/同步目录中。
- 停止代理后 `server.json` 被删除。异常退出后若 `/health` 不可达，`proxyloom stop` 会清理陈旧状态。
