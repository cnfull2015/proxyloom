from __future__ import annotations

import base64
import json
import unittest
from pathlib import Path

from tests.helpers import (
    CRYPTOGRAPHY_AVAILABLE,
    LocalHttpServer,
    LoomTestCase,
    http_via_proxy,
)
from proxyloom.operations import OperationService
from proxyloom.tool_specs import (
    ToolError,
    list_tool_specs,
    validate_tool_arguments,
)


class ToolContractTests(LoomTestCase):
    def test_tool_specs_and_argument_validation(self) -> None:
        names = [spec.name for spec in list_tool_specs()]
        self.assertEqual(
            names,
            [
                "proxy_start", "proxy_list", "proxy_stop",
                "flows_list", "flows_get", "flows_wait", "flows_replay", "flows_clear", "flows_export",
                "ca_show", "ca_init",
                "sunny_start", "sunny_list", "sunny_stop",
                "sunny_events_list", "sunny_event_get", "sunny_events_wait",
                "sunny_events_clear", "sunny_events_export", "sunny_script_set",
                "sunny_event_release", "sunny_object_create", "sunny_object_release",
                "sunny_call", "sunny_catalog",
            ],
        )
        for spec in list_tool_specs():
            advertised = spec.to_mcp_tool()
            self.assertEqual(advertised["name"], spec.name)
            self.assertEqual(advertised["inputSchema"]["type"], "object")
            self.assertFalse(advertised["inputSchema"]["additionalProperties"])
            self.assertIn("readOnlyHint", advertised["annotations"])

        self.assertEqual(validate_tool_arguments("proxy_start", {}), {})
        self.assertEqual(validate_tool_arguments("flows_list", {"session_id": None, "limit": 5})["limit"], 5)
        self.assertEqual(validate_tool_arguments("flows_replay", {"flow_id": "f_1", "headers": {"X": None, "Y": "1"}})["flow_id"], "f_1")
        for name, args, message in [
            ("proxy_start", {"extra": 1}, "unexpected property"),
            ("proxy_start", {"port": "8080"}, "expected integer"),
            ("proxy_start", {"port": True}, "expected integer"),
            ("flows_list", {"limit": 0}, "must be >="),
            ("flows_list", {"kind": "udp"}, "must be one of"),
            ("flows_list", {"status": 99}, "must be >="),
            ("flows_get", {}, "missing required property"),
            ("flows_replay", {"flow_id": "f_1", "headers": {"X": 3}}, "expected string or null"),
            ("flows_export", {"format": "xml"}, "must be one of"),
        ]:
            with self.subTest(name=name, args=args):
                with self.assertRaises(ToolError) as caught:
                    validate_tool_arguments(name, args)
                self.assertEqual(caught.exception.code, "invalid_arguments")
                self.assertIn(message, caught.exception.message)
        with self.assertRaises(ToolError) as caught:
            validate_tool_arguments("not_a_tool", {})
        self.assertEqual(caught.exception.code, "unknown_tool")
        with self.assertRaises(ToolError) as caught:
            validate_tool_arguments("proxy_list", [])
        self.assertEqual(caught.exception.code, "invalid_arguments")

        service = OperationService(self.home)
        try:
            with self.assertRaises(ToolError) as caught:
                service.call_tool("not_a_tool", {})
            self.assertEqual(caught.exception.code, "unknown_tool")
            with self.assertRaises(ToolError) as caught:
                service.call_tool("flows_list", {"limit": 0})
            self.assertEqual(caught.exception.code, "invalid_arguments")
            self.assertEqual(service.ca_show()["exists"], False)
            self.assertEqual(len(service.list_tools()), 25)
        finally:
            service.shutdown()

    def test_ca_init_and_show(self) -> None:
        service = OperationService(self.home)
        try:
            if not CRYPTOGRAPHY_AVAILABLE:
                with self.assertRaises(ToolError) as caught:
                    service.call_tool("ca_init", {})
                self.assertEqual(caught.exception.code, "unavailable")
                self.skipTest("cryptography is not installed")
            info = service.call_tool("ca_init", {})
            self.assertTrue(info["exists"])
            self.assertTrue(Path(info["cert_path"]).is_file())
            self.assertEqual(service.call_tool("ca_show", {})["fingerprint_sha256"], info["fingerprint_sha256"])
            self.assertEqual(service.call_tool("ca_init", {})["fingerprint_sha256"], info["fingerprint_sha256"])
        finally:
            service.shutdown()


class OperationServiceTests(LoomTestCase):
    def test_live_session_flow_replay_export_and_offline_tools(self) -> None:
        service = OperationService(self.home)
        try:
            with LocalHttpServer() as upstream:
                started = service.call_tool("proxy_start", {"port": 0})
                session = started["session"]
                sid, proxy_url = session["session_id"], session["proxy_url"]
                self.assertTrue(session["active"])
                self.assertTrue(session["journal_path"].endswith("flows.ndjson"))
                self.assertEqual(service.call_tool("proxy_list", {})["active_session_id"], sid)
                self.assertEqual(service.call_tool("proxy_list", {"session_id": sid})["sessions"][0]["session_id"], sid)

                http_via_proxy(proxy_url, "GET", upstream.url("/json?value=alpha"), headers={"X-Token": "t"})
                http_via_proxy(proxy_url, "POST", upstream.url("/echo"), body=b"payload")
                http_via_proxy(proxy_url, "GET", upstream.url("/status/404"))

                listed = service.call_tool("flows_list", {"limit": 2})
                self.assertEqual(listed["total"], 3)
                self.assertEqual(listed["returned"], 2)
                self.assertEqual(listed["source"], {"type": "session", "session_id": sid})
                self.assertEqual([row["id"] for row in listed["flows"]], ["f_000003", "f_000002"])
                self.assertNotIn("request", listed["flows"][0])
                full = service.call_tool("flows_list", {"limit": 10, "full": True})
                full_by_id = {row["id"]: row for row in full["flows"]}
                self.assertEqual(full_by_id["f_000002"]["request"]["body_text"], "payload")
                filtered = service.call_tool(
                    "flows_list", {"method": "post", "search": "PAYLOAD", "host": "127.0.0.1"}
                )
                self.assertEqual([row["id"] for row in filtered["flows"]], ["f_000002"])
                self.assertEqual([row["status"] for row in service.call_tool("flows_list", {"status": 404})["flows"]], [404])
                self.assertEqual([row["method"] for row in service.call_tool("flows_list", {"path": "/json"})["flows"]], ["GET"])

                detail = service.call_tool("flows_get", {"flow_id": "f_000002"})["flow"]
                self.assertEqual(detail["request"]["body_text"], "payload")
                self.assertEqual(detail["response"]["body_json"]["body_text"], "payload")
                with self.assertRaises(ToolError) as caught:
                    service.call_tool("flows_get", {"flow_id": "f_999999"})
                self.assertEqual(caught.exception.code, "flow_not_found")

                waited = service.call_tool(
                    "flows_wait", {"after_id": "f_000001", "method": "POST", "timeout": 2.0}
                )["flow"]
                self.assertEqual(waited["id"], "f_000002")
                with self.assertRaises(ToolError) as caught:
                    service.call_tool(
                        "flows_wait", {"after_id": "f_000003", "method": "DELETE", "timeout": 0.15}
                    )
                self.assertEqual(caught.exception.code, "timeout")
                with self.assertRaises(ToolError) as caught:
                    service.call_tool("flows_wait", {"after_id": "bad"})
                self.assertEqual(caught.exception.code, "invalid_arguments")

                replayed = service.call_tool(
                    "flows_replay",
                    {
                        "flow_id": "f_000002",
                        "headers": {"X-Debug": "yes", "Accept-Encoding": None},
                        "body_text": "replayed-text",
                    },
                )["flow"]
                self.assertEqual(replayed["id"], "f_000004")
                self.assertEqual(replayed["replay_of"], "f_000002")
                self.assertEqual(replayed["request"]["body_text"], "replayed-text")
                self.assertEqual(replayed["response"]["body_json"]["body_text"], "replayed-text")
                self.assertEqual(replayed["request"]["headers"]["x-debug"], "yes")
                self.assertNotIn("accept-encoding", replayed["request"]["headers"])
                binary = bytes([0, 255, 2, 10, 13])
                binary_replay = service.call_tool(
                    "flows_replay",
                    {"flow_id": "f_000002", "body_base64": base64.b64encode(binary).decode("ascii")},
                )["flow"]
                self.assertEqual(binary_replay["response"]["body_json"]["body_base64"], base64.b64encode(binary).decode("ascii"))
                with self.assertRaises(ToolError) as caught:
                    service.call_tool(
                        "flows_replay",
                        {"flow_id": "f_000002", "body_text": "a", "body_base64": "YQ=="},
                    )
                self.assertEqual(caught.exception.code, "invalid_arguments")
                with self.assertRaises(ToolError) as caught:
                    service.call_tool("flows_replay", {"flow_id": "f_000002", "body_base64": "%%%not-base64"})
                self.assertEqual(caught.exception.code, "invalid_arguments")
                with self.assertRaises(ToolError) as caught:
                    service.call_tool("flows_replay", {"flow_id": "f_000002", "timeout": 9999})
                self.assertEqual(caught.exception.code, "invalid_arguments")

                exported_json = self.home / "export.json"
                exported_har = self.home / "export.har"
                exported_ndjson = self.home / "export.ndjson"
                json_res = service.call_tool(
                    "flows_export", {"format": "json", "output_path": str(exported_json)}
                )
                self.assertEqual(json_res["count"], 5)
                self.assertEqual(Path(json_res["path"]), exported_json.resolve())
                self.assertNotIn("content", json_res)
                self.assertTrue(exported_json.is_file())
                self.assertEqual(len(json.loads(exported_json.read_text(encoding="utf-8"))["flows"]), 5)
                self.assertEqual(
                    service.call_tool("flows_export", {"format": "har", "output_path": str(exported_har)})["count"], 5
                )
                self.assertEqual(len(json.loads(exported_har.read_text(encoding="utf-8"))["log"]["entries"]), 5)
                inline = service.call_tool("flows_export", {"format": "ndjson", "limit": 2})
                self.assertEqual(len(inline["content"].splitlines()), 2)
                self.assertIn("path", service.call_tool("flows_export", {"format": "ndjson", "output_path": str(exported_ndjson)}))

                # Offline sources: JSON export, NDJSON, and error cases.
                for source in (exported_json, exported_ndjson):
                    offline = service.call_tool("flows_list", {"file": str(source), "limit": 3})
                    self.assertEqual(offline["source"], {"type": "file", "path": str(source.resolve())})
                    self.assertEqual(offline["total"], 5)
                    self.assertEqual(len(offline["flows"]), 3)
                    self.assertEqual(
                        service.call_tool("flows_get", {"file": str(source), "flow_id": "f_000002"})["flow"]["method"],
                        "POST",
                    )
                offline_replay = service.call_tool(
                    "flows_replay",
                    {"file": str(exported_json), "flow_id": "f_000002", "body_text": "offline"},
                )["flow"]
                self.assertEqual(offline_replay["replay_of"], "f_000002")
                self.assertEqual(offline_replay["response"]["body_json"]["body_text"], "offline")
                self.assertEqual(service.call_tool("flows_list", {})["total"], 5)  # ephemeral did not pollute session
                recorded = service.call_tool(
                    "flows_replay",
                    {"file": str(exported_json), "session_id": sid, "flow_id": "f_000002", "body_text": "into-session"},
                )["flow"]
                self.assertEqual(recorded["replay_of"], "f_000002")
                self.assertEqual(service.call_tool("flows_list", {})["total"], 6)

                with self.assertRaises(ToolError) as caught:
                    service.call_tool("flows_list", {"file": str(exported_json), "session_id": sid})
                self.assertEqual(caught.exception.code, "source_conflict")
                with self.assertRaises(ToolError) as caught:
                    service.call_tool("flows_get", {"file": str(exported_har), "flow_id": "f_000001"})
                self.assertEqual(caught.exception.code, "invalid_capture_file")
                with self.assertRaises(ToolError) as caught:
                    service.call_tool("flows_list", {"file": str(self.tmp / "missing.ndjson")})
                self.assertEqual(caught.exception.code, "file_not_found")
                with self.assertRaises(ToolError) as caught:
                    service.call_tool("flows_replay", {"file": str(exported_json), "flow_id": "f_999999"})
                self.assertEqual(caught.exception.code, "flow_not_found")

                cleared = service.call_tool("flows_clear", {})
                self.assertEqual(cleared["cleared"], 6)
                self.assertEqual(service.call_tool("flows_list", {})["flows"], [])
                self.assertEqual(service.call_tool("flows_list", {"file": str(exported_json)})["total"], 5)

                stopped = service.call_tool("proxy_stop", {})["session"]
                self.assertFalse(stopped["active"])
                self.assertEqual(stopped["stats"]["captured_total"], 6)
                self.assertEqual(service.call_tool("proxy_list", {})["sessions"], [])
                with self.assertRaises(ToolError) as caught:
                    service.call_tool("flows_list", {})
                self.assertEqual(caught.exception.code, "no_active_session")
        finally:
            service.shutdown()

    def test_empty_malformed_forbidden_file_content(self) -> None:
        service = OperationService(self.home)
        try:
            empty = self.tmp / "empty.ndjson"
            empty.write_text("", encoding="utf-8")
            self.assertEqual(service.list_flows(file=str(empty))["flows"], [])
            bad_line = self.tmp / "bad.ndjson"
            bad_line.write_text('{"id":"f_000001","kind":"http"}\nnot-json\n', encoding="utf-8")
            with self.assertRaises(ToolError) as caught:
                service.list_flows(file=str(bad_line))
            self.assertEqual(caught.exception.code, "invalid_capture_file")
            self.assertIn("line 2", caught.exception.message)
            har = self.tmp / "in.har"
            har.write_text('{"log":{"version":"1.2","entries":[]}}', encoding="utf-8")
            with self.assertRaises(ToolError) as caught:
                service.list_flows(file=str(har))
            self.assertEqual(caught.exception.code, "invalid_capture_file")
            bom_file = self.tmp / "bom.json"
            flow = {
                "id": "f_000001", "kind": "http", "method": "GET", "url": "http://example.test/",
                "scheme": "http", "host": "example.test", "port": 80, "path": "/", "status": 200,
                "request": {"headers": {}, "body_base64": "", "body_size": 0, "body_truncated": False},
                "response": {"headers": {}, "body_base64": "", "body_size": 0, "body_truncated": False},
            }
            bom_file.write_text(json.dumps(flow), encoding="utf-8-sig")
            self.assertEqual(service.list_flows(file=str(bom_file))["total"], 1)
            # A single valid Flow JSON document (not wrapped in {"flows": [...]}) is accepted.
            single = self.tmp / "single.json"
            single.write_text(json.dumps(flow), encoding="utf-8")
            self.assertEqual(service.get_flow("f_000001", file=str(single))["flow"]["url"], "http://example.test/")
            with self.assertRaises(ToolError) as caught:
                service.wait_flow(timeout=0.1)
            self.assertEqual(caught.exception.code, "no_active_session")
            with self.assertRaises(ToolError) as caught:
                service.clear_flows()
            self.assertEqual(caught.exception.code, "no_active_session")
            with self.assertRaises(ToolError) as caught:
                service.stop_proxy()
            self.assertEqual(caught.exception.code, "no_active_session")
        finally:
            service.shutdown()

    def test_multiple_sessions_active_selection_and_isolation(self) -> None:
        service = OperationService(self.home)
        try:
            with LocalHttpServer() as upstream:
                s1 = service.start_proxy(port=0)["session"]
                s2 = service.start_proxy(port=0)["session"]
                self.assertNotEqual(s1["session_id"], s2["session_id"])
                listing = service.list_proxies()
                self.assertEqual(listing["active_session_id"], s2["session_id"])
                self.assertEqual(len(listing["sessions"]), 2)
                self.assertEqual([item["active"] for item in listing["sessions"]], [False, True])
                http_via_proxy(s1["proxy_url"], "GET", upstream.url("/json?value=one"))
                http_via_proxy(s2["proxy_url"], "GET", upstream.url("/json?value=two"))
                self.assertEqual(service.list_flows(session_id=s1["session_id"])["total"], 1)
                self.assertEqual(service.list_flows(session_id=s2["session_id"])["total"], 1)
                self.assertEqual(service.list_flows()["flows"][0]["path"], "/json?value=two")
                stopped = service.stop_proxy(session_id=s2["session_id"])["session"]
                self.assertEqual(stopped["session_id"], s2["session_id"])
                self.assertEqual(service.list_proxies()["active_session_id"], s1["session_id"])
                with self.assertRaises(ToolError) as caught:
                    service.list_flows(session_id=s2["session_id"])
                self.assertEqual(caught.exception.code, "session_not_found")
                with self.assertRaises(ToolError) as caught:
                    service.get_flow("f_000001", session_id="ps_doesnotexist")
                self.assertEqual(caught.exception.code, "session_not_found")
                with self.assertRaises(ToolError) as caught:
                    service.call_tool("proxy_start", {"port": -1})
                self.assertEqual(caught.exception.code, "invalid_arguments")
        finally:
            service.shutdown()
        # shutdown is idempotent and stops remaining sessions
        service.shutdown()


if __name__ == "__main__":
    unittest.main()
