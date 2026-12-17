from __future__ import annotations

import gzip
import json
import socket
import unittest

from tests.helpers import (
    LocalHttpServer,
    LoomTestCase,
    http_via_proxy,
    raw_via_proxy,
)

from proxyloom import Flow, Proxy, ProxyAPIError


class HttpProxyTests(LoomTestCase):
    def test_get_is_forwarded_and_captured(self) -> None:
        with LocalHttpServer() as upstream, Proxy(home=self.home, port=0, control_port=0) as proxy:
            response = http_via_proxy(
                proxy.url,
                "GET",
                upstream.url("/json?value=hello"),
                headers={"X-Token": "abc", "User-Agent": "ProxyLoomTests/1.0"},
            )
            self.assertEqual(response.status, 200)
            self.assertEqual(response.json, {"ok": True, "value": "hello", "path": "/json?value=hello"})
            self.assertEqual(response.headers["content-type"], "application/json; charset=utf-8")

            flow = proxy.wait_for(lambda f: f.host == "127.0.0.1" and f.path.startswith("/json"))
            self.assertIsInstance(flow, Flow)
            self.assertEqual(flow.kind, "http")
            self.assertEqual(flow.method, "GET")
            self.assertEqual(flow.status, 200)
            self.assertEqual(flow.url, upstream.url("/json?value=hello"))
            self.assertEqual(flow.path, "/json?value=hello")
            self.assertEqual(flow.host, "127.0.0.1")
            self.assertEqual(flow.port, upstream.port)
            self.assertEqual(flow.request_headers["x-token"], "abc")
            self.assertEqual(flow.request_headers["user-agent"], "ProxyLoomTests/1.0")
            self.assertEqual(flow.response_headers["content-type"], "application/json; charset=utf-8")
            self.assertEqual(flow.response_json, {"ok": True, "value": "hello", "path": "/json?value=hello"})
            self.assertEqual(flow.response_text, response.body.decode("utf-8"))
            self.assertEqual(flow.source, "proxy")
            self.assertFalse(flow.mitm)
            self.assertIsNone(flow.error)
            self.assertIsNone(flow.replay_of)
            self.assertTrue(flow.ok)
            self.assertGreaterEqual(flow.duration_ms, 0.0)

            wire = flow.to_dict()
            self.assertEqual(
                json.loads(json.dumps(wire))["response"]["body_json"]["value"],
                "hello",
            )
            self.assertEqual(proxy.get(flow.id).to_dict(), wire)

    def test_post_json_binary_and_header_preservation(self) -> None:
        with LocalHttpServer() as upstream, Proxy(home=self.home, port=0, control_port=0) as proxy:
            body = json.dumps({"name": "织流", "n": 2}, ensure_ascii=False).encode("utf-8")
            response = http_via_proxy(
                proxy.url,
                "POST",
                upstream.url("/echo"),
                headers={"Content-Type": "application/json", "Cookie": "a=1; b=2"},
                body=body,
            )
            self.assertEqual(response.status, 200)
            self.assertEqual(response.json["method"], "POST")
            self.assertEqual(response.json["body_text"], body.decode("utf-8"))
            flow = proxy.wait_for(lambda f: f.method == "POST")
            self.assertEqual(flow.request_body, body)
            self.assertEqual(flow.request_json, {"name": "织流", "n": 2})
            self.assertEqual(flow.request_body_size, len(body))
            self.assertFalse(flow.request_body_truncated)
            self.assertEqual(json.loads(flow.response_json["body_text"]), {"name": "织流", "n": 2})
            self.assertEqual(flow.request_headers["content-type"], "application/json")
            self.assertEqual(flow.request_headers["cookie"], "a=1; b=2")

            binary = bytes(range(256))
            response = http_via_proxy(
                proxy.url,
                "POST",
                upstream.url("/echo"),
                headers={"Content-Type": "application/octet-stream"},
                body=binary,
            )
            self.assertEqual(response.json["body_base64"], __import__("base64").b64encode(binary).decode())
            flow = proxy.wait_for(lambda f: f.request_headers.get("content-type") == "application/octet-stream")
            self.assertEqual(flow.request_body, binary)
            self.assertEqual(flow.request_text, "")
            self.assertNotIn("body_json", flow.to_dict()["request"])

    def test_chunked_responses_and_connection_close_framing(self) -> None:
        with LocalHttpServer() as upstream, Proxy(home=self.home, port=0, control_port=0) as proxy:
            chunked = http_via_proxy(proxy.url, "GET", upstream.url("/chunked"))
            self.assertEqual(chunked.status, 200)
            self.assertEqual(chunked.body, "hello chunked 世界".encode("utf-8"))
            self.assertEqual(chunked.headers["content-length"], str(len(chunked.body)))
            self.assertNotIn("transfer-encoding", chunked.headers)

            eof = http_via_proxy(proxy.url, "GET", upstream.url("/eof"))
            self.assertEqual(eof.status, 200)
            self.assertEqual(eof.body, b"body until eof")

            flows = proxy.flows()
            self.assertEqual(len(flows), 2)
            eof_flow, chunked_flow = flows
            self.assertEqual(chunked_flow.path, "/chunked")
            self.assertEqual(chunked_flow.response_text, "hello chunked 世界")
            self.assertEqual(chunked_flow.response_body, "hello chunked 世界".encode("utf-8"))
            self.assertEqual(eof_flow.path, "/eof")
            self.assertEqual(eof_flow.response_body, b"body until eof")

    def test_chunked_request_is_decoded_and_forwarded(self) -> None:
        with LocalHttpServer() as upstream, Proxy(home=self.home, port=0, control_port=0) as proxy:
            payload = (
                f"POST {upstream.url('/echo')} HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{upstream.port}\r\n"
                "Content-Type: text/plain; charset=utf-8\r\n"
                "Transfer-Encoding: chunked\r\n"
                "Connection: close\r\n"
                "\r\n"
                "5;ext=1\r\nhello\r\n"
                "6\r\n world\r\n"
                "0\r\nX-Trailer: ignored\r\n\r\n"
            ).encode("ascii")
            raw = raw_via_proxy(proxy.url, payload)
            head, _, body = raw.partition(b"\r\n\r\n")
            self.assertTrue(head.startswith(b"HTTP/1.1 200"), raw[:200])
            echoed = json.loads(body.decode("utf-8"))
            self.assertEqual(echoed["body_text"], "hello world")
            flow = proxy.wait_for(lambda f: f.method == "POST")
            self.assertEqual(flow.request_body, b"hello world")
            self.assertEqual(flow.request_body_size, 11)
            self.assertEqual(flow.response_json["body_text"], "hello world")

    def test_origin_form_plain_request_uses_host_header(self) -> None:
        with LocalHttpServer() as upstream, Proxy(home=self.home, port=0, control_port=0) as proxy:
            payload = (
                "GET /json?value=origin-form HTTP/1.1\r\n"
                f"Host: 127.0.0.1:{upstream.port}\r\n"
                "Connection: close\r\n\r\n"
            ).encode("ascii")
            raw = raw_via_proxy(proxy.url, payload)
            head, _, body = raw.partition(b"\r\n\r\n")
            self.assertTrue(head.startswith(b"HTTP/1.1 200"), raw[:200])
            self.assertEqual(json.loads(body.decode("utf-8"))["value"], "origin-form")
            flow = proxy.wait_for()
            self.assertEqual(flow.method, "GET")
            self.assertEqual(flow.url, upstream.url("/json?value=origin-form"))
            self.assertEqual(flow.request_headers["host"], f"127.0.0.1:{upstream.port}")
            self.assertEqual(flow.status, 200)

    def test_gzip_response_is_forwarded_verbatim_and_decoded_for_inspection(self) -> None:
        with LocalHttpServer() as upstream, Proxy(home=self.home, port=0, control_port=0) as proxy:
            response = http_via_proxy(proxy.url, "GET", upstream.url("/gzip"))
            self.assertEqual(response.status, 200)
            self.assertEqual(response.headers["content-encoding"], "gzip")
            self.assertTrue(response.body.startswith(b"\x1f\x8b"))
            self.assertEqual(json.loads(gzip.decompress(response.body)), {"compressed": True, "text": "你好 gzip"})

            flow = proxy.wait_for()
            self.assertTrue(flow.response_body.startswith(b"\x1f\x8b"))
            self.assertEqual(flow.response_json, {"compressed": True, "text": "你好 gzip"})
            self.assertEqual(flow.response_headers["content-encoding"], "gzip")
            self.assertEqual(flow.response_body_size, len(response.body))

    def test_binary_empty_head_and_multi_value_headers(self) -> None:
        with LocalHttpServer() as upstream, Proxy(home=self.home, port=0, control_port=0) as proxy:
            binary = http_via_proxy(proxy.url, "GET", upstream.url("/binary"))
            self.assertEqual(binary.body, bytes([0, 255, 1, 2, 3, 128, 10, 13, 92, 34]))

            empty = http_via_proxy(proxy.url, "GET", upstream.url("/empty"))
            self.assertEqual(empty.status, 204)
            self.assertEqual(empty.body, b"")

            head = http_via_proxy(proxy.url, "HEAD", upstream.url("/head"))
            self.assertEqual(head.status, 200)
            self.assertEqual(head.body, b"")
            self.assertEqual(head.headers["content-length"], "11")

            cookies = http_via_proxy(proxy.url, "GET", upstream.url("/set-cookie"))
            self.assertEqual(cookies.status, 200)

            flows = proxy.flows()
            by_path = {flow.path: flow for flow in flows}
            self.assertEqual(by_path["/binary"].response_text, "")
            self.assertEqual(by_path["/binary"].response_body, binary.body)
            self.assertEqual(by_path["/binary"].response_headers["content-type"], "application/octet-stream")
            self.assertEqual(by_path["/empty"].status, 204)
            self.assertEqual(by_path["/empty"].response_body_size, 0)
            self.assertEqual(by_path["/head"].method, "HEAD")
            self.assertEqual(by_path["/head"].status, 200)
            self.assertEqual(by_path["/set-cookie"].response_headers["set-cookie"], "a=1; Path=/\nb=2; Path=/")

    def test_capture_limits_do_not_corrupt_forwarded_traffic(self) -> None:
        with LocalHttpServer() as upstream, Proxy(
            home=self.home,
            port=0,
            control_port=0,
            max_body_bytes=32,
            max_message_bytes=2048,
        ) as proxy:
            sent = ("0123456789" * 20).encode("ascii")
            response = http_via_proxy(proxy.url, "POST", upstream.url("/echo"), body=sent)
            self.assertEqual(response.status, 200)
            self.assertEqual(response.json["body_size"], len(sent))
            self.assertEqual(response.json["body_text"], sent.decode())

            flow = proxy.wait_for(lambda f: f.method == "POST")
            self.assertTrue(flow.request_body_truncated)
            self.assertEqual(len(flow.request_body), 32)
            self.assertEqual(flow.request_body_size, len(sent))
            self.assertEqual(flow.request_body, sent[:32])
            self.assertTrue(flow.response_body_truncated)
            self.assertEqual(len(flow.response_body), 32)
            self.assertEqual(flow.response_body_size, len(response.body))
            self.assertTrue(flow.response_text.startswith('{"method": "POST"'))
            self.assertIsNone(flow.response_json)  # truncated JSON is never parsed
            self.assertNotIn("body_json", flow.to_dict()["response"])

            too_big = b"x" * 2049
            rejected = http_via_proxy(proxy.url, "POST", upstream.url("/echo"), body=too_big)
            self.assertEqual(rejected.status, 413)
            self.assertIn("max_message_bytes", rejected.json["error"])
            self.assertEqual(len(upstream.requests), 1)
            self.assertEqual(len(proxy.flows()), 1)

            still_ok = http_via_proxy(proxy.url, "GET", upstream.url("/json"))
            self.assertEqual(still_ok.status, 200)

    def test_upstream_connection_failure_is_recorded_and_proxy_stays_healthy(self) -> None:
        with Proxy(home=self.home, port=0, control_port=0, timeout=5.0) as proxy:
            probe = socket.socket()
            probe.bind(("127.0.0.1", 0))
            unused_port = probe.getsockname()[1]
            probe.close()
            response = http_via_proxy(proxy.url, "GET", f"http://127.0.0.1:{unused_port}/down")
            self.assertEqual(response.status, 502)
            self.assertEqual(response.json["status"], 502)
            self.assertIn("upstream connection failed", response.json["error"])

            flow = proxy.wait_for()
            self.assertEqual(flow.path, "/down")
            self.assertIsNone(flow.status)
            self.assertIsNone(flow.to_dict()["response"])
            self.assertIn("upstream connection failed", flow.error)
            self.assertFalse(flow.ok)

            with LocalHttpServer() as upstream:
                ok = http_via_proxy(proxy.url, "GET", upstream.url("/json?value=after-failure"))
                self.assertEqual(ok.status, 200)
                self.assertEqual(ok.json["value"], "after-failure")
                self.assertEqual(len(proxy.flows()), 2)

    def test_upstream_timeout_returns_504_and_records_flow(self) -> None:
        with LocalHttpServer() as upstream, Proxy(home=self.home, port=0, control_port=0, timeout=0.25) as proxy:
            response = http_via_proxy(proxy.url, "GET", upstream.url("/slow?delay=1.2"))
            self.assertEqual(response.status, 504)
            self.assertEqual(response.json["status"], 504)
            self.assertIn("timed out", response.json["error"])
            flow = proxy.wait_for()
            self.assertIsNone(flow.status)
            self.assertIn("timed out", flow.error)
            self.assertLess(flow.duration_ms, 1000)
            ok = http_via_proxy(proxy.url, "GET", upstream.url("/json?value=quick"))
            self.assertEqual(ok.status, 200)
            self.assertEqual(ok.json["value"], "quick")

    def test_protocol_upgrade_is_rejected_without_contacting_upstream(self) -> None:
        with LocalHttpServer() as upstream, Proxy(home=self.home, port=0, control_port=0) as proxy:
            response = http_via_proxy(
                proxy.url,
                "GET",
                upstream.url("/echo"),
                headers={
                    "Connection": "Upgrade",
                    "Upgrade": "websocket",
                    "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
                    "Sec-WebSocket-Version": "13",
                },
            )
            self.assertEqual(response.status, 501)
            self.assertIn("not supported", response.json["error"])
            self.assertEqual(upstream.requests, [])
            flow = proxy.wait_for()
            self.assertIsNone(flow.status)
            self.assertIn("not supported", flow.error)
            self.assertEqual(proxy.client.status()["stats"]["in_memory"], 1)

    def test_malformed_requests_return_400_and_do_not_break_proxy(self) -> None:
        with LocalHttpServer() as upstream, Proxy(home=self.home, port=0, control_port=0) as proxy:
            for payload in (
                b"INVALID\r\n\r\n",
                b"GET /relative-without-host HTTP/1.1\r\nConnection: close\r\n\r\n",
                b"POST /x HTTP/1.1\r\nHost: example.test\r\nContent-Length: nope\r\nConnection: close\r\n\r\n",
                b"GET / HTTP/1.1\r\nHost: example.test\r\nBad Header: x\r\n\r\n",
                b"GET http://[::1 HTTP/1.1\r\nHost: [::1\r\n\r\n",
            ):
                raw = raw_via_proxy(proxy.url, payload)
                self.assertTrue(raw.startswith(b"HTTP/1.1 4"), (payload, raw[:300]))
                head, _, body = raw.partition(b"\r\n\r\n")
                if head.startswith(b"HTTP/1.1 4"):
                    # Responses from the proxy's own parser are JSON errors.
                    self.assertIn("error", json.loads(body.decode("utf-8")))
            self.assertEqual(proxy.flows(), [])
            ok = http_via_proxy(proxy.url, "GET", upstream.url("/json?value=survived"))
            self.assertEqual(ok.json["value"], "survived")
            self.assertEqual(len(proxy.flows()), 1)

    def test_filters_search_and_clear(self) -> None:
        with LocalHttpServer() as upstream, Proxy(home=self.home, port=0, control_port=0) as proxy:
            http_via_proxy(proxy.url, "GET", upstream.url("/json?value=alpha"))
            http_via_proxy(proxy.url, "POST", upstream.url("/echo"), body=b"find-me")
            http_via_proxy(proxy.url, "GET", upstream.url("/status/404"))
            client = proxy.client
            self.assertEqual([f.method for f in client.flows(method="post")], ["POST"])
            self.assertEqual([f.status for f in client.flows(status=404)], [404])
            self.assertEqual([f.path for f in client.flows(path="echo")], ["/echo"])
            self.assertEqual([f.method for f in client.flows(search="FIND-ME")], ["POST"])
            self.assertEqual([f.status for f in client.flows(host="127.0.0.1", limit=1)], [404])
            self.assertEqual(len(client.flows(host="*.example.invalid")), 0)
            rows = client.summaries(limit=10)
            self.assertEqual(len(rows), 3)
            self.assertNotIn("request", rows[0])
            self.assertEqual(rows[0]["status"], 404)
            self.assertEqual(len(client.flows()), 3)
            with self.assertRaises(ProxyAPIError) as caught:
                client.get("f_999999")
            self.assertEqual(caught.exception.status, 404)
            self.assertEqual(client.clear(), 3)
            self.assertEqual(client.flows(), [])
            self.assertEqual(client.status()["stats"]["in_memory"], 0)
            self.assertEqual(proxy.client._state().get("home"), str(self.home.resolve()))


if __name__ == "__main__":
    unittest.main()
