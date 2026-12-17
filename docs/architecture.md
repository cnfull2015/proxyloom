# 架构与实现说明

## 模块

```text
src/proxyloom/
├── __init__.py      公共 SDK 导出
├── __main__.py      python -m proxyloom
├── _version.py      版本单一来源
├── cli.py           argparse CLI、人类可读渲染、退出码
├── client.py        Proxy（管理生命周期）与 ProxyClient（控制 API）
├── daemon.py        detached 启动、健康等待、状态清理、优雅停止
├── errors.py        SDK/CLI 异常层级
├── config.py        Settings 与状态目录解析
├── models.py        Flow dataclass 与 wire JSON 映射
├── store.py         FlowStore：线程安全有界内存 + NDJSON 会话日志
├── proxy.py         asyncio 代理引擎：HTTP、CONNECT、HTTPS MITM、重放
├── httpio.py        HTTP/1.x 严格头/体解析（Content-Length、chunked、EOF）
├── control.py       loopback 控制 API、Bearer 鉴权、路由
├── server.py        ProxyServer 组合根：绑定端口、状态文件、清理
├── ca.py            cryptography 本地 CA 与叶证书缓存
└── util.py          头归一化、压缩/文本解码、原子 JSON 文件等
```

## 运行生命周期

1. CLI `start` 或 SDK `Proxy.start()` 校验 `Settings`，检查同 `home` 是否已有健康实例。
2. 通过 `python -m proxyloom run ...` 启动 detached 子进程，把 stdout/stderr 写入 `<home>/proxyloom.log`。
3. 子进程中的 `ProxyServer.start()`：
   - 若 `--https`，加载/创建 CA（需要 `cryptography`），然后启动 `ProxyEngine`；
   - 在 `127.0.0.1:<control_port>` 启动 `ControlServer`；
   - 将 Token、实际端口、PID、CA 路径写入 `<home>/server.json`（原子替换，尽量 0600）。
4. 父进程轮询 `/health`，确认后返回公开状态；后台线程回收子进程句柄。
5. `stop` 或 `POST /shutdown` 触发 `serve_forever()` 返回；`ProxyServer.stop()` 依次关闭控制端口、代理引擎的任务、FlowStore，最后删除自己的状态文件。

`--port 0` 和 `--control-port 0` 由操作系统分配实际端口，`server.json` 与 `start --json` 报告真实值。

## 连接处理

- 代理对每个客户端连接读取**一个** HTTP 请求（或 CONNECT），处理完后发送 `Connection: close` 并关闭连接。
- 上行请求统一发送 `Connection: close`，不重用上游连接。这样简化了请求边界与失败隔离；高并发或长连接场景不是本版本的目标。
- HTTP 请求行接受 absolute-form（`GET http://host/path HTTP/1.1`）和经 CONNECT 隧道内的 origin-form（`GET /path HTTP/1.1`）。普通代理请求没有 `Host` 且不是 absolute URL 时返回 `400`。
- 请求体：严格解析 `Content-Length` 或 `Transfer-Encoding: chunked`；两者同时出现、冲突长度、超限或畸形分块会被拒绝。`Expect: 100-continue` 在读取正文前向客户端发送 `100 Continue`。
- 响应体：支持 `Content-Length`、chunked、无框架头时读到连接关闭；`HEAD`/`1xx`/`204`/`205`/`304` 按无正文处理；跳过 `100`/`103` 等 interim 响应。`101 Switching Protocols` 被拒绝。
- 转发到客户端时：去掉 hop-by-hop 头，解块后的正文重新加 `Content-Length`，保留 `Content-Encoding` 与原始字节。`Set-Cookie` 的多值在 Flow 里用换行分隔，避免丢失。
- 请求体先完整读入内存（上限 `max_message_bytes`，默认 16 MiB），再完整接收上游响应体后写回客户端。超过上限的请求可能直接返回 `413` 并关闭；超限响应导致 `502` 错误记录。这个取舍换取稳定记录和重放。

## 记录模型

`Flow` 是核心模型。HTTP Flow 保存请求/响应头（转小写；重复值按逗号、Cookie 用 `; `、Set-Cookie 用换行合并）和可捕获的原始字节。`max_body_bytes` 只限制**存储**的字节数，不截断转发流量；`body_truncated` 表示捕获不完整。

`Flow.to_dict()` 输出 canonical JSON：原始字节的 base64、文本解码视图、可选 JSON 解析。`Flow.from_dict()` 重建 dataclass。

`FlowStore` 在单个 asyncio 事件循环线程中被调用，同时加 `RLock` 以防未来线程使用。它维护：

- `OrderedDict` 内存窗口（最多 `max_flows`），超过时丢弃最旧条目并增加 `dropped`；
- 一个 append 模式打开的 `flows.ndjson` 会话日志（创建时截断/覆盖），每条完整 Flow 一行；
- 单调递增 ID `f_000001`；`flows clear` 清空内存并截断日志，但 ID 不回到 000001，避免已引用 ID 混淆。

重新启动代理会开始新会话，旧 Flow 不再通过 API 可查（旧日志文件被覆盖）。

## CONNECT 与 HTTPS MITM

### 不透明隧道（默认）

收到 CONNECT 后，先连接上游目标再返回 `200 Connection Established`，然后在两个方向搬运字节并计数；一侧 EOF 时对另一侧半关闭，等待上游到客户端的结束。记录 `kind: "tunnel"` 的 Flow。连接失败时返回 `502`/`504` 并记录无 `status` 的错误 Flow。

### `--https` 拦截

1. 根据 CONNECT 的主机名/IP，通过本地 CA 获取缓存的 TLS 服务器上下文：RSA 2048 叶证书、SAN 匹配 DNS 或 IP、90 天有效期、服务器认证 EKU、TLS 1.2 最低版本、ALPN `http/1.1`。
2. 向客户端返回 200，再 `StreamWriter.start_tls(server_context)` 完成客户端侧握手。失败会被记录为 `kind: "tunnel"`、带 `client TLS handshake failed` 错误的 Flow。
3. 在解密的流上读取一个 HTTP/1.1 请求，走与明文相同的 HTTP 交换逻辑，但 `scheme="https"`、`mitm=True`；上游使用 `ssl.create_default_context()`（可加 `--upstream-ca` 或测试时 `--insecure-upstream`）并校验主机名。
4. 成功的 MITM 请求只记录一条 `kind: "http"` 的 Flow，不额外记录成功的 CONNECT 隧道。

使用 `cryptography` 生成/加载密钥和证书，文件写入 `<home>/ca`；未安装时只有 `--https`/`ca init` 报可操作的错误，基础代理仍可运行。

## 重放

重放不经过代理监听端口，而是由代理引擎直接把原请求（新的连接）发往原上游：

- 输入是原 Flow 的 method、scheme/host/port/path 与完整捕获的请求体；若原请求体被截断则要求显式提供完整覆盖。
- 合并头覆盖后去掉 hop-by-hop 与旧的 `Content-Length`，重新计算长度并加 `Connection: close`。
- 发起新交换，写入一条 `source="replay"`、`replay_of=<原id>` 的新 Flow，绝不修改原 Flow。
- 控制 API 等待上游请求完成（最长上游超时）后才返回新 Flow；上游网络失败记录为带 `error` 的新 Flow。

隧道 Flow 无法重放。

## 安全边界

- 代理默认仅绑定 `127.0.0.1`；控制 API 永远仅绑定 `127.0.0.1`。
- 状态文件与私钥采用尽力而为的 0600 权限（Windows 上受 ACL 继承影响）。
- 没有任意的请求改写/注入规则、脚本引擎或对公网开放的管理控制台。这个版本专注于可审计的捕获、查询与重放。
- 错误响应不回显 Token 或请求正文；日志记录错误类型而非完整正文。

## 与参考项目 `generic-sniffer` 的取舍

| 参考项目 | ProxyLoom v1.0 |
| --- | --- |
| Windows x64 + SunnyNet64.dll，进程可按名称/PID 锁定 | 纯 Python，跨平台；只处理显式代理流量 |
| HTTP/HTTPS/WS/WSS 帧级捕获 | HTTP/1.1 + CONNECT；HTTPS 可选 MITM；WebSocket/Upgrade 明确 `501` |
| .syn/.syn3/.sy4 导入导出与 protobuf 探测 | 不兼容官方记录格式；JSON/NDJSON/HAR；不解码 protobuf |
| 进程内 SDK + 回调，CLI 以前台为主 | 本地守护进程 + 受鉴权控制 API + managed SDK + 机器可读 CLI + Skills + 重放 |
| 安装 SunnyNet 系统证书、设置 IE 代理 | 明确显式 `--https`；不自动安装 CA/改系统代理 |

需要进程级或 WebSocket 帧级捕获时，ProxyLoom 不是替代品；两者可以共存：用专用工具做深度协议捕获，用 ProxyLoom 给 Agent/应用提供统一的 HTTP 调试接口。
