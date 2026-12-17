from __future__ import annotations

import json
import threading
import time
import unittest
from pathlib import Path

from tests.helpers import (
    CRYPTOGRAPHY_AVAILABLE,
    LocalHttpServer,
    LoomTestCase,
    http_via_proxy,
    run_cli,
)
from proxyloom import __version__


class OneShotCliTests(LoomTestCase):
    def _start(self, *extra: str, env_extra: dict[str, str] | None = None) -> dict:
        result = run_cli(
            "--home", str(self.home), "--json", "start",
            "--api-port", "0", "--proxy-port", "0", "--wait", "20", *extra,
            env_extra=env_extra, timeout=35,
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.addCleanup(lambda: run_cli("--home", str(self.home), "stop", timeout=20))
        return json.loads(result.stdout)

    @staticmethod
    def _proxy_url(state: dict) -> str:
        return next(s for s in state["sessions"] if s["session_id"] == state["default_session_id"])["proxy_url"]

    def test_version_help_and_not_running(self) -> None:
        result = run_cli("--version")
        self.assertEqual(result.returncode, 0)
        self.assertIn(f"proxyloom {__version__}", result.stdout)
        result = run_cli("version", "--json")
        self.assertEqual(json.loads(result.stdout)["version"], __version__)
        self.assertEqual(run_cli("flows").returncode, 2)
        self.assertEqual(run_cli("proxy").returncode, 2)
        self.assertEqual(run_cli("not-a-command").returncode, 2)
        status = run_cli("--home", str(self.home), "status", "--json")
        self.assertEqual(status.returncode, 3, status.stderr)
        self.assertFalse(json.loads(status.stdout)["running"])
        stopped = run_cli("--home", str(self.home), "stop", "--json")
        self.assertEqual(stopped.returncode, 0, stopped.stderr)
        self.assertFalse(json.loads(stopped.stdout)["stopped"])

    def test_service_start_status_stop_and_duplicate_start(self) -> None:
        state = self._start()
        self.assertTrue(state["running"])
        self.assertEqual(state["version"], __version__)
        self.assertEqual(state["service"], "proxyloom")
        self.assertNotIn("token", json.dumps(state))
        self.assertNotIn("control_token", json.dumps(state))
        self.assertTrue(state["api"]["url"].startswith("http://127.0.0.1:"))
        session = state["sessions"][0]
        self.assertEqual(session["session_id"], state["default_session_id"])
        self.assertEqual(session["proxy_url"], f"http://127.0.0.1:{session['port']}")
        self.assertTrue(Path(session["journal_path"]).is_file())
        self.assertEqual(len(state["sessions"]), 1)

        status = run_cli("--home", str(self.home), "status", "--json")
        self.assertEqual(status.returncode, 0, status.stderr)
        payload = json.loads(status.stdout)
        self.assertTrue(payload["running"])
        self.assertEqual(payload["pid"], state["pid"])
        self.assertEqual(payload["api"]["url"], state["api"]["url"])
        human_status = run_cli("--home", str(self.home), "status")
        self.assertEqual(human_status.returncode, 0)
        self.assertIn("service is running", human_status.stdout)
        self.assertIn(session["proxy_url"], human_status.stdout)

        listed = run_cli("--home", str(self.home), "--json", "proxy", "list")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        self.assertEqual(len(json.loads(listed.stdout)["sessions"]), 1)

        duplicate = run_cli(
            "--home", str(self.home), "--json", "start", "--api-port", "0", "--proxy-port", "0", "--wait", "5"
        )
        self.assertEqual(duplicate.returncode, 1)
        self.assertEqual(json.loads(duplicate.stderr)["error"]["code"], "already_running")

        tools = run_cli("--home", str(self.home), "--json", "tools", "list")
        self.assertEqual(tools.returncode, 0, tools.stderr)
        names = {tool["name"] for tool in json.loads(tools.stdout)}
        self.assertEqual(len(names), 25)
        self.assertTrue({"proxy_start", "proxy_list", "proxy_stop", "flows_list", "flows_get", "flows_wait", "flows_replay", "flows_clear", "flows_export", "ca_show", "ca_init", "sunny_start", "sunny_events_list", "sunny_call", "sunny_catalog"} <= names)

        stopped = run_cli("--home", str(self.home), "stop", "--json")
        self.assertEqual(stopped.returncode, 0, stopped.stderr)
        self.assertTrue(json.loads(stopped.stdout)["stopped"])
        deadline = time.monotonic() + 3
        while (self.home / "service.json").exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse((self.home / "service.json").exists())
        after = run_cli("--home", str(self.home), "status", "--json")
        self.assertEqual(after.returncode, 3)
        self.assertFalse(json.loads(after.stdout)["running"])

    def test_one_shot_flows_replay_export_and_offline_files(self) -> None:
        with LocalHttpServer() as upstream:
            state = self._start()
            proxy_url = self._proxy_url(state)
            got = http_via_proxy(
                proxy_url, "GET", upstream.url("/json?value=alpha"), headers={"X-Token": "one-shot"}
            )
            self.assertEqual(got.status, 200)
            posted = http_via_proxy(
                proxy_url, "POST", upstream.url("/echo"), headers={"Content-Type": "text/plain"}, body=b"hello-body"
            )
            self.assertEqual(posted.status, 200)

            listing = run_cli("--home", str(self.home), "flows", "list", "--json")
            self.assertEqual(listing.returncode, 0, listing.stderr)
            rows = json.loads(listing.stdout)
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]["id"], "f_000002")
            self.assertEqual(rows[0]["method"], "POST")
            self.assertEqual(rows[1]["id"], "f_000001")
            filtered = run_cli(
                "--home", str(self.home), "flows", "list", "--method", "post", "--search", "HELLO-BODY", "--json"
            )
            self.assertEqual(filtered.returncode, 0, filtered.stderr)
            self.assertEqual([row["id"] for row in json.loads(filtered.stdout)], ["f_000002"])
            human_list = run_cli("--home", str(self.home), "flows", "list", "--limit", "1")
            self.assertEqual(human_list.returncode, 0, human_list.stderr)
            self.assertIn("f_000002", human_list.stdout)
            self.assertNotIn("f_000001", human_list.stdout)

            detail = run_cli("--home", str(self.home), "flows", "get", "f_000002", "--json")
            self.assertEqual(detail.returncode, 0, detail.stderr)
            flow = json.loads(detail.stdout)
            self.assertEqual(flow["request"]["body_text"], "hello-body")
            self.assertEqual(flow["response"]["body_json"]["body_text"], "hello-body")
            human_detail = run_cli("--home", str(self.home), "flows", "get", "f_000002")
            self.assertEqual(human_detail.returncode, 0, human_detail.stderr)
            self.assertIn("POST", human_detail.stdout)
            self.assertIn("hello-body", human_detail.stdout)

            missing = run_cli("--home", str(self.home), "flows", "get", "f_999999", "--json")
            self.assertEqual(missing.returncode, 1)
            self.assertEqual(json.loads(missing.stderr)["error"]["code"], "flow_not_found")

            payload_file = self.tmp / "payload.txt"
            payload_file.write_bytes(b"replayed-body")
            replay = run_cli(
                "--home", str(self.home), "--json", "replay", "f_000002",
                "--header", "X-Debug: yes",
                "--remove-header", "Accept-Encoding", "--body-file", str(payload_file),
            )
            self.assertEqual(replay.returncode, 0, replay.stderr)
            replayed = json.loads(replay.stdout)
            self.assertEqual(replayed["id"], "f_000003")
            self.assertEqual(replayed["replay_of"], "f_000002")
            self.assertEqual(replayed["request"]["headers"]["x-debug"], "yes")
            self.assertNotIn("accept-encoding", replayed["request"]["headers"])
            self.assertEqual(replayed["request"]["body_text"], "replayed-body")
            self.assertEqual(replayed["response"]["body_json"]["body_text"], "replayed-body")
            self.assertEqual(upstream.requests[-1]["body"], b"replayed-body")

            human_replay = run_cli(
                "--home", str(self.home), "flows", "replay", "f_000002", "--body", "human-replay"
            )
            self.assertEqual(human_replay.returncode, 0, human_replay.stderr)
            self.assertIn("Replay f_000004", human_replay.stdout)
            self.assertIn("of f_000002", human_replay.stdout)

            capture_json = self.home / "capture.json"
            capture_har = self.home / "capture.har"
            capture_ndjson = self.home / "capture.ndjson"
            for target, fmt in ((capture_json, "json"), (capture_har, "har"), (capture_ndjson, "ndjson")):
                exported = run_cli(
                    "--home", str(self.home), "--json", "flows", "export", str(target), "--format", fmt
                )
                self.assertEqual(exported.returncode, 0, exported.stderr)
                summary = json.loads(exported.stdout)
                self.assertEqual(summary["flows"], 4)
                self.assertEqual(summary["format"], fmt)
                self.assertEqual(Path(summary["path"]), target.resolve())
            json_document = json.loads(capture_json.read_text(encoding="utf-8"))
            self.assertEqual(len(json_document["flows"]), 4)
            har_document = json.loads(capture_har.read_text(encoding="utf-8"))
            self.assertEqual(har_document["log"]["version"], "1.2")
            self.assertEqual(len(har_document["log"]["entries"]), 4)
            self.assertEqual(len(capture_ndjson.read_text(encoding="utf-8").splitlines()), 4)

            # Offline stateless commands still use the common tool layer over HTTP.
            offline_list = run_cli(
                "--home", str(self.home), "flows", "list", "-r", str(capture_json), "--json"
            )
            self.assertEqual(offline_list.returncode, 0, offline_list.stderr)
            self.assertEqual(len(json.loads(offline_list.stdout)), 4)
            offline_get = run_cli(
                "--home", str(self.home), "flows", "get", "-r", str(capture_json), "f_000002", "--json"
            )
            self.assertEqual(offline_get.returncode, 0, offline_get.stderr)
            self.assertEqual(json.loads(offline_get.stdout)["request"]["body_text"], "hello-body")
            bad_file = run_cli("--home", str(self.home), "flows", "list", "-r", str(capture_har), "--json")
            self.assertEqual(bad_file.returncode, 1)
            self.assertEqual(json.loads(bad_file.stderr)["error"]["code"], "invalid_capture_file")
            offline_export = run_cli(
                "--home", str(self.home), "--json", "flows", "export", "-r", str(capture_json),
                "--format", "json", "--limit", "2", str(self.home / "offline.json"),
            )
            self.assertEqual(offline_export.returncode, 0, offline_export.stderr)
            self.assertEqual(json.loads(offline_export.stdout)["flows"], 2)
            stdout_export = run_cli(
                "--home", str(self.home), "flows", "export", "-r", str(capture_json), "--format", "ndjson", "--limit", "2"
            )
            self.assertEqual(stdout_export.returncode, 0, stdout_export.stderr)
            self.assertEqual(len(stdout_export.stdout.splitlines()), 2)
            offline_replay = run_cli(
                "--home", str(self.home), "--json", "flows", "replay", "-r", str(capture_json),
                "f_000002", "--body", "offline-replay",
            )
            self.assertEqual(offline_replay.returncode, 0, offline_replay.stderr)
            offline_new = json.loads(offline_replay.stdout)
            self.assertEqual(offline_new["replay_of"], "f_000002")
            self.assertEqual(offline_new["response"]["body_json"]["body_text"], "offline-replay")
            self.assertEqual(offline_new["source"], "replay")
            # Ephemeral offline replay did not add a flow to the live default session.
            live_count = json.loads(run_cli("--home", str(self.home), "flows", "list", "--json").stdout)
            self.assertEqual(len(live_count), 4)

            cleared = run_cli("--home", str(self.home), "--json", "flows", "clear")
            self.assertEqual(cleared.returncode, 0, cleared.stderr)
            self.assertEqual(json.loads(cleared.stdout)["cleared"], 4)
            self.assertEqual(json.loads(run_cli("--home", str(self.home), "flows", "list", "--json").stdout), [])

            # Generic tool call command mirrors the same contract.
            generic = run_cli(
                "--home", str(self.home), "--json", "tools", "call", "ca_show", "--args", "{}"
            )
            self.assertEqual(generic.returncode, 0, generic.stderr)
            self.assertIn("cert_path", json.loads(generic.stdout))
            bad_args = run_cli(
                "--home", str(self.home), "--json", "tools", "call", "flows_list", "--args", '{"limit":0}'
            )
            self.assertEqual(bad_args.returncode, 1)
            self.assertEqual(json.loads(bad_args.stderr)["error"]["code"], "invalid_arguments")

    def test_wait_command_succeeds_and_times_out(self) -> None:
        with LocalHttpServer() as upstream:
            state = self._start()
            proxy_url = self._proxy_url(state)
            http_via_proxy(proxy_url, "GET", upstream.url("/json?value=warmup"))
            first = json.loads(run_cli("--home", str(self.home), "flows", "list", "--json").stdout)[0]
            holder: dict[str, object] = {}

            def waiter() -> None:
                holder["result"] = run_cli(
                    "--home", str(self.home), "--json", "flows", "wait",
                    "--after-id", first["id"], "--method", "POST", "--path", "/echo", "--timeout", "10",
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
            self.assertEqual(flow["request"]["body_text"], "later")

            timed_out = run_cli(
                "--home", str(self.home), "--json", "wait",
                "--after-id", flow["id"], "--method", "DELETE", "--timeout", "0.25",
            )
            self.assertEqual(timed_out.returncode, 124)
            self.assertEqual(timed_out.stdout, "")
            self.assertEqual(json.loads(timed_out.stderr)["error"]["code"], "timeout")

    def test_dotenv_discovery_and_token_override(self) -> None:
        with LocalHttpServer() as upstream:
            state = self._start(env_extra={"PROXYLOOM_TOKEN": "env-token-test"})
            proxy_url = self._proxy_url(state)
            self.assertEqual(http_via_proxy(proxy_url, "GET", upstream.url("/json?value=env")).status, 200)
            env_path = self.tmp / "deploy.env"
            env_path.write_text(
                "\n".join(
                    [
                        "# deployment values",
                        f"PROXYLOOM_HOME={self.home}",
                        f"PROXYLOOM_API_URL={state['api']['url']}",
                        'export PROXYLOOM_TOKEN="env-token-test"',
                        "",
                    ]
                ),
                encoding="utf-8",
            )
            listed = run_cli("--env-file", str(env_path), "--json", "flows", "list")
            self.assertEqual(listed.returncode, 0, listed.stderr)
            self.assertEqual(len(json.loads(listed.stdout)), 1)
            # Process environment overrides .env.
            wrong = run_cli(
                "--env-file", str(env_path), "--json", "flows", "list",
                env_extra={"PROXYLOOM_TOKEN": "wrong"},
            )
            self.assertEqual(wrong.returncode, 1)
            self.assertEqual(json.loads(wrong.stderr)["error"]["code"], "unauthorized")
            # A custom deployment URL with the wrong token also fails clearly.
            bad_env = self.tmp / "bad.env"
            bad_env.write_text(
                f"PROXYLOOM_HOME={self.home}\nPROXYLOOM_API_URL={state['api']['url']}\nPROXYLOOM_TOKEN=wrong\n",
                encoding="utf-8",
            )
            bad = run_cli("--env-file", str(bad_env), "--json", "proxy", "list")
            self.assertEqual(bad.returncode, 1)
            self.assertEqual(json.loads(bad.stderr)["error"]["code"], "unauthorized")

    def test_proxy_session_commands_and_multiple_sessions(self) -> None:
        with LocalHttpServer() as upstream:
            state = self._start()
            first_url = self._proxy_url(state)
            created = run_cli("--home", str(self.home), "--json", "proxy", "start", "--port", "0")
            self.assertEqual(created.returncode, 0, created.stderr)
            extra = json.loads(created.stdout)["session"]
            self.assertNotEqual(extra["session_id"], state["default_session_id"])
            self.assertEqual(extra["proxy_url"], f"http://127.0.0.1:{extra['port']}")
            self.assertTrue(extra["active"])
            self.assertEqual(http_via_proxy(extra["proxy_url"], "GET", upstream.url("/json?value=extra")).status, 200)
            # Default session still has no flows; active session is the new one.
            active_rows = json.loads(run_cli("--home", str(self.home), "flows", "list", "--json").stdout)
            self.assertEqual(len(active_rows), 1)
            default_rows = json.loads(
                run_cli("--home", str(self.home), "flows", "list", "--session", state["default_session_id"], "--json").stdout
            )
            self.assertEqual(default_rows, [])
            proxies = run_cli("--home", str(self.home), "--json", "proxy", "list")
            payload = json.loads(proxies.stdout)
            self.assertEqual(len(payload["sessions"]), 2)
            self.assertEqual(payload["active_session_id"], extra["session_id"])
            human_proxies = run_cli("--home", str(self.home), "proxy", "list")
            self.assertIn("*active*", human_proxies.stdout)
            self.assertIn(extra["session_id"], human_proxies.stdout)
            stopped = run_cli("--home", str(self.home), "--json", "proxy", "stop", extra["session_id"])
            self.assertEqual(stopped.returncode, 0, stopped.stderr)
            self.assertFalse(json.loads(stopped.stdout)["session"]["active"])
            remaining = json.loads(run_cli("--home", str(self.home), "--json", "proxy", "list").stdout)
            self.assertEqual(len(remaining["sessions"]), 1)
            self.assertEqual(remaining["active_session_id"], state["default_session_id"])
            self.assertEqual(http_via_proxy(first_url, "GET", upstream.url("/json?value=default")).status, 200)

    def test_ca_commands_are_one_shot_tool_calls(self) -> None:
        self._start()
        before = run_cli("--home", str(self.home), "--json", "ca", "show")
        self.assertEqual(before.returncode, 0, before.stderr)
        self.assertFalse(json.loads(before.stdout)["exists"])
        if not CRYPTOGRAPHY_AVAILABLE:
            init = run_cli("--home", str(self.home), "--json", "ca", "init")
            self.assertEqual(init.returncode, 1)
            self.assertEqual(json.loads(init.stderr)["error"]["code"], "unavailable")
            self.skipTest("cryptography is not installed")
        initialized = run_cli("--home", str(self.home), "--json", "ca", "init")
        self.assertEqual(initialized.returncode, 0, initialized.stderr)
        info = json.loads(initialized.stdout)
        self.assertTrue(info["exists"])
        shown = run_cli("--home", str(self.home), "ca", "show")
        self.assertEqual(shown.returncode, 0, shown.stderr)
        self.assertIn(info["fingerprint_sha256"], shown.stdout)


if __name__ == "__main__":
    unittest.main()
