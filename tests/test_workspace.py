from __future__ import annotations

import json
import unittest

from tests.helpers import (
    CRYPTOGRAPHY_AVAILABLE,
    LocalHttpServer,
    LoomTestCase,
    http_via_proxy,
    run_cli,
)
from proxyloom import Flow, ToolError, Workspace


class WorkspaceSdkTests(LoomTestCase):
    def _start_service(self) -> dict:
        result = run_cli(
            "--home", str(self.home), "--json", "start",
            "--api-port", "0", "--proxy-port", "0", "--wait", "20",
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.addCleanup(lambda: run_cli("--home", str(self.home), "stop", timeout=20))
        return json.loads(result.stdout)

    def test_workspace_is_a_thin_local_service_sdk(self) -> None:
        with LocalHttpServer() as upstream:
            self._start_service()
            ws = Workspace(home=self.home)
            self.assertEqual(ws.home, self.home.resolve())
            self.assertTrue(ws.status()["running"])
            self.assertEqual(len(ws.list_tools()), 25)
            extra = ws.start_proxy(port=0)
            sid, proxy_url = extra["session_id"], extra["proxy_url"]
            self.assertTrue(sid.startswith("ps_"))
            self.assertEqual(ws.list_proxies()["active_session_id"], sid)

            got = http_via_proxy(proxy_url, "GET", upstream.url("/json?value=sdk"), headers={"X-Token": "ws"})
            posted = http_via_proxy(proxy_url, "POST", upstream.url("/echo"), body=b"workspace-body")
            self.assertEqual(got.status, 200)
            self.assertEqual(posted.status, 200)
            get_flow = ws.wait_for_flow(session_id=sid, method="GET", timeout=3)
            self.assertIsInstance(get_flow, Flow)
            self.assertEqual(get_flow.path, "/json?value=sdk")
            post_flow = ws.wait_for_flow(session_id=sid, after_id="f_000001", method="POST", timeout=3)
            self.assertEqual(post_flow.response_json["body_text"], "workspace-body")

            flows = ws.list_flows(session_id=sid, limit=10)
            self.assertEqual([flow.id for flow in flows], ["f_000002", "f_000001"])
            self.assertEqual(ws.get_flow("f_000002", session_id=sid).request_text, "workspace-body")
            page = ws.flows_page(session_id=sid, limit=1, full=False, method="POST")
            self.assertEqual(page["total"], 1)
            self.assertNotIn("request", page["flows"][0])

            replayed = ws.replay_flow(
                post_flow.id, session_id=sid, headers={"X-Debug": "sdk", "Accept-Encoding": None}, body=b"replayed-by-sdk"
            )
            self.assertEqual(replayed.replay_of, post_flow.id)
            self.assertEqual(replayed.request_text, "replayed-by-sdk")
            self.assertEqual(replayed.response_json["body_text"], "replayed-by-sdk")
            self.assertEqual(replayed.request_headers["x-debug"], "sdk")
            self.assertNotIn("accept-encoding", replayed.request_headers)
            with self.assertRaises(ToolError) as caught:
                ws.wait_for_flow(session_id=sid, after_id="f_999999", timeout=0.2)
            self.assertEqual(caught.exception.code, "timeout")

            inline = ws.export_flows(session_id=sid, format="json", limit=10)
            self.assertEqual(inline["count"], 3)
            self.assertIn("content", inline)
            self.assertEqual(len(json.loads(inline["content"])["flows"]), 3)
            har_path = self.tmp / "sdk-export.har"
            exported = ws.export_flows(session_id=sid, format="har", output_path=har_path)
            self.assertEqual(exported["path"], str(har_path.resolve()))
            self.assertEqual(exported["count"], 3)
            self.assertEqual(len(json.loads(har_path.read_text(encoding="utf-8"))["log"]["entries"]), 3)

            # Offline file tools through the SDK.
            exported_json = self.tmp / "sdk-export.json"
            ws.export_flows(session_id=sid, format="json", output_path=exported_json)
            offline = ws.list_flows(file=exported_json, limit=10)
            self.assertEqual(len(offline), 3)
            self.assertEqual(ws.get_flow("f_000002", file=exported_json).method, "POST")
            offline_replay = ws.replay_flow("f_000002", file=exported_json, body="offline-sdk")
            self.assertEqual(offline_replay.replay_of, "f_000002")
            self.assertEqual(offline_replay.response_json["body_text"], "offline-sdk")
            self.assertEqual(len(ws.list_flows(session_id=sid, limit=10)), 3)

            cleared = ws.clear_flows(session_id=sid)
            self.assertEqual(cleared["cleared"], 3)
            self.assertEqual(ws.list_flows(session_id=sid), [])
            stopped = ws.stop_proxy(sid)
            self.assertEqual(stopped["session_id"], sid)
            self.assertFalse(stopped["active"])
            with self.assertRaises(ToolError) as caught:
                ws.list_flows(session_id=sid)
            self.assertEqual(caught.exception.code, "session_not_found")

            ca = ws.ca_show()
            self.assertIn("exists", ca)
            if CRYPTOGRAPHY_AVAILABLE:
                initialized = ws.ca_init()
                self.assertTrue(initialized["exists"])
                self.assertEqual(initialized["fingerprint_sha256"], ws.ca_show()["fingerprint_sha256"])
            else:
                with self.assertRaises(ToolError) as caught:
                    ws.ca_init()
                self.assertEqual(caught.exception.code, "unavailable")
            self.assertIsInstance(ws.call_tool("proxy_list", {}), dict)

    def test_workspace_reports_unavailable_service(self) -> None:
        ws = Workspace(api_url="http://127.0.0.1:1", token="unused", home=self.home)
        with self.assertRaises(ToolError) as caught:
            ws.status()
        self.assertEqual(caught.exception.code, "service_unavailable")
        self.assertIn("proxyloom serve", caught.exception.message)
        with self.assertRaises(ToolError) as caught:
            Workspace(home=self.home).list_flows()
        self.assertEqual(caught.exception.code, "service_not_configured")


if __name__ == "__main__":
    unittest.main()
