from __future__ import annotations

import base64
import unittest

from tests.helpers import LocalHttpServer, LoomTestCase, http_via_proxy

from proxyloom import Proxy, ProxyAPIError


class ReplayTests(LoomTestCase):
    def test_replay_preserves_request_and_creates_linked_flow(self) -> None:
        with LocalHttpServer() as upstream, Proxy(home=self.home, port=0, control_port=0) as proxy:
            first = http_via_proxy(
                proxy.url,
                "POST",
                upstream.url("/counter"),
                headers={"Content-Type": "text/plain", "X-Replay": "yes"},
                body=b"first body",
            )
            self.assertEqual(first.json["count"], 1)
            original = proxy.wait_for(lambda f: f.method == "POST")
            self.assertIsNone(original.replay_of)
            self.assertEqual(original.source, "proxy")

            replayed = proxy.replay(original.id)
            self.assertGreater(replayed.id, original.id)
            self.assertEqual(replayed.replay_of, original.id)
            self.assertEqual(replayed.source, "replay")
            self.assertEqual(replayed.method, "POST")
            self.assertEqual(replayed.url, original.url)
            self.assertEqual(replayed.status, 200)
            self.assertEqual(replayed.response_json["count"], 2)
            self.assertEqual(replayed.response_json["body_text"], "first body")
            self.assertEqual(replayed.request_body, b"first body")
            self.assertEqual(replayed.request_headers["x-replay"], "yes")
            self.assertEqual(replayed.request_headers["content-type"], "text/plain")
            self.assertEqual(replayed.mitm, False)

            requests = upstream.requests
            self.assertEqual(len(requests), 2)
            self.assertEqual(requests[1]["body"], b"first body")
            headers = {name.lower(): value for name, value in requests[1]["headers"]}
            self.assertEqual(headers["x-replay"], "yes")
            self.assertEqual(headers["content-length"], str(len(b"first body")))
            self.assertEqual(headers["connection"], "close")
            self.assertNotIn("proxy-connection", headers)
            self.assertEqual(proxy.flows(replay_of=original.id), [replayed])
            self.assertEqual([f.id for f in proxy.flows()], [replayed.id, original.id])

    def test_replay_overrides_headers_body_and_can_remove_headers(self) -> None:
        with LocalHttpServer() as upstream, Proxy(home=self.home, port=0, control_port=0) as proxy:
            http_via_proxy(
                proxy.url,
                "POST",
                upstream.url("/echo"),
                headers={
                    "Content-Type": "text/plain",
                    "Authorization": "Bearer old",
                    "X-Keep": "yes",
                    "X-Remove": "gone",
                },
                body=b"before",
            )
            original = proxy.wait_for()
            replayed = proxy.replay(
                original.id,
                headers={
                    "authorization": "Bearer new",
                    "X-Keep": "updated",
                    "X-Remove": None,
                    "X-Added": "fresh",
                },
                body=b"after replacement",
            )
            self.assertEqual(replayed.status, 200)
            self.assertEqual(replayed.request_body, b"after replacement")
            self.assertEqual(replayed.request_body_size, len(b"after replacement"))
            self.assertEqual(replayed.request_headers["authorization"], "Bearer new")
            self.assertEqual(replayed.request_headers["x-keep"], "updated")
            self.assertNotIn("x-remove", replayed.request_headers)
            self.assertEqual(replayed.request_headers["x-added"], "fresh")
            self.assertEqual(replayed.response_json["body_text"], "after replacement")
            echoed_headers = {name.lower(): value for name, value in replayed.response_json["headers"]}
            self.assertEqual(echoed_headers["authorization"], "Bearer new")
            self.assertEqual(echoed_headers["x-keep"], "updated")
            self.assertEqual(echoed_headers["x-added"], "fresh")
            self.assertNotIn("x-remove", echoed_headers)
            self.assertEqual(echoed_headers["content-type"], "text/plain")
            self.assertEqual(echoed_headers["content-length"], str(len(b"after replacement")))
            original_headers = {name.lower(): value for name, value in upstream.requests[0]["headers"]}
            self.assertEqual(original_headers["authorization"], "Bearer old")
            self.assertEqual(original_headers["x-remove"], "gone")

    def test_replay_supports_binary_body(self) -> None:
        with LocalHttpServer() as upstream, Proxy(home=self.home, port=0, control_port=0) as proxy:
            http_via_proxy(proxy.url, "GET", upstream.url("/echo"))
            original = proxy.wait_for()
            binary = bytes([0, 255, 2, 3, 10, 13])
            replayed = proxy.replay(original.id, body=binary, headers={"Content-Type": "application/octet-stream"})
            self.assertEqual(replayed.status, 200)
            self.assertEqual(replayed.request_body, binary)
            self.assertEqual(base64.b64decode(replayed.response_json["body_base64"]), binary)
            self.assertEqual(replayed.response_json["body_size"], len(binary))

    def test_replay_refuses_truncated_body_without_override_then_accepts_override(self) -> None:
        with LocalHttpServer() as upstream, Proxy(
            home=self.home, port=0, control_port=0, max_body_bytes=8
        ) as proxy:
            full_body = b"0123456789abcdef"
            http_via_proxy(proxy.url, "POST", upstream.url("/echo"), body=full_body)
            original = proxy.wait_for()
            self.assertTrue(original.request_body_truncated)
            self.assertEqual(original.request_body, full_body[:8])
            with self.assertRaises(ProxyAPIError) as caught:
                proxy.replay(original.id)
            self.assertEqual(caught.exception.status, 409)
            self.assertEqual(caught.exception.code, "replay_failed")
            self.assertIn("truncated", caught.exception.message)
            self.assertEqual(len(proxy.flows()), 1)
            self.assertEqual(len(upstream.requests), 1)

            replayed = proxy.replay(original.id, body=b"short")
            self.assertEqual(replayed.replay_of, original.id)
            self.assertEqual(replayed.status, 200)
            self.assertFalse(replayed.request_body_truncated)
            self.assertEqual(replayed.request_body, b"short")
            self.assertTrue(replayed.response_text.startswith('{"method'))
            self.assertTrue(replayed.response_body_truncated)
            self.assertEqual(replayed.request_headers["content-length"], "5")
            self.assertEqual(upstream.requests[-1]["body"], b"short")

    def test_replay_upstream_failure_records_failed_new_flow(self) -> None:
        with LocalHttpServer() as upstream, Proxy(home=self.home, port=0, control_port=0, timeout=5.0) as proxy:
            http_via_proxy(proxy.url, "GET", upstream.url("/json"))
            original = proxy.wait_for()
            upstream.stop()
            replayed = proxy.replay(original.id)
            self.assertEqual(replayed.replay_of, original.id)
            self.assertIsNone(replayed.status)
            self.assertIsNone(replayed.to_dict()["response"])
            self.assertIn("upstream connection failed", replayed.error)
            self.assertEqual(replayed.source, "replay")
            self.assertEqual(len(proxy.flows()), 2)

    def test_replay_validation_errors(self) -> None:
        with LocalHttpServer() as upstream, Proxy(home=self.home, port=0, control_port=0) as proxy:
            http_via_proxy(proxy.url, "GET", upstream.url("/json"))
            original = proxy.wait_for()
            with self.assertRaises(ProxyAPIError) as missing:
                proxy.replay("f_999999")
            self.assertEqual(missing.exception.status, 404)
            with self.assertRaises(ProxyAPIError) as bad_header:
                proxy.replay(original.id, headers={"Bad Header": "x"})
            self.assertEqual(bad_header.exception.status, 400)
            with self.assertRaises(ProxyAPIError) as bad_timeout:
                proxy.replay(original.id, timeout=9999)
            self.assertEqual(bad_timeout.exception.status, 400)
            with self.assertRaises(TypeError):
                proxy.replay(original.id, body=123)  # type: ignore[arg-type]
            self.assertEqual(len(proxy.flows()), 1)

    def test_replay_rejects_tunnel_flow(self) -> None:
        import socket
        import threading

        stop = threading.Event()
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        echo_port = server.getsockname()[1]

        def echo_once() -> None:
            try:
                conn, _ = server.accept()
                with conn:
                    while not stop.is_set():
                        data = conn.recv(4096)
                        if not data:
                            break
                        conn.sendall(b"echo:" + data)
            except OSError:
                pass

        worker = threading.Thread(target=echo_once, daemon=True)
        worker.start()
        try:
            with Proxy(home=self.home, port=0, control_port=0) as proxy:
                host, port = proxy.url.split("://", 1)[1].rsplit(":", 1)
                raw = socket.create_connection((host, int(port)), timeout=4)
                try:
                    raw.sendall(
                        (
                            f"CONNECT 127.0.0.1:{echo_port} HTTP/1.1\r\n"
                            f"Host: 127.0.0.1:{echo_port}\r\n\r\n"
                        ).encode("ascii")
                    )
                    buffer = b""
                    while b"\r\n\r\n" not in buffer:
                        buffer += raw.recv(4096)
                    self.assertIn(b"200 Connection Established", buffer)
                    raw.sendall(b"ping")
                    echo = raw.recv(4096)
                    self.assertIn(b"echo:ping", echo)
                finally:
                    raw.close()
                tunnel = proxy.wait_for(lambda f: f.kind == "tunnel", timeout=4.0)
                self.assertGreater(tunnel.bytes_client_to_server, 0)
                self.assertGreater(tunnel.bytes_server_to_client, 0)
                with self.assertRaises(ProxyAPIError) as caught:
                    proxy.replay(tunnel.id)
                self.assertEqual(caught.exception.status, 400)
                self.assertIn("tunnel", caught.exception.message)
        finally:
            stop.set()
            try:
                server.close()
            except OSError:
                pass
            worker.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
