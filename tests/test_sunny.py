"""Tests for the official SunnyNet Full v1.5.2 backend integration."""

from __future__ import annotations

import json
import socket
import threading
import time
import unittest
import uuid
from pathlib import Path

from tests.helpers import (
    CRYPTOGRAPHY_AVAILABLE,
    LocalHttpServer,
    LoomTestCase,
    _make_upstream_cert,
    http_via_proxy,
    run_cli,
)
from tests.sunny_helpers import (
    TcpEchoServer,
    WsEchoServer,
    ws_client_exchange,
    wss_client_exchange,
)
from proxyloom.operations import OperationService
from proxyloom.sunny_backend import sunny_sdk_status
from proxyloom.tool_specs import ToolError, list_tool_specs

SUNNY_TOOL_NAMES = {
    "sunny_start", "sunny_list", "sunny_stop",
    "sunny_events_list", "sunny_event_get", "sunny_events_wait",
    "sunny_events_clear", "sunny_events_export", "sunny_script_set",
    "sunny_event_release", "sunny_object_create", "sunny_object_release",
    "sunny_call", "sunny_catalog",
}

SUNNY_AVAILABLE = bool(sunny_sdk_status().get("available"))
NATIVE_SKIP = unittest.skipUnless(
    SUNNY_AVAILABLE,
    "SunnyNet Full native library is bundled and validated for Windows x64; "
    "install the official Full SDK library for this platform to run native tests",
)

EXPECTED_API_COUNTS = {
    "session": 38,
    "request": 26,
    "response": 18,
    "http_event": 14,
    "websocket_event": 19,
    "tcp_event": 16,
    "udp_event": 11,
    "cert_manager": 17,
    "http_client": 19,
    "queue": 8,
}
EXPECTED_MODULE_COUNTS = {"tcp_tools": 2, "udp_tools": 1, "websocket_tools": 2, "tools": 13}


class FakeUdpConnection:
    EVENT_TYPE_CLOSED = 1
    EVENT_TYPE_SEND = 2
    EVENT_TYPE_RECEIVE = 3

    def __init__(self, event_type: int, body: bytes) -> None:
        self.event_type = event_type
        self.body = body

    def get_pid(self) -> int:
        return 4242

    def get_theology_id(self) -> int:
        return 77

    def get_message_id(self) -> int:
        return 88

    def get_sunny_net_context(self) -> int:
        return 99

    def get_event_type(self) -> int:
        return self.event_type

    def get_local_addr(self) -> str:
        return "127.0.0.1:51000"

    def get_remote_addr(self) -> str:
        return "127.0.0.1:51001"

    def get_body(self) -> bytes:
        return self.body


class SunnyTestCase(LoomTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.svc = OperationService(self.home)
        self.addCleanup(self.svc.shutdown)

    def start_sunny(self, **kwargs):
        return self.svc.start_sunny(**kwargs)["session"]

    def _wait_events(self, predicate, *, timeout: float = 5.0, **filters):
        deadline = time.monotonic() + timeout
        last = []
        while True:
            result = self.svc.call_tool(
                "sunny_events_list", {"limit": 500, "full": True, **filters}
            )
            last = result["events"]
            if predicate(last):
                return result["events"]
            if time.monotonic() >= deadline:
                self.fail(f"Sunny events condition not met; last={[(e.get('protocol'), e.get('event_type'), e.get('data_text')) for e in last]}")
            time.sleep(0.03)


@NATIVE_SKIP
class SunnyContractTests(SunnyTestCase):
    def test_full_catalog_and_tool_contract(self) -> None:
        names = {spec.name for spec in list_tool_specs()}
        self.assertTrue(SUNNY_TOOL_NAMES <= names)
        catalog = self.svc.call_tool("sunny_catalog", {})
        self.assertTrue(catalog["available"])
        self.assertEqual(catalog["official_version"], "1.5.2")
        self.assertIn("2026-12-02", catalog["engine_version"])
        self.assertEqual(
            {name: len(info["methods"]) for name, info in catalog["classes"].items()},
            EXPECTED_API_COUNTS,
        )
        self.assertEqual(
            {name: len(functions) for name, functions in catalog["modules"].items()},
            EXPECTED_MODULE_COUNTS,
        )
        self.assertEqual(set(catalog["events"]["protocols"]), {"http", "websocket", "wss", "tcp", "udp", "script"})
        # Every public session method is reachable through the generic bridge.
        session = self.start_sunny()
        inner = self.svc._resolve_sunny_session(session["session_id"])
        for entry in catalog["classes"]["session"]["methods"]:
            if entry["name"] == "set_callback":
                with self.assertRaises(ToolError) as caught:
                    inner.call_session("set_callback", [])
                self.assertEqual(caught.exception.code, "invalid_arguments")
            else:
                self.assertTrue(callable(inner._require_engine_method(entry["name"])))
        live_catalog = self.svc.call_tool("sunny_catalog", {})
        self.assertTrue(live_catalog["available"])
        self.assertTrue(live_catalog["script_supported"])
        self.assertEqual(live_catalog["sdk_status"]["engine_version"], catalog["engine_version"])
        with self.assertRaises(ToolError) as caught:
            self.svc.call_tool("sunny_call", {"target": "session", "method": "not_a_real_method", "args": []})
        self.assertEqual(caught.exception.code, "invalid_arguments")
        with self.assertRaises(ToolError) as caught:
            self.svc.call_tool("sunny_call", {"target": "tools", "method": "GzipCompress", "args": [{"$bytes_base64": "%%%"}]})
        self.assertEqual(caught.exception.code, "invalid_arguments")


@NATIVE_SKIP
class SunnyHttpTests(SunnyTestCase):
    def test_http_snapshots_query_export_and_clear(self) -> None:
        session = self.start_sunny()
        self.assertTrue(session["session_id"].startswith("ss_"))
        self.assertTrue(session["running"])
        self.assertTrue(session["script_supported"])
        with LocalHttpServer() as upstream:
            got = http_via_proxy(
                session["proxy_url"], "POST", upstream.url("/echo?x=1"),
                body=b"sunny-body", headers={"Content-Type": "text/plain", "X-Probe": "sunny"},
            )
        self.assertEqual(got.status, 200)
        events = self._wait_events(
            lambda items: {"request", "response"} <= {e["event_type"] for e in items if e["protocol"] == "http"}
        )
        requests = [e for e in events if e["protocol"] == "http" and e["event_type"] == "request"]
        responses = [e for e in events if e["protocol"] == "http" and e["event_type"] == "response"]
        self.assertEqual(len(requests), 1)
        self.assertEqual(len(responses), 1)
        req, resp = requests[0], responses[0]
        self.assertEqual(req["method"], "POST")
        self.assertIn("/echo?x=1", req["url"])
        self.assertEqual(req["request"]["body_text"], "sunny-body")
        self.assertEqual(req["request"]["headers"]["x-probe"], "sunny")
        self.assertEqual(req["request"]["body_size"], 10)
        self.assertGreater(req["pid"], 0)
        self.assertEqual(req["held"], False)
        self.assertEqual(resp["status"], 200)
        self.assertEqual(resp["response"]["body_json"]["body_text"], "sunny-body")
        self.assertEqual(resp["response"]["headers"]["content-type"], "application/json; charset=utf-8")
        self.assertEqual(resp["response"]["body_size"], len(got.body))
        self.assertEqual(resp["request"]["body_text"], "sunny-body")
        self.assertEqual(resp["request"]["headers"]["x-probe"], "sunny")
        self.assertNotEqual(req["id"], resp["id"])

        page = self.svc.call_tool("sunny_events_list", {"limit": 1, "event_type": "response", "full": False})
        self.assertEqual(len(page["events"]), 1)
        self.assertEqual(page["events"][0]["id"], resp["id"])
        self.assertEqual(page["events"][0]["status"], 200)
        self.assertEqual(self.svc.call_tool("sunny_event_get", {"event_id": req["id"]})["event"]["request"]["body_text"], "sunny-body")
        searched = self.svc.call_tool("sunny_events_list", {"search": "sunny-body", "full": True})
        self.assertEqual(searched["total"], 2)
        after = self.svc.call_tool("sunny_events_list", {"after_id": req["id"], "full": True})["events"]
        self.assertEqual([e["id"] for e in after], [resp["id"]])
        self.assertEqual(self.svc.call_tool("sunny_events_list", {"protocol": "udp"})["total"], 0)

        exported = self.svc.call_tool("sunny_events_export", {"format": "json", "limit": 10})
        document = json.loads(exported["content"])
        self.assertEqual(document["sdk_version"], "1.5.2")
        self.assertEqual(len(document["events"]), 2)
        self.assertEqual(exported["count"], 2)
        out_file = self.tmp / "sunny-export.ndjson"
        exported_file = self.svc.call_tool("sunny_events_export", {"format": "ndjson", "output_path": str(out_file), "limit": 10})
        self.assertEqual(exported_file["path"], str(out_file.resolve()))
        lines = [json.loads(line) for line in out_file.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(len(lines), 2)
        self.assertEqual({e["id"] for e in lines}, {req["id"], resp["id"]})

        journal = Path(session["journal_path"])
        self.assertTrue(journal.is_file())
        self.assertGreaterEqual(len(journal.read_text(encoding="utf-8").splitlines()), 2)
        cleared = self.svc.call_tool("sunny_events_clear", {})
        self.assertEqual(cleared["cleared"], 2)
        self.assertEqual(self.svc.call_tool("sunny_events_list", {})["total"], 0)
        self.assertEqual(journal.read_text(encoding="utf-8"), "")
        stopped = self.svc.call_tool("sunny_stop", {})["session"]
        self.assertFalse(stopped["running"])
        self.assertEqual(stopped["events"]["captured_total"], 2)
        self.assertTrue(journal.is_file())

    def test_held_http_callbacks_support_live_mutation(self) -> None:
        session = self.start_sunny(hold_protocols=["http"], hold_timeout_ms=5000)
        box: dict = {}
        with LocalHttpServer() as upstream:
            def send() -> None:
                try:
                    box["result"] = http_via_proxy(
                        session["proxy_url"], "POST", upstream.url("/echo?hold=1"),
                        body=b"original-body",
                        headers={"X-Origin": "yes", "Content-Type": "text/plain"},
                    )
                except Exception as exc:  # noqa: BLE001
                    box["error"] = repr(exc)

            thread = threading.Thread(target=send, daemon=True)
            thread.start()
            try:
                request = self.svc.call_tool("sunny_events_wait", {"event_type": "request", "timeout": 5})["event"]
                self.assertTrue(request["held"])
                self.assertFalse(request["released"])
                self.assertEqual(request["request"]["body_text"], "original-body")
                self.svc.call_tool("sunny_call", {"target": "event", "event_id": request["id"], "object": "request", "method": "set_header", "args": ["X-Sunny", "modified"]})
                set_body = self.svc.call_tool("sunny_call", {"target": "event", "event_id": request["id"], "object": "request", "method": "set_body", "args": [{"$bytes_text": "changed-body"}]})
                self.assertTrue(set_body["result"])
                released = self.svc.call_tool("sunny_event_release", {"event_id": request["id"]})
                self.assertTrue(released["was_held"])

                response = self.svc.call_tool("sunny_events_wait", {"event_type": "response", "timeout": 5})["event"]
                self.assertTrue(response["held"])
                self.assertEqual(response["status"], 200)
                echo = response["response"]["body_json"]
                self.assertEqual(echo["body_text"], "changed-body")
                headers = dict(echo["headers"])
                self.assertEqual(headers["X-Sunny"], "modified")
                self.assertEqual(headers["X-Origin"], "yes")
                self.svc.call_tool("sunny_call", {"target": "event", "event_id": response["id"], "object": "response", "method": "set_status_code", "args": [202]})
                self.svc.call_tool("sunny_call", {"target": "event", "event_id": response["id"], "object": "response", "method": "set_header", "args": ["X-Response-Modified", "yes"]})
                self.svc.call_tool("sunny_call", {"target": "event", "event_id": response["id"], "object": "response", "method": "set_body", "args": [{"$bytes_text": "mutated-response"}]})
                self.assertTrue(self.svc.call_tool("sunny_event_release", {"event_id": response["id"]})["was_held"])
            finally:
                thread.join(timeout=8)
            self.assertFalse(thread.is_alive())
        self.assertNotIn("error", box, box.get("error"))
        result = box["result"]
        self.assertEqual(result.status, 202)
        self.assertEqual(result.body, b"mutated-response")
        self.assertEqual(result.headers["x-response-modified"], "yes")
        events = self._wait_events(lambda items: len(items) >= 2 and all(e["released"] for e in items))
        self.assertFalse(events[0]["hold_expired"])
        self.assertFalse(events[1]["hold_expired"])
        self.assertTrue(events[0]["held"] and events[1]["held"])
        actual = {e["id"]: e for e in events}
        self.assertEqual(actual[request["id"]]["request"]["body_text"], "original-body")

    def test_held_http_callbacks_timeout_and_continue(self) -> None:
        session = self.start_sunny(hold_protocols=["http"], hold_timeout_ms=150)
        started = time.monotonic()
        with LocalHttpServer() as upstream:
            got = http_via_proxy(session["proxy_url"], "GET", upstream.url("/json?value=timeout"))
        elapsed = time.monotonic() - started
        self.assertEqual(got.status, 200)
        self.assertGreaterEqual(elapsed, 0.2)
        events = self._wait_events(lambda items: len(items) >= 2 and all(e["released"] for e in items))
        self.assertTrue(all(e["held"] for e in events[:2]))
        self.assertTrue(all(e["hold_expired"] for e in events[:2]))


@NATIVE_SKIP
class SunnyProtocolTests(SunnyTestCase):
    def test_websocket_and_wss_events(self) -> None:
        session = self.start_sunny()
        with WsEchoServer() as server:
            ws_result = ws_client_exchange(session["port"], server.port)
        self.assertEqual(ws_result["server_frame"], b"server hello")
        self.assertEqual(ws_result["ack_frame"], b"server ack")
        ws_events = self._wait_events(
            lambda items: {"connection_success", "send", "receive", "close"} <= {e["event_type"] for e in items},
            protocol="websocket",
        )
        self.assertTrue(all(e["secure"] is False for e in ws_events))
        self.assertTrue(all(e["protocol"] == "websocket" for e in ws_events))
        ws_texts = {e.get("data_text") for e in ws_events if e["event_type"] in ("send", "receive")}
        self.assertTrue({"server hello", "client hello", "server ack"} <= ws_texts)
        self.assertTrue(all(e["message_type"] == "text" for e in ws_events if e["event_type"] in ("send", "receive")))
        self.assertTrue(all(e["pid"] > 0 for e in ws_events))
        self.assertTrue(all(e.get("url") for e in ws_events))
        close_event = next(e for e in ws_events if e["event_type"] == "close")
        self.assertIsInstance(close_event["event_type"], str)

        if CRYPTOGRAPHY_AVAILABLE:
            cert, key = _make_upstream_cert(self.tmp / "wss-certs")
            with WsEchoServer(certfile=str(cert), keyfile=str(key)) as tls_server:
                wss_result = wss_client_exchange(session["port"], tls_server.port)
            self.assertEqual(wss_result["server_frame"], b"server hello")
            self.assertEqual(wss_result["ack_frame"], b"server ack")
            wss_events = self._wait_events(
                lambda items: {"connection_success", "send", "receive", "close"} <= {e["event_type"] for e in items},
                protocol="wss",
            )
            self.assertTrue(all(e["protocol"] == "wss" and e["secure"] is True for e in wss_events))
            self.assertTrue(all(e["url"].lower().startswith(("https://", "wss://")) for e in wss_events))
            wss_texts = {e.get("data_text") for e in wss_events if e["event_type"] in ("send", "receive")}
            self.assertTrue({"server hello", "secure hello", "server ack"} <= wss_texts)

    def test_tcp_events_active_send_and_compression_helpers(self) -> None:
        session = self.start_sunny()
        with TcpEchoServer() as server:
            sock = socket.create_connection(("127.0.0.1", session["port"]), timeout=5)
            sock.settimeout(4)
            try:
                sock.sendall(f"CONNECT 127.0.0.1:{server.port} HTTP/1.1\r\nHost: 127.0.0.1:{server.port}\r\n\r\n".encode("ascii"))
                reply = b""
                while b"\r\n\r\n" not in reply:
                    reply += sock.recv(4096)
                self.assertIn(b"200", reply.split(b"\r\n", 1)[0])
                sock.sendall(b"hello tcp")
                self.assertIn(b"ECHO:hello tcp", sock.recv(4096))
                events = self._wait_events(
                    lambda items: {"about", "ok", "send", "receive"} <= {e["event_type"] for e in items},
                    protocol="tcp",
                )
                self.assertEqual({e["event_type"] for e in events[:4]}, {"about", "ok", "send", "receive"})
                self.assertTrue(all(e["theology_id"] is not None for e in events))
                self.assertTrue(any(e.get("local_addr") and e.get("remote_addr") for e in events))
                send_event = next(e for e in events if e["event_type"] == "send" and e.get("data_text") == "hello tcp")
                injected = self.svc.call_tool("sunny_call", {"target": "tcp_tools", "method": "SendMessage", "args": [2, send_event["theology_id"], {"$bytes_text": "injected"}]})
                self.assertTrue(injected["result"])
                sock.settimeout(4)
                self.assertIn(b"ECHO:injected", sock.recv(4096))
                sock.close()
                after = self._wait_events(lambda items: "close" in {e["event_type"] for e in items}, protocol="tcp")
                received_texts = {e.get("data_text") for e in after if e["event_type"] == "receive"}
                self.assertTrue({"ECHO:hello tcp", "ECHO:injected"} <= received_texts)
                close_event = next(e for e in after if e["event_type"] == "close")
                self.assertEqual(close_event["data_size"], 0)
            finally:
                try:
                    sock.close()
                except OSError:
                    pass
        compressed = self.svc.call_tool("sunny_call", {"target": "tools", "method": "GzipCompress", "args": [{"$bytes_text": "hello gzip"}]})["result"]
        self.assertIn("$bytes_base64", compressed)
        restored = self.svc.call_tool("sunny_call", {"target": "tools", "method": "GzipUnCompress", "args": [{"$bytes_base64": compressed["$bytes_base64"]}]})["result"]
        self.assertEqual(restored["text"], "hello gzip")


@NATIVE_SKIP
class SunnyAuxiliaryApiTests(SunnyTestCase):
    def test_script_events_and_udp_callback_mapping(self) -> None:
        self.start_sunny()
        code = "// proxyloom Full script test\n"
        script = self.svc.call_tool("sunny_script_set", {"code": code})
        self.assertTrue(script["supported"])
        self.assertIsInstance(script["message"], str)
        info = self.svc.call_tool("sunny_list", {})["sessions"][0]
        self.assertEqual(info["last_script_code"], code)
        inner = self.svc._resolve_sunny_session(None)
        inner._on_script_log("script log line")
        inner._on_script_code("callback code line")
        script_events = self._wait_events(
            lambda items: {"set", "log", "code"} <= {e["event_type"] for e in items},
            protocol="script",
        )
        by_type = {e["event_type"]: e for e in script_events}
        self.assertEqual(by_type["set"]["script"], code)
        self.assertEqual(by_type["log"]["script"], "script log line")
        self.assertEqual(by_type["code"]["script"], "callback code line")

        # Native UDP callbacks require a SunnyNet driver/TUN (administrator);
        # verify the all-protocol callback mapping itself with a fake native event.
        inner._on_udp(FakeUdpConnection(FakeUdpConnection.EVENT_TYPE_SEND, b"hello udp"))
        inner._on_udp(FakeUdpConnection(FakeUdpConnection.EVENT_TYPE_RECEIVE, b"reply"))
        inner._on_udp(FakeUdpConnection(FakeUdpConnection.EVENT_TYPE_CLOSED, b""))
        udp_events = self._wait_events(lambda items: len(items) == 3, protocol="udp")
        self.assertEqual({e["event_type"] for e in udp_events}, {"send", "receive", "closed"})
        by_udp = {e["event_type"]: e for e in udp_events}
        self.assertEqual(by_udp["send"]["data_text"], "hello udp")
        self.assertEqual(by_udp["receive"]["data_text"], "reply")
        self.assertEqual(by_udp["send"]["pid"], 4242)
        self.assertEqual(by_udp["send"]["theology_id"], 77)
        self.assertEqual(by_udp["send"]["local_addr"], "127.0.0.1:51000")
        self.assertEqual(by_udp["send"]["remote_addr"], "127.0.0.1:51001")
        self.assertEqual(by_udp["closed"]["data_size"], 0)

    def test_sdk_auxiliary_objects_and_utilities(self) -> None:
        self.start_sunny()
        cert = self.svc.call_tool("sunny_object_create", {"kind": "cert_manager"})
        self.assertTrue(cert["object_id"].startswith("so_"))
        self.assertIsInstance(self.svc.call_tool("sunny_call", {"target": "object", "object_id": cert["object_id"], "method": "context", "args": []})["result"], int)
        self.assertIsNone(self.svc.call_tool("sunny_call", {"target": "object", "object_id": cert["object_id"], "method": "skip_verify", "args": [False]})["result"])
        self.assertTrue(self.svc.call_tool("sunny_object_release", {"object_id": cert["object_id"]})["released"])
        with self.assertRaises(ToolError) as caught:
            self.svc.call_tool("sunny_object_release", {"object_id": cert["object_id"]})
        self.assertEqual(caught.exception.code, "object_not_found")

        http_client = self.svc.call_tool("sunny_object_create", {"kind": "http_client"})["object_id"]
        self.assertEqual(self.svc.call_tool("sunny_call", {"target": "object", "object_id": http_client, "method": "get_error", "args": []})["result"], "")
        self.svc.call_tool("sunny_object_release", {"object_id": http_client})

        queue = self.svc.call_tool("sunny_object_create", {"kind": "queue", "identifier": "pl-" + uuid.uuid4().hex})["object_id"]
        self.assertTrue(self.svc.call_tool("sunny_call", {"target": "object", "object_id": queue, "method": "create", "args": []})["result"])
        self.assertIsNone(self.svc.call_tool("sunny_call", {"target": "object", "object_id": queue, "method": "push", "args": ["queue-item"]})["result"])
        self.assertEqual(self.svc.call_tool("sunny_call", {"target": "object", "object_id": queue, "method": "length", "args": []})["result"], 1)
        self.assertEqual(self.svc.call_tool("sunny_call", {"target": "object", "object_id": queue, "method": "pull_string", "args": []})["result"], "queue-item")
        self.assertTrue(self.svc.call_tool("sunny_object_release", {"object_id": queue})["released"])
        with self.assertRaises(ToolError) as caught:
            self.svc.call_tool("sunny_object_create", {"kind": "queue"})
        self.assertEqual(caught.exception.code, "invalid_arguments")


@NATIVE_SKIP
class SunnyCliTests(LoomTestCase):
    def test_cli_sunny_start_events_script_catalog_stop(self) -> None:
        started = run_cli(
            "--home", str(self.home), "--json", "start",
            "--api-port", "0", "--proxy-port", "0", "--wait", "20", timeout=35,
        )
        self.assertEqual(started.returncode, 0, started.stderr + started.stdout)
        self.addCleanup(lambda: run_cli("--home", str(self.home), "stop", timeout=20))
        sunny = run_cli("--home", str(self.home), "--json", "sunny", "start", timeout=35)
        self.assertEqual(sunny.returncode, 0, sunny.stderr + sunny.stdout)
        session = json.loads(sunny.stdout)["session"]
        self.assertTrue(session["running"])
        self.assertTrue(session["script_supported"])
        catalog = run_cli("--home", str(self.home), "--json", "sunny", "catalog", timeout=20)
        self.assertEqual(catalog.returncode, 0, catalog.stderr + catalog.stdout)
        self.assertEqual(json.loads(catalog.stdout)["official_version"], "1.5.2")
        with LocalHttpServer() as upstream:
            got = http_via_proxy(session["proxy_url"], "GET", upstream.url("/json?value=cli"))
            self.assertEqual(got.status, 200)
        waited = run_cli(
            "--home", str(self.home), "--json", "sunny", "events", "wait",
            "--event-type", "response", "--timeout", "5", timeout=20,
        )
        self.assertEqual(waited.returncode, 0, waited.stderr + waited.stdout)
        event = json.loads(waited.stdout)
        self.assertEqual(event["protocol"], "http")
        self.assertEqual(event["status"], 200)
        got_event = run_cli(
            "--home", str(self.home), "--json", "sunny", "events", "get", event["id"], timeout=20
        )
        self.assertEqual(got_event.returncode, 0, got_event.stderr + got_event.stdout)
        self.assertEqual(json.loads(got_event.stdout)["response"]["body_json"]["value"], "cli")
        script = run_cli(
            "--home", str(self.home), "--json", "sunny", "script", "set",
            "--code", "// CLI script\n", timeout=20,
        )
        self.assertEqual(script.returncode, 0, script.stderr + script.stdout)
        self.assertTrue(json.loads(script.stdout)["supported"])
        listing = run_cli("--home", str(self.home), "--json", "sunny", "list", timeout=20)
        self.assertEqual(listing.returncode, 0, listing.stderr + listing.stdout)
        self.assertEqual(len(json.loads(listing.stdout)["sessions"]), 1)
        stopped = run_cli("--home", str(self.home), "--json", "sunny", "stop", timeout=20)
        self.assertEqual(stopped.returncode, 0, stopped.stderr + stopped.stdout)
        self.assertFalse(json.loads(stopped.stdout)["session"]["running"])
        self.assertTrue(Path(session["journal_path"]).is_file())


if __name__ == "__main__":
    unittest.main()
