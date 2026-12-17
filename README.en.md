# ProxyLoom

**An agent-native local HTTP/HTTPS debugging proxy with an SDK, portable Skills, and a machine-readable CLI.**

ProxyLoom turns local HTTP traffic into stable, structured data that agents and applications can consume. The core uses only the Python standard library and needs no administrator privileges. HTTPS decryption is an explicit opt-in.

[中文](README.md) · [Agent integration](docs/agent-integration.md) · [Control API](docs/control-api.md) · [SDK](docs/sdk.md)

## Install

```bash
git clone https://github.com/cnfull2015/proxyloom.git
cd proxyloom
python -m pip install -e ".[mitm]"   # omit [mitm] for HTTP + CONNECT only
proxyloom --version
```

Prebuilt wheels and source archives are attached to [Releases](https://github.com/cnfull2015/proxyloom/releases).

## Quick start

```bash
proxyloom start --json
curl --proxy http://127.0.0.1:8080 http://127.0.0.1:9000/api/items
proxyloom flows list
proxyloom flows get f_000001 --json
proxyloom replay f_000001 --header "X-Debug: agent" --json
proxyloom stop
```

Use `--home <dir>` (or `PROXYLOOM_HOME`) to isolate tasks. With `--port 0 --control-port 0`, both ports are chosen automatically and printed in the `start --json` result.

## Python SDK

```python
from proxyloom import Proxy

with Proxy(port=0, https=False, home=".proxyloom-demo") as proxy:
    # Route your HTTP client through proxy.url.
    flow = proxy.wait_for(lambda f: f.path.startswith("/api/"), timeout=15)
    print(flow.status, flow.response_json)
    replayed = proxy.replay(flow.id, headers={"X-Debug": "1"})
```

Use `ProxyClient(home=...)` to attach to a CLI-started instance. See [docs/sdk.md](docs/sdk.md).

## HTTPS

```bash
proxyloom start --https
proxyloom ca show                  # locate ca.cert.pem and its fingerprint
curl --proxy http://127.0.0.1:8080 --cacert ~/.proxyloom/ca/ca.cert.pem https://api.example.test/
```

ProxyLoom never installs its CA into an OS trust store. Only trust it in environments you control, and remove that trust when finished.

## Agent Skills

Copy [`skills/proxyloom/`](skills/proxyloom/SKILL.md) into the skills directory used by your agent (Codex, WorkBuddy, DeepSeek Harness, or any client that loads `SKILL.md` folders). The skill drives the CLI and ships self-contained references for CLI, SDK, and workflows.

## Scope and limitations

- HTTP/1.0 and HTTP/1.1 forward proxy plus CONNECT tunnels; opt-in HTTPS MITM with `cryptography`.
- No HTTP/2, HTTP/3, WebSocket frame capture, SOCKS, transparent capture, or process-targeted capture.
- Messages are buffered; defaults are 16 MiB max message and 1 MiB stored body per direction.
- Flows contain sensitive traffic. Bind to loopback, protect the state directory, and only intercept traffic you are authorized to inspect.

## Test

```bash
python -m unittest discover -s tests -v
```

MIT licensed. See [README.md](README.md) for the full documentation (Chinese).
