from __future__ import annotations

import io
import json
import queue
import subprocess
import sys
import threading
import time
import unittest

from tests.helpers import (
    LocalHttpServer,
    LoomTestCase,
    cli_environment,
    http_via_proxy,
    run_cli,
)
from proxyloom import MCPServer, ServiceClient


class _McpProcess:
    def __init__(self, home) -> None:
        self.process = subprocess.Popen(
            [sys.executable, "-m", "proxyloom", "mcp", "--home", str(home)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
            env=cli_environment(),
        )
        assert self.process.stdin is not None and self.process.stdout is not None
        self._lines: "queue.Queue[str]" = queue.Queue()
        self._pending: dict[object, dict] = {}
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()
        self._next_id = 1

    def _read_loop(self) -> None:
        assert self.process.stdout is not None
        for line in self.process.stdout:
            self._lines.put(line)

    def send(self, message: dict) -> None:
        assert self.process.stdin is not None
        self.process.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
        self.process.stdin.flush()

    def send_request(self, method: str, params: dict | None = None) -> int:
        request_id = self._next_id
        self._next_id += 1
        message: dict = {"jsonrpc": "2.0", "id": request_id, "method": method}
        if params is not None:
            message["params"] = params
        self.send(message)
        return request_id

    def read_response(self, request_id: object, timeout: float = 12.0) -> dict:
        if request_id in self._pending:
            return self._pending.pop(request_id)
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"no MCP response for id {request_id!r}")
            try:
                line = self._lines.get(timeout=remaining)
            except queue.Empty as exc:
                raise TimeoutError(f"no MCP response for id {request_id!r}") from exc
            if not line.strip():
                continue
            message = json.loads(line)
            if message.get("id") == request_id:
                return message
            self._pending[message.get("id")] = message

    def request(self, method: str, params: dict | None = None, timeout: float = 12.0) -> dict:
        return self.read_response(self.send_request(method, params), timeout=timeout)

    def initialize(self, version: str = "2025-11-25") -> dict:
        response = self.request(
            "initialize",
            {
                "protocolVersion": version,
                "capabilities": {},
                "clientInfo": {"name": "proxyloom-tests", "version": "1.0"},
            },
        )
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return response

    def call_tool(self, name: str, arguments: dict | None = None, timeout: float = 12.0) -> dict:
        return self.request(
            "tools/call", {"name": name, "arguments": arguments or {}}, timeout=timeout
        )

    def close(self) -> tuple[int, str]:
        assert self.process.stdin is not None
        try:
            self.process.stdin.close()
        except OSError:
            pass
        code = self.process.wait(timeout=10)
        stderr = self.process.stderr.read() if self.process.stderr is not None else ""
        for stream in (self.process.stdout, self.process.stderr):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass
        return code, stderr

    def kill(self) -> None:
        if self.process.poll() is None:
            self.process.kill()
            self.process.wait(timeout=5)
        for stream in (self.process.stdin, self.process.stdout, self.process.stderr):
            if stream is not None:
                try:
                    stream.close()
                except (OSError, ValueError):
                    pass


class McpServerTests(LoomTestCase):
    def _start_service(self) -> dict:
        result = run_cli(
            "--home", str(self.home), "--json", "start",
            "--api-port", "0", "--proxy-port", "0", "--wait", "20",
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.addCleanup(lambda: run_cli("--home", str(self.home), "stop", timeout=20))
        return json.loads(result.stdout)

    def _spawn(self) -> _McpProcess:
        process = _McpProcess(self.home)
        self.addCleanup(process.kill)
        return process

    def test_full_stdio_workflow_through_local_service(self) -> None:
        with LocalHttpServer() as upstream:
            self._start_service()
            process = self._spawn()
            initialized = process.initialize("2025-06-18")
            result = initialized["result"]
            self.assertEqual(result["protocolVersion"], "2025-06-18")
            self.assertEqual(result["capabilities"], {"tools": {"listChanged": False}})
            self.assertEqual(result["serverInfo"]["name"], "proxyloom")
            self.assertIn("proxy_start", result["instructions"])
            self.assertEqual(process.request("ping")["result"], {})

            listed = process.request("tools/list", {})["result"]
            tools = {tool["name"]: tool for tool in listed["tools"]}
            self.assertEqual(len(tools), 11)
            self.assertEqual(tools["proxy_start"]["inputSchema"]["type"], "object")
            self.assertFalse(tools["proxy_start"]["inputSchema"]["additionalProperties"])
            self.assertIn("flows_wait", tools)
            self.assertIn("offline", tools["flows_list"]["description"].lower())

            started = process.call_tool("proxy_start", {"port": 0})
            self.assertFalse(started["result"]["isError"])
            session = started["result"]["structuredContent"]["session"]
            self.assertEqual(session["proxy_url"], f"http://127.0.0.1:{session['port']}")
            self.assertIn("proxy_url", started["result"]["content"][0]["text"])
            proxy_url = session["proxy_url"]
            sid = session["session_id"]

            # Wait in one MCP call, receive the proxy request on another path.
            wait_id = process.send_request(
                "tools/call",
                {"name": "flows_wait", "arguments": {"session_id": sid, "after_id": "f_000000", "method": "POST", "timeout": 8}},
            )
            time.sleep(0.25)
            self.assertEqual(http_via_proxy(proxy_url, "POST", upstream.url("/echo"), body=b"mcp-body").status, 200)
            waited = process.read_response(wait_id)
            self.assertFalse(waited["result"]["isError"])
            captured = waited["result"]["structuredContent"]["flow"]
            self.assertEqual(captured["method"], "POST")
            self.assertEqual(captured["request"]["body_text"], "mcp-body")
            flow_id = captured["id"]

            detail = process.call_tool("flows_get", {"session_id": sid, "flow_id": flow_id})["result"]
            self.assertFalse(detail["isError"])
            self.assertEqual(detail["structuredContent"]["flow"]["response"]["body_json"]["body_text"], "mcp-body")

            replayed = process.call_tool(
                "flows_replay",
                {"session_id": sid, "flow_id": flow_id, "headers": {"X-Debug": "mcp"}, "body_text": "mcp-replay"},
            )["result"]
            self.assertFalse(replayed["isError"])
            new_flow = replayed["structuredContent"]["flow"]
            self.assertEqual(new_flow["replay_of"], flow_id)
            self.assertEqual(new_flow["request"]["headers"]["x-debug"], "mcp")
            self.assertEqual(new_flow["response"]["body_json"]["body_text"], "mcp-replay")

            exported = process.call_tool("flows_export", {"session_id": sid, "format": "json", "limit": 10})["result"]
            self.assertFalse(exported["isError"])
            exported_payload = exported["structuredContent"]
            self.assertEqual(exported_payload["count"], 2)
            self.assertEqual(len(json.loads(exported_payload["content"])["flows"]), 2)

            listing = process.call_tool("flows_list", {"session_id": sid, "method": "POST"})["result"]
            self.assertEqual(len(listing["structuredContent"]["flows"]), 2)

            bad_args = process.call_tool("flows_get", {})["result"]
            self.assertTrue(bad_args["isError"])
            self.assertEqual(bad_args["structuredContent"]["error"]["code"], "invalid_arguments")
            wrong_type = process.call_tool("flows_list", {"limit": "many"})["result"]
            self.assertTrue(wrong_type["isError"])
            self.assertEqual(wrong_type["structuredContent"]["error"]["code"], "invalid_arguments")

            unknown_tool = process.call_tool("not_a_tool", {})
            self.assertEqual(unknown_tool["error"]["code"], -32602)
            unknown_method = process.request("no/such/method")
            self.assertEqual(unknown_method["error"]["code"], -32601)

            stopped = process.call_tool("proxy_stop", {"session_id": sid})["result"]
            self.assertFalse(stopped["isError"])
            # Stopping the still-active default session leaves no active session.
            default_stop = process.call_tool("proxy_stop", {})["result"]
            self.assertFalse(default_stop["isError"])
            no_session = process.call_tool("flows_list", {})["result"]
            self.assertTrue(no_session["isError"])
            self.assertEqual(no_session["structuredContent"]["error"]["code"], "no_active_session")

            code, stderr = process.close()
            self.assertEqual(code, 0, stderr)
            self.assertEqual(stderr, "")

    def test_protocol_negotiation_errors_and_static_tools_when_service_down(self) -> None:
        self._start_service()
        server = MCPServer(ServiceClient(home=self.home))
        for requested, expected in (
            ("2025-11-25", "2025-11-25"),
            ("2025-06-18", "2025-06-18"),
            ("2099-01-01", "2025-11-25"),
        ):
            response = server.handle_message(
                {
                    "jsonrpc": "2.0", "id": requested, "method": "initialize",
                    "params": {"protocolVersion": requested, "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}},
                }
            )
            self.assertEqual(response["result"]["protocolVersion"], expected)
        bad_init = server.handle_message(
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"capabilities": {}}}
        )
        self.assertEqual(bad_init["error"]["code"], -32602)
        self.assertIsNone(server.handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        batch = server.handle_message([])
        self.assertEqual(batch["error"]["code"], -32600)
        invalid = server.handle_message({"id": 2, "method": "ping"})
        self.assertEqual(invalid["error"]["code"], -32600)
        missing_params = server.handle_message({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"arguments": {}}})
        self.assertEqual(missing_params["error"]["code"], -32602)
        tools_when_down = server.handle_message({"jsonrpc": "2.0", "id": 4, "method": "tools/list"})
        self.assertEqual(len(tools_when_down["result"]["tools"]), 11)
        down_call = server.handle_message(
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "ca_show", "arguments": {}}}
        )
        self.assertFalse(down_call["result"]["isError"])  # service is up in this test
        self.assertIn("cert_path", down_call["result"]["structuredContent"])

        offline_client = ServiceClient(api_url="http://127.0.0.1:1", token="unused", home=self.home)
        offline_server = MCPServer(offline_client)
        still_listed = offline_server.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        self.assertEqual(len(still_listed["result"]["tools"]), 11)
        failed = offline_server.handle_message(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "ca_show", "arguments": {}}}
        )
        self.assertTrue(failed["result"]["isError"])
        self.assertEqual(failed["result"]["structuredContent"]["error"]["code"], "service_unavailable")

    def test_wait_tool_does_not_block_concurrent_tool_calls(self) -> None:
        self._start_service()
        process = self._spawn()
        initialized = process.initialize("2025-11-25")
        self.assertEqual(initialized["result"]["protocolVersion"], "2025-11-25")
        started = process.call_tool("proxy_start", {"port": 0})["result"]["structuredContent"]["session"]
        sid, proxy_url = started["session_id"], started["proxy_url"]
        wait_id = process.send_request(
            "tools/call",
            {"name": "flows_wait", "arguments": {"session_id": sid, "after_id": "f_000000", "timeout": 3.0}},
        )
        time.sleep(0.15)
        before = time.monotonic()
        list_id = process.send_request("tools/call", {"name": "proxy_list", "arguments": {"session_id": sid}})
        listed = process.read_response(list_id, timeout=3.0)
        elapsed = time.monotonic() - before
        self.assertFalse(listed["result"]["isError"])
        self.assertEqual(listed["result"]["structuredContent"]["sessions"][0]["session_id"], sid)
        self.assertLess(elapsed, 1.5)  # returned while flows_wait is still pending
        self.assertNotIn(wait_id, process._pending)

        with LocalHttpServer() as upstream:
            http_via_proxy(proxy_url, "GET", upstream.url("/json?value=concurrent"))
        waited = process.read_response(wait_id, timeout=5.0)
        self.assertFalse(waited["result"]["isError"])
        self.assertEqual(waited["result"]["structuredContent"]["flow"]["path"], "/json?value=concurrent")
        code, stderr = process.close()
        self.assertEqual(code, 0, stderr)

    def test_stdio_parse_error_and_unavailable_service_result(self) -> None:
        self._start_service()
        process = self._spawn()
        assert process.process.stdin is not None
        process.process.stdin.write("not-json\n")
        process.process.stdin.flush()
        parse_error = process.read_response(None)
        self.assertEqual(parse_error["error"]["code"], -32700)
        initialized = process.initialize("2025-11-25")
        self.assertEqual(initialized["result"]["protocolVersion"], "2025-11-25")
        code, stderr = process.close()
        self.assertEqual(code, 0, stderr)

        # Tests can also feed BytesIO buffers directly into serve_stdio.
        server = MCPServer(ServiceClient(home=self.home))
        messages = "\n".join(
            [
                "not-json",
                json.dumps({"jsonrpc": "2.0", "id": "p", "method": "ping"}),
                "",
            ]
        ).encode("utf-8")
        output = io.BytesIO()
        code = server.serve_stdio(io.BytesIO(messages), output)
        self.assertEqual(code, 0)
        decoded = [json.loads(line) for line in output.getvalue().decode("utf-8").splitlines()]
        by_id = {item.get("id"): item for item in decoded}
        self.assertEqual(by_id[None]["error"]["code"], -32700)
        self.assertEqual(by_id["p"]["result"], {})


if __name__ == "__main__":
    unittest.main()
