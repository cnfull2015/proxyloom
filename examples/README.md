# Examples

## `quickstart.py` — no external service required

```bash
# From the repository root (with ProxyLoom installed or via PYTHONPATH=src)
python examples/quickstart.py
```

It starts a synthetic HTTP API on a free loopback port, launches a temporary ProxyLoom daemon, sends GET/POST traffic through the proxy using `http.client`, inspects captured `Flow` objects, replays the POST with an extra header, exports HAR, and cleans up its temporary state directory.

## `demo_upstream.py` — reusable synthetic API for manual experiments

```bash
python examples/demo_upstream.py 9000
# in another shell:
proxyloom --home .proxyloom-demo --json start --port 0 --control-port 0
curl --proxy http://127.0.0.1:<reported_port> 'http://127.0.0.1:9000/api/items?limit=2'
curl --proxy http://127.0.0.1:<reported_port> -H 'Content-Type: application/json' \
     --data '{"name":"probe"}' http://127.0.0.1:9000/api/items
proxyloom --home .proxyloom-demo flows list
proxyloom --home .proxyloom-demo stop
```

The demo server returns `/api/items` for GET and echoes POST JSON bodies. It is deliberately synthetic—do not put real secrets in examples.

## More integration patterns

- [Agent integration guide](../docs/agent-integration.md)
- [Python SDK reference](../docs/sdk.md)
- [Workflows and troubleshooting](../skills/proxyloom/references/workflows.md)
