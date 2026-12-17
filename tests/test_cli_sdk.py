from __future__ import annotations

import json
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from tests.helpers import (
    CRYPTOGRAPHY_AVAILABLE,
    LocalHttpServer,
    LoomTestCase,
    http_via_proxy,
    run_cli,
)

from proxyloom import (
    DaemonAlreadyRunning,
    FlowWaitTimeout,
    Proxy,
    ProxyClient,
    ProxyNotRunningError,
)


class CliAndSdkTests(LoomTestCase):
    def _start_cli(self, *extra: str) -> dict:
        result = run_cli("--home", str(self.home), "--json", "start", "--port", "0", "--control-port", "0", *extra)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.addCleanup(lambda: run_cli("--home", str(self.home), "stop"))
        return json.loads(result.stdout)

    def test_version_help_and_usage_errors(self) -> None:
        result = run_cli("--version")
        self.assertEqual(result.returncode, 0)
        self.assertIn("proxyloom 1.0.0", result.stdout)
        result = run_cli("version", "--json")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(json.loads(result.stdout), {"name": "proxyloom", "version": "1.0.0"})
        result = run_cli("flows")
        self.assertEqual(result.returncode, 2)
        result = run_cli("not-a-command")
        self.assertEqual(result.returncode, 2)
        result = run_cli("--json", "status", "--home", str(self.home))
        self.assertEqual(result.returncode, 3)
        self.assertEqual(json.loads(result.stdout)["running"], False)
        result = run_cli("stop", "--home", str(self.home), "--json")
        self.assertEqual(result.returncode, 0)
        self.assertFalse(json.loads(result.stdout)["stopped"])
        with self.assertRaises(ProxyNotRunningError):
            ProxyClient(self.home).status()

    def test_cli_lifecycle_flows_export_replay_stop(self) -> None:
        with LocalHttpServer() as upstream:
            state = self._start_cli("--max-body-bytes", "128")
            self.assertNotIn("control_token", state)
            self.assertFalse(state["https"])
            proxy_url = state["proxy_url"]

            status_result = run_cli("--home", str(self.home), "status", "--json")
            self.assertEqual(status_result.returncode, 0, status_result.stderr)
            status = json.loads(status_result.stdout)
            self.assertTrue(status["running"])
            self.assertEqual(status["pid"], state["pid"])
            self.assertEqual(status["proxy"]["url"], proxy_url)
            self.assertEqual(status["stats"]["in_memory"], 0)

            human_status = run_cli("--home", str(self.home), "status")
            self.assertEqual(human_status.returncode, 0)
            self.assertIn("is running", human_status.stdout)
            self.assertIn(proxy_url, human_status.stdout)

            self.assertEqual(http_via_proxy(proxy_url, "GET", upstream.url("/json?value=first")).status, 200)
            self.assertEqual(
                http_via_proxy(proxy_url, "POST", upstream.url("/echo"), body=b"from-cli").status, 200
            )
            self.assertEqual(http_via_proxy(proxy_url, "GET", upstream.url("/status/404")).status, 404)

            listing = run_cli("--home", str(self.home), "flows", "list", "--json")
            self.assertEqual(listing.returncode, 0, listing.stderr)
            rows = json.loads(listing.stdout)
            self.assertEqual(len(rows), 3)
            self.assertEqual(rows[0]["status"], 404)
            self.assertNotIn("request", rows[0])
            self.assertEqual({row["id"] for row in rows}, {"f_000001", "f_000002", "f_000003"})

            filtered = run_cli("--home", str(self.home), "flows", "list", "--method", "post", "--json")
            self.assertEqual(filtered.returncode, 0, filtered.stderr)
            filtered_rows = json.loads(filtered.stdout)
            self.assertEqual(len(filtered_rows), 1)
            self.assertEqual(filtered_rows[0]["path"], "/echo")

            human_list = run_cli("--home", str(self.home), "flows", "list", "--limit", "2")
            self.assertEqual(human_list.returncode, 0, human_list.stderr)
            self.assertIn("f_000003", human_list.stdout)
            self.assertIn("URL", human_list.stdout)
            self.assertNotIn("f_000001", human_list.stdout)

            got = run_cli("--home", str(self.home), "flows", "get", "f_000002", "--json")
            self.assertEqual(got.returncode, 0, got.stderr)
            detail = json.loads(got.stdout)
            self.assertEqual(detail["method"], "POST")
            self.assertEqual(detail["request"]["body_text"], "from-cli")
            self.assertEqual(detail["response"]["headers"]["content-type"], "application/json; charset=utf-8")

            human_detail = run_cli("--home", str(self.home), "flows", "get", "f_000002")
            self.assertEqual(human_detail.returncode, 0, human_detail.stderr)
            self.assertIn("POST", human_detail.stdout)
            self.assertIn("from-cli", human_detail.stdout)
            self.assertIn("Response body", human_detail.stdout)

            export_json = self.tmp / "capture.json"
            export_ndjson = self.tmp / "capture.ndjson"
            export_har = self.tmp / "capture.har"
            for target, fmt in ((export_json, "json"), (export_ndjson, "ndjson"), (export_har, "har")):
                result = run_cli(
                    "--home", str(self.home), "--json", "flows", "export", str(target), "--format", fmt
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                summary = json.loads(result.stdout)
                self.assertEqual(summary["flows"], 3)
                self.assertEqual(summary["format"], fmt)
                self.assertTrue(Path(summary["path"]).is_file())
            json_payload = json.loads(export_json.read_text(encoding="utf-8"))
            self.assertEqual(len(json_payload["flows"]), 3)
            self.assertEqual(json_payload["flows"][1]["request"]["body_text"], "from-cli")
            ndjson_lines = export_ndjson.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(ndjson_lines), 3)
            self.assertTrue(all(json.loads(line)["kind"] == "http" for line in ndjson_lines))
            har_payload = json.loads(export_har.read_text(encoding="utf-8"))
            self.assertEqual(har_payload["log"]["version"], "1.2")
            self.assertEqual(len(har_payload["log"]["entries"]), 3)
            self.assertEqual(har_payload["log"]["entries"][0]["response"]["status"], 404)
            self.assertTrue(har_payload["log"]["entries"][0]["request"]["url"].endswith("/status/404"))

            stdout_export = run_cli("--home", str(self.home), "flows", "export", "--format", "ndjson", "--limit", "2")
            self.assertEqual(stdout_export.returncode, 0, stdout_export.stderr)
            self.assertEqual(len(stdout_export.stdout.splitlines()), 2)
            limited_export = run_cli(
                "--home", str(self.home), "--json", "flows", "export", str(self.tmp / "short.json"), "--limit", "1"
            )
            self.assertEqual(json.loads(limited_export.stdout)["flows"], 1)
            self.assertEqual(len(json.loads((self.tmp / "short.json").read_text(encoding="utf-8"))["flows"]), 1)

            cleared = run_cli("--home", str(self.home), "--json", "flows", "clear")
            self.assertEqual(cleared.returncode, 0, cleared.stderr)
            self.assertEqual(json.loads(cleared.stdout)["cleared"], 3)
            empty_list = run_cli("--home", str(self.home), "flows", "list", "--json")
            self.assertEqual(json.loads(empty_list.stdout), [])
            empty_journal = self.home / "flows.ndjson"
            self.assertEqual(empty_journal.read_text(encoding="utf-8"), "")

            self.assertEqual(http_via_proxy(proxy_url, "GET", upstream.url("/json?value=target")).status, 200)
            target_flow = json.loads(run_cli("--home", str(self.home), "flows", "list", "--json").stdout)[0]
            self.assertEqual(target_flow["id"], "f_000004")
            replay = run_cli(
                "--home", str(self.home), "--json", "replay", "f_000004",
                "--header", "X-New: added",
                "--body", "replay-cli",
                "--timeout", "5",
            )
            self.assertEqual(replay.returncode, 0, replay.stderr)
            replay_flow = json.loads(replay.stdout)
            self.assertEqual(replay_flow["id"], "f_000005")
            self.assertEqual(replay_flow["replay_of"], "f_000004")
            self.assertEqual(replay_flow["status"], 200)
            self.assertEqual(replay_flow["request"]["body_text"], "replay-cli")
            self.assertEqual(replay_flow["request"]["headers"]["x-new"], "added")
            self.assertEqual(replay_flow["response"]["body_json"]["value"], "target")
            self.assertEqual(len(upstream.requests), 5)
            self.assertEqual(upstream.requests[-1]["body"], b"replay-cli")

            human_replay = run_cli("--home", str(self.home), "replay", "f_000004")
            self.assertEqual(human_replay.returncode, 0, human_replay.stderr)
            self.assertIn("Replay f_000006", human_replay.stdout)
            self.assertIn("of f_000004", human_replay.stdout)

            stopped = run_cli("--home", str(self.home), "stop", "--json")
            self.assertEqual(stopped.returncode, 0, stopped.stderr)
            stopped_payload = json.loads(stopped.stdout)
            self.assertTrue(stopped_payload["stopped"])
            self.assertEqual(stopped_payload["pid"], state["pid"])
            time.sleep(0.2)
            self.assertFalse((self.home / "server.json").exists())
            after = run_cli("--home", str(self.home), "status", "--json")
            self.assertEqual(after.returncode, 3)
            self.assertFalse(json.loads(after.stdout)["running"])

    def test_cli_wait_succeeds_and_times_out(self) -> None:
        with LocalHttpServer() as upstream:
            state = self._start_cli()
            proxy_url = state["proxy_url"]
            http_via_proxy(proxy_url, "GET", upstream.url("/json?value=warmup"))
            first = json.loads(run_cli("--home", str(self.home), "flows", "list", "--json").stdout)[0]
            holder: dict[str, object] = {}

            def waiter() -> None:
                holder["result"] = run_cli(
                    "--home", str(self.home), "--json", "wait",
                    "--after-id", first["id"],
                    "--method", "POST",
                    "--timeout", "10",
                )

            thread = threading.Thread(target=waiter, daemon=True)
            thread.start()
            time.sleep(0.5)
            self.assertEqual(http_via_proxy(proxy_url, "POST", upstream.url("/echo"), body=b"later").status, 200)
            thread.join(timeout=15)
            result = holder.get("result")
            self.assertIsNotNone(result)
            assert hasattr(result, "returncode")
            self.assertEqual(result.returncode, 0, result.stderr)
            flow = json.loads(result.stdout)
            self.assertEqual(flow["method"], "POST")
            self.assertEqual(flow["path"], "/echo")
            self.assertEqual(flow["request"]["body_text"], "later")

            timed_out = run_cli(
                "--home", str(self.home), "--json", "wait",
                "--after-id", flow["id"],
                "--method", "DELETE",
                "--timeout", "0.25",
            )
            self.assertEqual(timed_out.returncode, 124)
            error = json.loads(timed_out.stderr)
            self.assertEqual(error["error"]["code"], "timeout")
            self.assertEqual(timed_out.stdout, "")

    def test_control_api_requires_bearer_token_and_second_daemon_is_refused(self) -> None:
        with Proxy(home=self.home, port=0, control_port=0) as proxy:
            state_path = self.home / "server.json"
            state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertTrue(state["control_token"])
            control_url = state["control_url"]
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            with opener.open(control_url + "/health", timeout=2) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(json.loads(response.read())["service"], "proxyloom")

            for headers in ({}, {"Authorization": "Bearer wrong"}):
                request = urllib.request.Request(control_url + "/flows", headers=headers)
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    opener.open(request, timeout=2)
                self.assertEqual(caught.exception.code, 401)
                caught.exception.close()

            request = urllib.request.Request(
                control_url + "/status",
                headers={"Authorization": f"Bearer {state['control_token']}"},
            )
            with opener.open(request, timeout=2) as response:
                payload = json.loads(response.read())
                self.assertTrue(payload["running"])
            with self.assertRaises(DaemonAlreadyRunning) as caught:
                Proxy(home=self.home, port=0, control_port=0).start()
            self.assertEqual(caught.exception.state["pid"], state["pid"])
            self.assertTrue(proxy.client.is_running())
            self.assertTrue(proxy.client.health()["ok"])
        self.assertFalse(ProxyClient(self.home).is_running())
        self.assertFalse(state_path.exists())

    def test_sdk_wait_for_timeout_after_id_and_exports(self) -> None:
        with LocalHttpServer() as upstream:
            with Proxy(home=self.home, port=0, control_port=0) as proxy:
                self.assertEqual(proxy.env()["HTTP_PROXY"], proxy.url)
                self.assertEqual(proxy.env()["https_proxy"], proxy.url)
                self.assertTrue(proxy.client.is_running())
                http_via_proxy(proxy.url, "GET", upstream.url("/json?value=one"))
                first = proxy.wait_for(after_id=None)
                self.assertEqual(first.path, "/json?value=one")
                with self.assertRaises(FlowWaitTimeout):
                    proxy.wait_for(after_id=first.id, timeout=0.2)

                timer = threading.Timer(
                    0.25,
                    lambda: http_via_proxy(proxy.url, "POST", upstream.url("/echo"), body=b"sdk-later"),
                )
                timer.start()
                try:
                    second = proxy.wait_for(
                        lambda f: f.method == "POST" and f.path == "/echo",
                        after_id=first.id,
                        timeout=6.0,
                    )
                finally:
                    timer.join(timeout=5)
                self.assertEqual(second.request_text, "sdk-later")
                self.assertEqual(len(proxy.flows()), 2)
                self.assertEqual(len(proxy.client.summaries(limit=10)), 2)
                self.assertEqual(proxy.export(self.tmp / "export.json", format="json"), 2)
                self.assertEqual(proxy.export(self.tmp / "export.ndjson", format="ndjson"), 2)
                self.assertEqual(proxy.export(self.tmp / "export.har", format="har"), 2)
                with self.assertRaises(ValueError):
                    proxy.export(self.tmp / "nope.txt", format="text")
                exported = json.loads((self.tmp / "export.har").read_text(encoding="utf-8"))
                self.assertEqual(len(exported["log"]["entries"]), 2)
                self.assertEqual(exported["log"]["entries"][0]["request"]["postData"]["text"], "sdk-later")
                self.assertEqual(exported["log"]["entries"][1]["response"]["status"], 200)
                with self.assertRaises(DaemonAlreadyRunning):
                    Proxy(home=self.home, port=0, control_port=0).start()
            self.assertFalse(ProxyClient(self.home).is_running())
            self.assertEqual(Proxy(home=self.home, port=0, control_port=0).stop()["reason"], "not_started")

    def test_ca_cli_init_show_and_https_status(self) -> None:
        if not CRYPTOGRAPHY_AVAILABLE:
            self.skipTest("cryptography is not installed")
        before = run_cli("--home", str(self.home), "--json", "ca", "show")
        self.assertEqual(before.returncode, 0, before.stderr)
        self.assertFalse(json.loads(before.stdout)["exists"])
        created = run_cli("--home", str(self.home), "--json", "ca", "init")
        self.assertEqual(created.returncode, 0, created.stderr)
        info = json.loads(created.stdout)
        self.assertTrue(info["exists"])
        self.assertTrue(Path(info["cert_path"]).is_file())
        self.assertTrue(Path(info["key_path"]).is_file())
        human = run_cli("--home", str(self.home), "ca", "show")
        self.assertEqual(human.returncode, 0, human.stderr)
        self.assertIn(info["fingerprint_sha256"], human.stdout)

        state = self._start_cli("--https")
        self.assertTrue(state["https"])
        self.assertEqual(state["ca_fingerprint_sha256"], info["fingerprint_sha256"])
        status = json.loads(run_cli("--home", str(self.home), "--json", "status").stdout)
        self.assertTrue(status["https"]["enabled"])
        self.assertEqual(status["https"]["ca_cert"], info["cert_path"])


if __name__ == "__main__":
    unittest.main()
