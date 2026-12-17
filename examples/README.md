# Examples

## `quickstart.py` — end-to-end v2 demo, no external service required

```bash
# From the repository root (with ProxyLoom installed or via PYTHONPATH=src)
python examples/quickstart.py
```

It starts a synthetic HTTP API and a temporary local ProxyLoom service (`start_service_daemon`), uses the thin `Workspace` SDK to start/capture/wait/replay/export, and cleans up the service and temporary state. It makes real localhost HTTP requests through a real proxy session.

## `demo_upstream.py` — reusable synthetic API for manual experiments

```bash
python examples/demo_upstream.py 9000
```

In another shell start the long-running service and use one-shot CLI commands:

```bash
proxyloom --home .proxyloom-demo serve
# second shell:
curl --proxy http://127.0.0.1:8080 'http://127.0.0.1:9000/api/items?limit=2'
curl --proxy http://127.0.0.1:8080 -H 'Content-Type: application/json' \
     --data '{"name":"probe"}' http://127.0.0.1:9000/api/items
proxyloom --home .proxyloom-demo --json flows list --limit 5
proxyloom --home .proxyloom-demo --json flows get f_000001
proxyloom --home .proxyloom-demo --json flows replay f_000001 --header "X-Debug: demo" --body '{"name":"replayed"}'
proxyloom --home .proxyloom-demo --json stop
```

The demo server returns `/api/items` for GET and echoes POST JSON bodies. It is deliberately synthetic—do not put real secrets in examples.

## SunnyNet Full backend (Windows x64)

With the service running, start an independent SunnyNet Full session and inspect its all-protocol event stream:

```bash
proxyloom --json sunny start
# route the test client through session.proxy_url, then:
proxyloom --json sunny events list --limit 20
proxyloom sunny catalog --json
proxyloom --json sunny stop
```

Use `--hold http` with `sunny events wait`, `sunny call --target event ...`, and `sunny release EVENT_ID` for live mutation. See the [SunnyNet Full guide](../docs/sunny.md) for all tools, event fields, scripts, platform scope and safety.

## More integration patterns

- [Agent integration guide](../docs/agent-integration.md)
- [MCP guide](../docs/mcp.md)
- [CLI reference](../docs/cli.md)
- [Python SDK reference](../docs/sdk.md)
- [SunnyNet Full backend guide](../docs/sunny.md)
