"""Tiny synthetic API used by the ProxyLoom examples and manual smoke tests."""

from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit


class DemoHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # keep example output readable
        pass

    def _send_json(self, status: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        parsed = urlsplit(self.path)
        if parsed.path == "/api/items":
            limit = int(parse_qs(parsed.query).get("limit", ["3"])[0])
            items = [{"id": index, "name": f"item-{index}"} for index in range(1, limit + 1)]
            self._send_json(200, {"ok": True, "items": items, "debug_header": self.headers.get("X-Debug")})
            return
        self._send_json(404, {"ok": False, "error": "not found"})

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length", "0") or 0)
        raw = self.rfile.read(length) if length else b""
        try:
            parsed_body = json.loads(raw.decode("utf-8")) if raw else None
        except (UnicodeDecodeError, ValueError):
            parsed_body = raw.decode("utf-8", errors="replace")
        self._send_json(
            201,
            {
                "ok": True,
                "body": parsed_body,
                "content_type": self.headers.get("Content-Type"),
                "debug_header": self.headers.get("X-Debug"),
            },
        )


def make_demo_server(port: int = 0) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), DemoHandler)
    server.daemon_threads = True
    return server


def start_demo_server(port: int = 0) -> tuple[ThreadingHTTPServer, threading.Thread]:
    server = make_demo_server(port)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


if __name__ == "__main__":
    listen_port = int(sys.argv[1]) if len(sys.argv) > 1 else 9000
    demo = make_demo_server(listen_port)
    print(f"Demo upstream listening on http://127.0.0.1:{listen_port}", flush=True)
    try:
        demo.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        demo.server_close()
