# HTTPS 抓包（MITM）指南

ProxyLoom 默认**不**解密 HTTPS：`CONNECT` 请求被当作不透明 TCP 隧道，只记录目标、端口、耗时、双向字节数和错误。只有显式使用 `--https` 才会启用 TLS 终止与正文捕获。

## 启用条件

- 安装可选依赖：`python -m pip install -e ".[mitm]"`（或发布后 `pip install "proxyloom[mitm]"`）。
- 有权限调试被测流量。Decrypting HTTPS 会暴露请求/响应正文（包括凭据），只能在你拥有或获授权的环境中使用。
- 被测客户端能够信任 ProxyLoom 的本地 CA。
- 本地 `proxyloom serve` 服务正在运行（或由 `proxyloom start` 启动）。

## 工作流程

```bash
proxyloom --home .proxyloom-agent --json start --api-port 0 --proxy-port 0 --https
proxyloom --home .proxyloom-agent --json ca show
```

也可以让长期运行的 `proxyloom serve --https` 直接提供默认的 HTTPS 会话，或在其它会话之外用 `proxyloom --json proxy start --https --port 0` 创建单独的 HTTPS 会话。会话 JSON 中的 `ca_cert`、或 `ca show` 的 `cert_path` 通常为 `<home>/ca/ca.cert.pem`；将该路径作为 CA 信任给测试客户端，而不是要求客户端禁用证书校验。

### Python（http.client）

```python
import http.client
import ssl
from urllib.parse import urlsplit

proxy_url = urlsplit("http://127.0.0.1:52341")  # 替换为会话 JSON 返回的 proxy_url
ca_path = r"<home>\ca\ca.cert.pem"
target_host, target_port = "api.example.test", 443

context = ssl.create_default_context(cafile=ca_path)
conn = http.client.HTTPSConnection(proxy_url.hostname, proxy_url.port, context=context, timeout=10)
conn.set_tunnel(target_host, target_port)
conn.request("GET", "/v1/items")
response = conn.getresponse()
print(response.status, response.read())
conn.close()
```

此时 `conn` 先向代理发送 `CONNECT api.example.test:443`，随后与代理出示的 `api.example.test` 证书进行 TLS；代理再以自己的系统 CA 校验去连接真实上游。

### curl

```bash
curl --proxy http://127.0.0.1:52341 \
     --cacert .proxyloom-agent/ca/ca.cert.pem \
     https://api.example.test/v1/items
```

> Windows 自带的 `curl.exe`（Schannel 后端）通常不读取 `--cacert`。在这种环境请使用 Python 示例、带 OpenSSL 后端的 curl，或经用户明确授权把 CA 导入当前用户信任库并在结束后删除；不要用 `--insecure` 绕过证书校验。

### Node.js

Node 的 TLS 栈可以通过 `NODE_EXTRA_CA_CERTS` 读取额外 CA（只影响该进程环境）：

```bash
NODE_EXTRA_CA_CERTS=.proxyloom-agent/ca/ca.cert.pem \
  HTTPS_PROXY=http://127.0.0.1:52341 node app.mjs
```

### 其它客户端

- 支持 `--cacert`/`cafile` 或 `SSL_CERT_FILE` 的 OpenSSL 系客户端可只在测试进程中指定 CA。
- 浏览器通常需要导入到用户级证书存储；这是更改系统/浏览器信任，请先获得明确授权，并在完成后删除信任。ProxyLoom 不会代做这一步。
- 固定证书（certificate pinning）的移动/桌面应用不会因为信任 ProxyLoom CA 就允许拦截；请使用应用提供的测试/调试构建或关闭 pinning 的测试配置。

## 上游 TLS 校验

默认 `upstream_verify=True`，使用系统信任库验证上游服务器证书与主机名。可在 `serve`/`start` 的默认会话，或 `proxy start` 的会话参数中使用：

| 参数 | 作用 |
| --- | --- |
| `--upstream-ca PATH` | 在系统信任库之外加载额外的上游 CA bundle（PEM）。内部私有 CA 场景首选。 |
| `--insecure-upstream` | 关闭上游证书与主机名校验。**只用于明确授权的本地测试**；会让代理连接易受中间人攻击，且不会解决客户端对 ProxyLoom CA 的信任问题。 |

上游校验失败时：客户端（已信任 ProxyLoom CA）会收到代理返回的 `502` JSON；Flow 的 `status` 为 `null`，`error` 含 `upstream connection failed...`，可在 `flows get` 中查看。可以通过 `--timeout` 调整上游/客户端读写超时。

## CA 文件与隐私

状态目录 `<home>/ca/` 通常包含：

- `ca.cert.pem`：本地根 CA 证书，可公开给要信任它的测试客户端。
- `ca.key.pem`：CA 私钥，仅本机当前用户可读；**绝不可分享或提交**。
- `leaf.key.pem`：共享的叶证书私钥，同样敏感。
- `hosts/*.pem`：按主机缓存的叶证书链，有效期 90 天，自动签发/续期。

CA 默认有效期 10 年；叶证书 90 天并在过期前一天自动重签。CA 由 `cryptography` 生成 2048 位 RSA 密钥。私钥不加密保存（依赖状态目录访问权限），这是本地开发工具的权衡；在共享机器上请使用受限的 `--home` 目录并及时清理。

### 重新生成 CA

1. 停止使用该 home 的服务/会话（`proxyloom --home <dir> stop`，以及其它使用同一 home 的服务）。
2. 删除（仅）该状态目录的 `ca/` 目录。
3. 再次启动 `serve`/`start --https`/`proxy start --https`，或在服务运行时执行 `proxyloom --home <dir> --json ca init`。
4. **从所有客户端移除旧 CA 信任，再添加新证书**；否则会继续出现不受信任错误，或（若保留旧 CA）新证书不被信任。

`ca init`/`ca show` 是发往本地服务的工具调用（需要服务运行）；`ca init` 需要 `cryptography`。`ca show` 不需要 `cryptography` 也能显示路径，指纹在可用时显示。共享 `<home>/ca/` 的多个会话复用同一 CA。

## 作用范围与限制

- 开启 `--https` 后，代理对所有 `CONNECT host:port` 都尝试做 TLS 终止；若客户端 CONNECT 到非 TLS 服务，客户端握手会失败并记录为隧道级错误。需要不透明隧道时不要启用 `--https`。
- 纯 Python 会话仅支持通过 CONNECT 建立的 TLS 上的 HTTP/1.1；在 TLS 中协商 ALPN 为 `http/1.1`，不支持 HTTP/2、HTTP/3、WebSocket over TLS（Upgrade 会得到 `501`）。需要拦截 WSS/WS 或更多协议时使用独立的 SunnyNet Full 后端（`sunny_start`，Windows x64 随包，另见 [sunny.md](sunny.md)）；该后端使用官方 Full 引擎与自带证书/MITM 逻辑，不复用纯 Python 会话的 `--https`/本地 CA 设置。
- 不执行 OCSP/CRL 吊销检查；使用 Python/OpenSSL 默认链接验证。
- 直接向 HTTP 代理发送绝对 `https://` URL（不常见）也会走上游 TLS，并同样记录为 HTTP Flow；客户端到代理仍是明文 HTTP。
- 修改系统代理、安装系统 CA、移动端配置不在 ProxyLoom 的自动化范围内。
