# SunnyNet Full 后端

ProxyLoom v2.1 内置 **官方 SunnyNet Full SDK v1.5.2**（2026-12-02 发布，DLL 启动横幅 `V2026-12-02`）作为可选原生后端，同时保留纯 Python HTTP/HTTPS 引擎。纯 Python 会话的路由、Flow 工具与 v1 兼容层保持不变；Sunny 会话使用 `sunny_*` 工具、独立的事件 ID 和事件存储。

> 来源：[qtgolang/SunnyNet](https://github.com/qtgolang/SunnyNet) · [v1.5.2 Release](https://github.com/qtgolang/SunnyNet/releases/tag/v1.5.2)  
> 随包源码与二进制位于 `src/SunnyNet/`；官方 MIT 许可证与来源/修改说明见 `src/SunnyNet/LICENSE`、`src/SunnyNet/PROXYLOOM_VENDOR.md`。

## 1. 平台与全量范围

- **本发行版内置 Windows x64 的 Full DLL**：`src/SunnyNet/SunnyNet64.dll`，42,759,680 字节，SHA-256 `C3F5FEB36271FEE2E9DF4B5CBCEA6F591CA946DC03D36B907DE030B113009095`，与官方 `1.Full.SDK.7z` 中 `windows/SunnyNet64.dll` 哈希一致；`script_supported=true` 验证为 Full，而不是 Mini。
- 官方 `1.Full.SDK.7z` 还包含 Windows x86、Linux x86/x64/arm/arm64、Android arm64-v8a/armeabi-v7a/x86 的 Full 原生库和头文件（该 Release 资产未包含 macOS 库）。这些平台库没有随 ProxyLoom 发行版打包，也未在本次 Windows x64 环境验证；非 Windows 上原生 Sunny 测试会明确 skip，纯 Python 核心不受影响。
- 官方 `5.Python.7z` 的 Python 包装随包提供。它原本只从当前目录加载 `SunnyNet64.dll`、加载失败会 `exit(1)`；我们做了三处兼容修正（见 `PROXYLOOM_VENDOR.md`）：按包目录/`PROXYLOOM_SUNNY_LIBRARY` 查找原生库并抛 `ImportError`；`Response.get_all_header()` 改调 v1.5.2 实际导出的 `GetResponseAllHeader`（保留旧名回退）；`SunnyHTTPClient.get_error()` 在 DLL 缺少 `HTTPClientGetErr` 导出时返回空串。**没有降级为 Mini，也没有删减官方 API 清单。**
- Python SDK 是 Windows 导向的 ctypes 包装；`PROXYLOOM_SUNNY_LIBRARY` 可指向官方其它平台 Full 库用于实验，但其它平台行为未验证。
- **“全量”口径**：本次接入覆盖官方 Full v1.5.2 原生引擎、官方发布包里的完整 Python 包装公开面（10 个类 186 个方法 + 4 个模块 18 个函数）与六类原生回调事件。官方 Release 另有 C#/C++/Java/Android 示例/绑定，以及约 58 个没有 Python 包装的原始 C 导出（如 Redis 客户端、WebP/图片转换、TCP/WebSocket 客户端、Go Map、底层 Brotli/证书管理器等）；这些原始 C 导出和其它语言绑定不在 `sunny_call` 的目标内，也不随本发行版嵌入。需要它们时请直接使用官方对应 SDK；`sunny_catalog` 只承诺列出官方 Python 包装的全部公开方法。

## 2. 14 个新工具（共 25 个）

| 工具 | 作用 |
| --- | --- |
| `sunny_start` | 启动一个 SunnyNet Full 原生引擎会话，注册 HTTP/WS/WSS/TCP/UDP/脚本全部回调 |
| `sunny_list` | 列出/查看 Sunny 会话（SDK/引擎版本、端口、脚本支持、hold、事件统计） |
| `sunny_stop` | 停止会话、释放 hold、解除本会话打开的驱动/IE 代理，返回最终信息；journal 保留 |
| `sunny_events_list` | 按协议/类型/URL/方法/PID/message_type/搜索/after_id 列出摘要或完整事件 |
| `sunny_event_get` | 读取单条完整事件（请求/响应体、帧、地址、错误、hold 状态） |
| `sunny_events_wait` | 等待匹配的新 Sunny 事件；hold 中的事件在释放前即可见 |
| `sunny_events_clear` | 清空内存事件和本会话 NDJSON journal |
| `sunny_events_export` | 导出完整事件为 JSON 或 NDJSON（返回 `content` 或写 `output_path`） |
| `sunny_script_set` | 在运行中的 Full 会话调用 `set_script_code`（可选 `set_script_page`） |
| `sunny_event_release` | 放行被 hold 的 HTTP/WS/WSS/TCP/UDP 原生回调 |
| `sunny_object_create` / `sunny_object_release` | 创建/释放 `CertManager`、`SunnyHTTPClient`、`Queue` 等 SDK 对象句柄 |
| `sunny_call` | 访问完整官方 Python SDK 的通用桥接（session / event / object / tools 模块） |
| `sunny_catalog` | 返回完整 SDK API 目录（类、方法、签名、文档、模块函数、事件名、值标签） |

CLI 对应命令组：`sunny start/list/stop`、`sunny events list/get/wait/clear/export`、`sunny script set`、`sunny release`、`sunny object create/release`、`sunny call`、`sunny catalog`。`Workspace` 有同名 Python 方法（见 [sdk.md](sdk.md)）。所有工具同时可通过 MCP 和 `POST /v1/tools/<name>` 调用。

## 3. 快速开始

```bash
# 确保服务已启动：proxyloom start（或已有 proxyloom serve）
proxyloom --json sunny start                  # 返回 session_id、proxy_url（默认自动选回环端口）
# 把被测客户端代理设为返回的 proxy_url
proxyloom --json sunny events list --limit 20
proxyloom --json sunny events list --protocol wss --full
proxyloom --json sunny events get se_000001
proxyloom --json sunny events wait --event-type response --timeout 10
proxyloom --json sunny events export capture.sunny.json --format json
proxyloom --json sunny stop                   # 停止活动 Sunny 会话

# 等价启动选项示例（仅在你明确需要且已获授权时使用特权项）
proxyloom --json sunny start --port 0 --install-cert --set-ie-proxy \
  --process-name chrome.exe --driver-mode 0 --hold http --hold-timeout-ms 5000
```

`sunny_start` 的主要选项：

- `port=0`：自动选本机空闲回环端口；`proxy_url` 形如 `http://127.0.0.1:<port>`。
- `hold_protocols=["http"]`（或 `websocket`、`wss`、`tcp`、`udp`）与 `hold_timeout_ms`：启用可交互 hold，详见第 5 节。
- `max_events=5000`、`max_body_bytes=1048576`：内存事件窗口与每个请求/响应/帧的存储截断上限。
- `install_cert=false`、`set_ie_proxy=false`、`random_ja3=false`：默认全关闭；开启证书安装/系统代理需要管理员权限并会改变系统状态。
- `process_names=[]`、`process_pids=[]`、`process_all=false`、`driver_mode=0|1|2`（0=Proxifier，1=NFAPI，2=TUN）：进程/驱动捕获；需要权限，失败会返回 `sunny_driver_failed` 并停止启动流程。
- `proxy_url`/`proxy_timeout`（上游代理）、`dns_server`、`out_router_ip`、`must_tcp`、`disable_tcp`、`disable_udp`、`script_code`。

## 4. 全量事件覆盖

`sunny_start` 注册官方 `set_callback` 的六个回调：HTTP、TCP、WebSocket、UDP、脚本日志、脚本代码。每条事件含 `id`（`se_000001` 递增）、`protocol`、`event_type`、`event_code`、`timestamp`、`pid`、`theology_id`、`message_id`、`context`、`held`/`released`/`hold_expired` 等；`size` 为原始主体/帧大小，超过存储上限时标记 `*_truncated`。

| 协议 | `event_type` | 事件字段要点 |
| --- | --- | --- |
| `http` | `request`, `response`, `error` | `method`、`url`、`status`（响应）、`error`；`request` 子对象存 `headers`/`headers_raw`/`cookies`/`body_base64`/`body_text`/`body_json`/`body_size`/`body_truncated`；响应事件还含 `response` 子对象（`status` 等） |
| `websocket` / `wss` | `connection_success`, `send`, `receive`, `close` | `url`、`secure`、`message_type`（text/binary/close/ping/pong/invalid）、`message_type_code`、`data_base64`、`data_text`、`data_size`/`data_truncated`，连接信息可带 `headers`/`cookies` |
| `tcp` | `about`, `ok`, `send`, `receive`, `close` | `local_addr`、`remote_addr`、原始 `data_base64`/`data_text`；`ok`/`about` 的 `data_text` 也保留原生负载 |
| `udp` | `send`, `receive`, `closed` | `local_addr`、`remote_addr`、`data_base64`/`data_text`/`data_size` |
| `script` | `log`, `code`, `set` | `script` 文本；`set` 还带 `result`；`code` 回调会更新会话 `last_script_code` |

**WSS 识别**：Sunny v1.5.2 在常见的 `CONNECT`+TLS+Upgrade 下把 WSS 事件的 URL 报告为 `https://...`；ProxyLoom 将 `https://` 或 `wss://` WebSocket 事件标为 `protocol="wss"`、`secure=true`。`protocol=websocket` 过滤同时匹配 WS 与 WSS；`protocol=wss` 只匹配安全 WebSocket。WebSocket 的 `connection_success` 可能不携带 message_type，只有数据帧和关闭帧记录消息类型；浏览器/客户端主动发 Ping 等帧由 Sunny 回调按官方枚举上报。

**事件模型与纯 Python Flow 的区别**：Sunny 事件在 `sunny_events.ndjson`，ID 前缀 `se_`，支持 JSON/NDJSON 导出；`flows_*` 的 `flows_list/get/export/replay` 仅处理纯 Python Flow（`f_` 前缀，可导出 HAR）。两类后端可以并行启动不同端口；不要混用两套 ID 或导出格式。

## 5. 实时修改：hold → 查看/调用 → release

Sunny 的 HTTP 请求/响应修改（以及 WS/TCP/UDP 部分事件方法）**只在原生回调尚未返回时生效**。ProxyLoom 用显式 hold 让 Agent/CLI 可以从其它线程或后续命令操作：

```bash
# 1) 启动时 hold HTTP（也可 websocket/wss/tcp/udp；websocket 同时覆盖 WSS）
proxyloom --json sunny start --hold http --hold-timeout-ms 5000
# 2) 在另一终端/脚本发起请求，它会停在 request 回调
# 3) 通过 sunny events 查看已经出现但仍在 hold 的事件
proxyloom --json sunny events wait --event-type request --timeout 5
# 4) 修改（args 为位置参数 JSON 数组；字节用 $bytes_text/$bytes_base64 标签）
proxyloom --json sunny call --target event --event-id se_000001 --object request --method set_header --args '["X-Sunny","modified"]'
proxyloom --json sunny call --target event --event-id se_000001 --object request --method set_body --args '[{"$bytes_text":"changed-body"}]'
# 5) 放行，请求继续；随后出现 response 事件，可继续修改响应
proxyloom --json sunny release se_000001
proxyloom --json sunny events wait --event-type response --timeout 5
proxyloom --json sunny call --target event --event-id se_000002 --object response --method set_status_code --args '[202]'
proxyloom --json sunny call --target event --event-id se_000002 --object response --method set_header --args '["X-Response-Modified","yes"]'
proxyloom --json sunny call --target event --event-id se_000002 --object response --method set_body --args '[{"$bytes_text":"mutated-response"}]'
proxyloom --json sunny release se_000002
```

- hold 事件立即进入事件存储（`held=true, released=false`），`sunny_events_wait`/`events_get` 都能读到当时的快照。**快照是修改前内容**；修改后的效果可通过之后的事件（如回显响应）或客户端最终结果确认。
- `hold_protocols` 按协议生效：会 hold 该协议的所有回调事件（例如 HTTP 的 request、response、error）。每个被 hold 的事件调用一次 `sunny_event_release`；未释放会在 `hold_timeout_ms` 后自动超时放行并标记 `hold_expired=true`，不会永久卡住流量。
- `sunny_stop`、服务 shutdown 会释放所有 hold。不要在 hold 未结束时 `sunny_events_clear`，否则该事件快照/对象不可再查询（原回调仍可靠 release 或超时继续）。
- 支持的对象：`target=event` 时 `object=event`（HTTPEvent/WebSocketEvent/TCPEvent/UDPEvent）、`object=request`、`object=response`（仅 HTTP 事件）；方法名即官方 Python SDK 的对象方法。HTTP 在回调之外调用修改方法大概率无效，必须用 hold（或 Full 脚本引擎）；WS/TCP/UDP 主动发送/关闭可用事件里的 `theology_id` 调用工具函数，后文有说明。
- 测试已端到端验证：held HTTP 请求头/体修改、响应状态码/头/体修改、客户端看到 202 与改写响应、timeout 自动继续。

## 6. 官方 Python SDK 全量桥接

`sunny_catalog` 直接内省随包的官方 Python SDK，返回全部公共类/方法/签名/文档和模块函数。目前 v1.5.2 包装共 **186 个公共类方法**（38 session、26 Request、18 Response、14 HTTPEvent、19 WebSocketEvent、16 TCPEvent、11 UDPEvent、17 CertManager、19 SunnyHTTPClient、8 Queue）与 **18 个公共模块函数**（tcp_tools 2、udp_tools 1、websocket_tools 2、tools 13）。

`sunny_call` 的 `target`：

| target | 调用对象 | 说明 |
| --- | --- | --- |
| `session` | Sunny 会话的官方 `SunnyNet` 实例 | 任意公共会话方法，如 `set_proxy`、`set_dns_server`、`export_cert`、`process_add_pid`、`open_drive`、`un_drive`、`add_http_certRules`；`start`/`stop` 由 ProxyLoom 生命周期接管；`set_callback` 由内部管理，传入会返回 `invalid_arguments` |
| `event` | 捕获事件的官方对象 | 需 `event_id`；`object=event|request|response`；HTTP 修改需 hold，WS/TCP/UDP 的 `send_message`/`close` 等按官方时效 |
| `object` | `sunny_object_create` 创建的对象 | 需 `object_id`；`cert_manager`、`http_client`、`queue`；`queue` 创建后按官方语义先调用 `create` 再 `push/pull_string/release` |
| `tcp_tools`、`udp_tools`、`websocket_tools`、`tools` | 官方公共工具模块函数 | 如 `SendMessage`、`Close`、`GzipCompress`/`GzipUnCompress`、`BrUnCompress`、`PbToJson`/`JsonToPB` 等 |

值标签（JSON 不能直接表达 bytes / SDK 对象，`sunny_call.args` 中用）：

- `{"$bytes_text": "hello"}` → UTF-8 `bytes`；`{"$bytes_base64": "aGVsbG8="}` → 原始 `bytes`。
- `{"$object_id": "so_xxxxxxxx"}` → 创建的对象（如传给 `session.set_cert(cert_manager)`、`add_http_certRules(host, cert_manager, rules)`）。
- 返回的 `bytes` 统一表示为 `{"$bytes_base64": "...", "size": N, "text": "可读文本或空"}`；`ctypes` 指针序列化为地址整数；Python `None` → JSON `null`。WebSocket 主动发送示例：`sunny call --target websocket_tools --method SendMessage --args '[2, <theology_id>, 1, {"$bytes_text":"hello"}]'`（1=文本，2=二进制，8=close，9=ping，10=pong；`SendTarget` 1=客户端，2=服务端，见官方模块常量）。
- `sunny_call` 使用官方 Python SDK 包装层暴露的方法，不绕过包装层直接调用任意 DLL 导出；官方包装层未覆盖的原始 C 导出仍在 `SunnyNet64.dll` 原生接口/官方 C 头文件中，原生 C 头文件与其它平台库在官方 Full SDK 包内，不在本发行版打包。
- 示例：`proxyloom --json sunny call --target session --method set_dns_server --args '["8.8.8.8"]'`；`--target tools --method GzipCompress --args '[{"$bytes_text":"hello"}]'`。

## 7. Script 编辑与脚本事件

- `sunny_start(script_code=...)` 或 `sunny_script_set(code=..., page=...)` 调用官方 `set_script_code`（`set_script_page` 可选）；`sunny_catalog`/`sunny_list` 的 `script_supported` 在 Full 会话为 `true`。
- `ScriptLogCallback` → `protocol=script,event_type=log`；`ScriptCodeCallback` → `protocol=script,event_type=code`，更新 `last_script_code`；调用 `sunny_script_set` 也会记录 `event_type=set`（含 SDK `result`）。全部进入同一事件存储、支持查询/导出/等待。
- Full 的脚本是 SunnyNet 自带引擎能力，不是 ProxyLoom 的沙箱脚本；脚本内容可能执行任意操作，只加载可信代码。ProxyLoom 不解释/校验 Sunny 脚本语义，也不替代官方脚本编辑器/页面。

## 8. 进程/驱动/UDP 与权限边界

以下能力只有在显式选项或 `sunny_call` 下才会触发，且可能修改系统：

- `install_cert=true` 调用 `install_cert_to_system()`（Windows 证书存储，通常需要管理员）；PKI 信任变更后应清理。
- `set_ie_proxy=true` 设置 IE/系统代理；`sunny_stop` 尝试 `cancel_ie_proxy`。
- `process_names/process_pids/process_all` 或 `driver_mode` 调用 `open_drive(mode)`：`0=Proxifier`、`1=NFAPI`、`2=TUN`，需要管理员/驱动；启动失败会清理引擎并报错。
- 也可以运行中通过 `sunny_call target=session --method open_drive --args '[0]'`、`process_add_pid` 等；后果与权限要求相同。
- **验证范围**：本机构建环境为非管理员，无法装载 Sunny 驱动/TUN，因此未做端到端 UDP/进程/TUN 捕获实测；测试已覆盖原生 UDP 回调的映射（伪原生事件直接走 `_on_udp`）、TCP 端到端捕获与主动发送、HTTP 端到端、WS/WSS 端到端。真实 UDP/进程/TUN 请在已授权的管理员窗口验证 `open_drive` 返回与会话事件。
- 官方 Full 存档的其它平台二进制未随包验证；详见第 1 节。

## 9. 事件存储、导出与限制

- 每会话目录 `<home>/sessions/<sunny_session_id>/sunny_events.ndjson`，每条事件一行 JSON；`max_events` 限制内存窗口，`max_body_bytes` 截断单个主体/帧的存储（原大小保留在 `body_size`/`data_size` 与 `_truncated` 标记）；转发本身不被存储截断。被驱逐的事件仍在 journal 中，但不再能通过在线工具查询。`sunny_events_export` 可导出当前内存窗口中的完整事件（`json`/`ndjson`）；没有离线导入 Sunny 事件的工具。
- `flows_*` 工具**不读取** Sunny 事件；`sunny_*` 工具不读取 Flow。HAR 导出只属于 Flow。
- Sunny 事件包含完整头部、Cookie、正文和认证信息；NDJSON 和导出文件请按敏感数据保护。服务 API 仍仅绑定回环 + Bearer Token，但任何能调用服务 API 的本地进程都可读取 Sunny 事件/执行 `sunny_call`，请保护 `<home>/token` 与 `service.json`。
- 服务重启不恢复原生 Sunny 会话（需重新 `sunny_start`）；journal/导出保留在磁盘。停止后 `sunny_stop` 返回最终统计，之后需重新开始会话才能查询新事件。
- 纯 Python 核心的限制仍适用于纯 Python 会话（HTTP/1.x、CONNECT/可选 HTTPS MITM、无 WS/WSS/UDP/进程捕获）；这些限制不再适用于使用 `sunny_start` 的 Full 会话，但 Sunny 后端只随包验证 Windows x64。

## 10. 来源与许可

SunnyNet © 2025 秦天，MIT License；官方仓库 <https://github.com/qtgolang/SunnyNet>。ProxyLoom 的集成代码为 MIT；随包 SunnyNet Python 包装与 DLL 保留官方版权与 `src/SunnyNet/LICENSE`。第三方二进制来源、版本、SHA-256 与本地兼容修正记录在 `src/SunnyNet/PROXYLOOM_VENDOR.md`。
