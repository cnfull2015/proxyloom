"""Run a complete local ProxyLoom v2 demo without any external service.

Start this file from any directory after installing ProxyLoom:

    python examples/quickstart.py

It starts a synthetic API and a temporary local ProxyLoom service, uses the thin
Workspace SDK (one HTTP tool request per operation), inspects and replays a
captured flow, and cleans up.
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
from proxyloom import Workspace  # noqa: E402
from proxyloom.service_runtime import start_service_daemon, stop_service_daemon  # noqa: E402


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
    ws: Workspace | None = None
    try:
        status = start_service_daemon(
            home=state_dir, api_port=0, proxy_port=0, wait=15.0
        )
        proxy_url = status["sessions"][0]["proxy_url"]
        print(f"Proxy URL: {proxy_url}")
        ws = Workspace(home=state_dir)

        status_code, _raw = send_via_proxy(
            proxy_url,
            "GET",
            f"{upstream_base}/api/items?limit=2",
            headers={"Authorization": "Bearer demo-secret"},
        )
        print(f"GET /api/items -> {status_code}")
        flow = ws.wait_for_flow(method="GET", path="/api/items", timeout=8)
        print("Captured Flow:", flow.id, flow.method, flow.url, flow.status)
        print("Response JSON:", flow.response_json)

        status_code, _raw = send_via_proxy(
            proxy_url,
            "POST",
            f"{upstream_base}/api/items",
            body=b'{"name":"agent-probe"}',
            headers={"Content-Type": "application/json"},
        )
        posted = ws.wait_for_flow(method="POST", after_id=flow.id, timeout=8)
        print("Captured POST body:", posted.request_json)

        replayed = ws.replay_flow(
            posted.id, headers={"X-Debug": "replayed-through-workspace-sdk"}, body=b'{"name":"replayed"}'
        )
        print("Replay:", replayed.id, "of", replayed.replay_of, "status", replayed.status)
        print("Replay response:", replayed.response_json)
        assert replayed.response_json and replayed.response_json["debug_header"] == "replayed-through-workspace-sdk"

        exported = ws.export_flows(format="har", output_path=state_dir / "capture.har")
        print(f"Exported {exported['count']} HTTP flows to {exported['path']}")
        return 0
    finally:
        if ws is not None:
            try:
                stop_service_daemon(ws.service, timeout=5.0)
            except Exception:  # noqa: BLE001
                pass
        upstream.shutdown()
        upstream.server_close()
        shutil.rmtree(state_dir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
