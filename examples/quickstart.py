"""Run a complete local ProxyLoom demo without any external service.

Start this file from any directory after installing ProxyLoom:

    python examples/quickstart.py

It starts a synthetic API, launches a temporary ProxyLoom daemon, sends HTTP
through the proxy with an explicit http.client setup, inspects the captured
Flow, replays it with an extra header, exports HAR, and cleans up.
"""

from __future__ import annotations

import http.client
import os
import shutil
import sys
from pathlib import Path
from urllib.parse import urlsplit

# Allow running directly from a source checkout without installing it.
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
EXAMPLES = Path(__file__).resolve().parent
if str(EXAMPLES) not in sys.path:
    sys.path.insert(0, str(EXAMPLES))

from demo_upstream import start_demo_server  # noqa: E402
from proxyloom import Proxy  # noqa: E402


def send_via_proxy(proxy_url: str, method: str, target_url: str, *, body: bytes | None = None, headers: dict | None = None):
    """http.client sends an absolute-form request to an HTTP proxy."""
    proxy = urlsplit(proxy_url)
    target = urlsplit(target_url)
    outgoing = {"Host": target.netloc}
    if headers:
        outgoing.update(headers)
    connection = http.client.HTTPConnection(proxy.hostname, proxy.port, timeout=8)
    try:
        connection.request(method, target_url, body=body, headers=outgoing)
        response = connection.getresponse()
        return response.status, response.read()
    finally:
        connection.close()


def main() -> int:
    upstream, _thread = start_demo_server(port=0)
    upstream_port = upstream.server_address[1]
    upstream_base = f"http://127.0.0.1:{upstream_port}"
    # Use an ordinary writable directory in the current directory so the
    # background child process inherits usable permissions on every platform.
    state_dir = Path.cwd() / f".proxyloom-example-{os.getpid()}"
    try:
        with Proxy(home=state_dir, port=0, control_port=0) as proxy:
            print(f"Proxy URL: {proxy.url}")

            status, raw = send_via_proxy(
                proxy.url,
                "GET",
                f"{upstream_base}/api/items?limit=2",
                headers={"Authorization": "Bearer demo-secret"},
            )
            print(f"GET /api/items -> {status}")
            flow = proxy.wait_for(lambda f: f.method == "GET" and f.path.startswith("/api/items"), timeout=8)
            print("Captured Flow:", flow.id, flow.method, flow.url, flow.status)
            print("Response JSON:", flow.response_json)

            status, raw = send_via_proxy(
                proxy.url,
                "POST",
                f"{upstream_base}/api/items",
                body=b'{"name":"agent-probe"}',
                headers={"Content-Type": "application/json"},
            )
            posted = proxy.wait_for(lambda f: f.method == "POST", timeout=8)
            print("Captured POST body:", posted.request_json)

            replayed = proxy.replay(posted.id, headers={"X-Debug": "replayed-by-sdk"})
            print("Replay:", replayed.id, "of", replayed.replay_of, "status", replayed.status)
            print("Replay response:", replayed.response_json)
            assert replayed.response_json and replayed.response_json["debug_header"] == "replayed-by-sdk"

            har_count = proxy.export(state_dir / "capture.har", format="har")
            print(f"Exported {har_count} HTTP flows to HAR (inside the temporary state directory)")
        return 0
    finally:
        upstream.shutdown()
        upstream.server_close()
        shutil.rmtree(state_dir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
