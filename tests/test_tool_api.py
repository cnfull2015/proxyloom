from __future__ import annotations

import http.client
import json
import unittest
from urllib.parse import urlsplit

from tests.helpers import LoomTestCase, run_cli
from proxyloom import __version__


class ToolHttpApiTests(LoomTestCase):
    def _start_service(self) -> tuple[dict, str, int]:
        result = run_cli(
            "--home", str(self.home), "--json", "start",
            "--api-port", "0", "--proxy-port", "0", "--wait", "20",
        )
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.addCleanup(lambda: run_cli("--home", str(self.home), "stop", timeout=20))
        state = json.loads((self.home / "service.json").read_text(encoding="utf-8"))
        parsed = urlsplit(state["api_url"])
        return state, parsed.hostname, int(parsed.port)

    @staticmethod
    def _request(host: str, port: int, method: str, path: str, token: str | None = None, body: bytes | None = None):
        connection = http.client.HTTPConnection(host, port, timeout=10)
        headers = {"Accept": "application/json"}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            raw = response.read()
            return response.status, json.loads(raw.decode("utf-8")) if raw else None
        finally:
            connection.close()

    def test_auth_routes_and_tool_envelopes(self) -> None:
        state, host, port = self._start_service()
        token = state["token"]
        status_code, payload = self._request(host, port, "GET", "/health")
        self.assertEqual(status_code, 200)
        self.assertEqual(payload, {"ok": True, "service": "proxyloom", "version": __version__})

        status_code, payload = self._request(host, port, "GET", "/v1/status")
        self.assertEqual(status_code, 401)
        self.assertEqual(payload["error"]["code"], "unauthorized")
        status_code, payload = self._request(host, port, "GET", "/v1/status", token="wrong")
        self.assertEqual(status_code, 401)

        status_code, payload = self._request(host, port, "GET", "/v1/status", token=token)
        self.assertEqual(status_code, 200)
        self.assertTrue(payload["running"])
        self.assertEqual(payload["api"]["url"], state["api_url"])
        self.assertEqual(len(payload["sessions"]), 1)

        status_code, payload = self._request(host, port, "GET", "/v1/tools", token=token)
        self.assertEqual(status_code, 200)
        self.assertEqual(len(payload["tools"]), 25)
        self.assertIn("proxy_start", {tool["name"] for tool in payload["tools"]})

        status_code, payload = self._request(
            host, port, "POST", "/v1/tools/proxy_list", token=token, body=b"{}"
        )
        self.assertEqual(status_code, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["tool"], "proxy_list")
        self.assertEqual(len(payload["result"]["sessions"]), 1)

        # Domain and validation errors use HTTP 200 with ok=false.
        status_code, payload = self._request(
            host, port, "POST", "/v1/tools/flows_get", token=token, body=b"{}"
        )
        self.assertEqual(status_code, 200)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"]["code"], "invalid_arguments")

        status_code, payload = self._request(
            host, port, "POST", "/v1/tools/not_a_tool", token=token, body=b"{}"
        )
        self.assertEqual(status_code, 200)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"]["code"], "unknown_tool")

        # Protocol-level errors use normal HTTP statuses.
        status_code, payload = self._request(
            host, port, "POST", "/v1/tools/proxy_list", token=token, body=b"not-json"
        )
        self.assertEqual(status_code, 400)
        self.assertEqual(payload["error"]["code"], "invalid_json")

        status_code, payload = self._request(
            host, port, "POST", "/v1/tools/proxy_list", token=token, body=b"[]"
        )
        self.assertEqual(status_code, 400)
        self.assertEqual(payload["error"]["code"], "invalid_request")

        status_code, payload = self._request(host, port, "GET", "/v1/not-a-route", token=token)
        self.assertEqual(status_code, 404)
        self.assertEqual(payload["error"]["code"], "not_found")
        status_code, payload = self._request(host, port, "GET", "/v1/tools/proxy_list", token=token)
        self.assertEqual(status_code, 405)
        self.assertEqual(payload["error"]["code"], "method_not_allowed")

    def test_tool_api_proxy_start_and_shutdown(self) -> None:
        state, host, port = self._start_service()
        token = state["token"]
        status_code, payload = self._request(
            host, port, "POST", "/v1/tools/proxy_start", token=token, body=json.dumps({"port": 0}).encode()
        )
        self.assertEqual(status_code, 200)
        self.assertTrue(payload["ok"])
        session = payload["result"]["session"]
        self.assertTrue(session["active"])
        self.assertNotEqual(session["port"], 0)

        status_code, payload = self._request(
            host, port, "POST", "/v1/tools/proxy_stop", token=token, body=json.dumps({"session_id": session["session_id"]}).encode()
        )
        self.assertEqual(status_code, 200)
        self.assertFalse(payload["result"]["session"]["active"])

        status_code, payload = self._request(host, port, "POST", "/v1/shutdown", token=token, body=b"{}")
        self.assertEqual(status_code, 200)
        self.assertTrue(payload["stopping"])


if __name__ == "__main__":
    unittest.main()
