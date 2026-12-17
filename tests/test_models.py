from __future__ import annotations

import base64
import gzip
import json
import unittest

from tests.helpers import CRYPTOGRAPHY_AVAILABLE, LoomTestCase

from proxyloom.ca import CertificateAuthority, normalize_host_for_certificate
from proxyloom.config import Settings, resolve_home
from proxyloom.models import Flow
from proxyloom.store import FlowStore
from proxyloom.util import (
    body_to_wire,
    decode_wire_body,
    headers_to_pairs,
    merge_headers,
    normalize_headers,
)


class UtilTests(LoomTestCase):
    def test_normalize_headers_preserves_multi_value_semantics(self) -> None:
        normalized = normalize_headers(
            [
                ("X-Test", "one"),
                ("x-test", "two"),
                ("Set-Cookie", "a=1"),
                ("set-cookie", "b=2"),
                ("Cookie", "a=1"),
                ("cookie", "b=2"),
            ]
        )
        self.assertEqual(normalized["x-test"], "one, two")
        self.assertEqual(normalized["set-cookie"], "a=1\nb=2")
        self.assertEqual(normalized["cookie"], "a=1; b=2")
        pairs = headers_to_pairs(normalized)
        self.assertIn(("set-cookie", "a=1"), pairs)
        self.assertIn(("set-cookie", "b=2"), pairs)

    def test_merge_headers_is_case_insensitive_and_can_remove(self) -> None:
        merged = merge_headers({"X-Keep": "yes", "X-Drop": "old"}, {"x-drop": None, "x-new": "ok"})
        self.assertEqual(merged, {"x-keep": "yes", "x-new": "ok"})
        with self.assertRaises(ValueError):
            merge_headers({}, {"bad header": "x"})

    def test_body_views_text_json_binary_gzip_and_truncation(self) -> None:
        json_body = '{"message":"你好","n":1}'.encode("utf-8")
        view = body_to_wire(json_body, {"content-type": "application/json; charset=utf-8"}, len(json_body), False)
        self.assertEqual(view["body_text"], '{"message":"你好","n":1}')
        self.assertEqual(view["body_json"], {"message": "你好", "n": 1})
        self.assertEqual(base64.b64decode(view["body_base64"]), json_body)

        binary = bytes([0, 1, 2, 255, 254])
        bview = body_to_wire(binary, {"content-type": "application/octet-stream"}, len(binary), False)
        self.assertEqual(bview["body_text"], "")
        self.assertNotIn("body_json", bview)
        self.assertEqual(base64.b64decode(bview["body_base64"]), binary)

        packed = gzip.compress(json.dumps({"packed": True}).encode("utf-8"))
        gview = body_to_wire(packed, {"content-type": "application/json", "content-encoding": "gzip"}, len(packed), False)
        self.assertEqual(gview["body_json"], {"packed": True})
        self.assertEqual(base64.b64decode(gview["body_base64"]), packed)

        tview = body_to_wire(json_body[:10], {"content-type": "application/json"}, len(json_body), True)
        self.assertTrue(tview["body_truncated"])
        self.assertEqual(tview["body_size"], len(json_body))
        self.assertNotIn("body_json", tview)

    def test_decode_unknown_encoding_does_not_leak_compressed_noise(self) -> None:
        self.assertEqual(decode_wire_body(b"\x1b\x00garbage", {"content-encoding": "br"}, False), "")


class ModelTests(LoomTestCase):
    def test_flow_round_trip(self) -> None:
        flow = Flow(
            id="f_000007",
            method="POST",
            url="https://api.example.test/v1/items?q=1",
            scheme="https",
            host="api.example.test",
            port=443,
            path="/v1/items?q=1",
            status=201,
            duration_ms=12.3456,
            request_headers={"content-type": "application/json", "host": "api.example.test"},
            request_body=b'{"name":"loom"}',
            request_body_size=15,
            response_headers={"content-type": "application/json"},
            response_body=b'{"id":1}',
            response_body_size=8,
            mitm=True,
            replay_of="f_000001",
            source="replay",
        )
        wire = flow.to_dict()
        self.assertEqual(wire["request"]["body_json"], {"name": "loom"})
        self.assertEqual(wire["response"]["body_json"], {"id": 1})
        self.assertEqual(wire["replay_of"], "f_000001")
        restored = Flow.from_dict(json.loads(json.dumps(wire)))
        self.assertEqual(restored.request_body, b'{"name":"loom"}')
        self.assertEqual(restored.response_body, b'{"id":1}')
        self.assertEqual(restored.response_json, {"id": 1})
        self.assertTrue(restored.mitm)
        self.assertEqual(restored.source, "replay")
        summary = flow.summary()
        self.assertEqual(summary["path"], "/v1/items?q=1")
        self.assertEqual(summary["response_body_size"], 8)

    def test_failed_flow_has_null_response_and_error(self) -> None:
        flow = Flow(method="GET", url="http://127.0.0.1:1/x", host="127.0.0.1", port=1, path="/x", error="refused")
        wire = flow.to_dict()
        self.assertIsNone(wire["response"])
        self.assertIsNone(wire["status"])
        self.assertEqual(wire["error"], "refused")

    def test_tunnel_flow_shape(self) -> None:
        flow = Flow(
            kind="tunnel",
            method="CONNECT",
            scheme="tcp",
            host="example.test",
            port=443,
            url="example.test:443",
            path="",
            status=200,
            bytes_client_to_server=10,
            bytes_server_to_client=20,
        )
        wire = flow.to_dict()
        self.assertNotIn("request", wire)
        self.assertEqual(wire["bytes_client_to_server"], 10)
        self.assertEqual(Flow.from_dict(wire).bytes_server_to_client, 20)


class ConfigTests(LoomTestCase):
    def test_resolve_home_precedence(self) -> None:
        import os

        previous = os.environ.get("PROXYLOOM_HOME")
        try:
            os.environ["PROXYLOOM_HOME"] = str(self.tmp / "env-home")
            self.assertEqual(resolve_home(), (self.tmp / "env-home").resolve())
            self.assertEqual(resolve_home(self.tmp / "explicit"), (self.tmp / "explicit").resolve())
        finally:
            if previous is None:
                os.environ.pop("PROXYLOOM_HOME", None)
            else:
                os.environ["PROXYLOOM_HOME"] = previous

    def test_settings_validation(self) -> None:
        Settings(home=self.home, proxy_port=0, control_port=0).validate()
        with self.assertRaises(ValueError):
            Settings(home=self.home, proxy_port=8080, control_port=8080).validate()
        with self.assertRaises(ValueError):
            Settings(home=self.home, max_body_bytes=100, max_message_bytes=10).validate()
        with self.assertRaises(ValueError):
            Settings(home=self.home, proxy_port=70000, control_port=0).validate()
        with self.assertRaises(ValueError):
            Settings(home=self.home, upstream_ca_file=self.tmp / "missing.pem").validate()


class StoreTests(LoomTestCase):
    def _flow(self, path: str, method: str = "GET", status: int = 200, host: str = "api.test") -> Flow:
        return Flow(
            method=method,
            url=f"http://{host}{path}",
            host=host,
            port=80,
            path=path,
            status=status,
            request_headers={"content-type": "text/plain"},
            request_body=b"needle" if "needle" in path else b"",
            request_body_size=6 if "needle" in path else 0,
            response_body=b'{"ok":true}',
            response_body_size=11,
        )

    def test_add_get_query_clear_and_journal(self) -> None:
        store = FlowStore(self.home, max_flows=3)
        try:
            for index in range(4):
                flow = self._flow(
                    f"/items/{index}" + ("?needle=1" if index == 2 else ""),
                    method="POST" if index % 2 else "GET",
                    status=200 if index != 1 else 404,
                    host="api.test" if index != 3 else "other.test",
                )
                store.add(flow)
                self.assertEqual(flow.id, f"f_{index + 1:06d}")
            self.assertEqual(store.stats()["in_memory"], 3)
            self.assertEqual(store.stats()["dropped"], 1)
            self.assertEqual(store.stats()["captured_total"], 4)
            self.assertIsNone(store.get("f_000001"))
            self.assertEqual(store.get("f_000004").host, "other.test")

            newest = store.query()
            self.assertEqual([f.id for f in newest], ["f_000004", "f_000003", "f_000002"])
            self.assertEqual([f.id for f in store.query(method="post")], ["f_000004", "f_000002"])
            self.assertEqual([f.id for f in store.query(status=404)], ["f_000002"])
            self.assertEqual([f.id for f in store.query(host="*.test")], ["f_000004", "f_000003", "f_000002"])
            self.assertEqual([f.id for f in store.query(host="other.test")], ["f_000004"])
            self.assertEqual([f.id for f in store.query(search="NEEDLE")], ["f_000003"])
            self.assertEqual([f.id for f in store.query(path="/items/3")], ["f_000004"])
            self.assertEqual([f.id for f in store.query(limit=1)], ["f_000004"])
            self.assertEqual([f.id for f in store.query(newest_first=False)], ["f_000002", "f_000003", "f_000004"])

            journal_lines = store.path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(journal_lines), 4)
            self.assertEqual(json.loads(journal_lines[0])["id"], "f_000001")
            self.assertEqual(store.clear(), 3)
            self.assertEqual(store.query(), [])
            self.assertEqual(store.path.read_text(encoding="utf-8"), "")
            self.assertEqual(store.stats()["cleared"], 3)
        finally:
            store.close()


@unittest.skipUnless(CRYPTOGRAPHY_AVAILABLE, "cryptography is not installed")
class CertificateAuthorityTests(LoomTestCase):
    def test_normalize_host(self) -> None:
        self.assertEqual(normalize_host_for_certificate("[::1]"), "::1")
        self.assertEqual(normalize_host_for_certificate("Example.COM."), "example.com")
        with self.assertRaises(ValueError):
            normalize_host_for_certificate("bad/host")

    def test_ca_created_reused_and_leaf_cached(self) -> None:
        ca = CertificateAuthority(self.home)
        self.assertFalse(ca.exists)
        ca.ensure()
        self.assertTrue(ca.exists)
        self.assertTrue(ca.cert_path.is_file())
        self.assertTrue(ca.key_path.is_file())
        self.assertTrue(ca.leaf_key_path.is_file())
        fingerprint = ca.fingerprint()
        self.assertIsNotNone(fingerprint)
        self.assertEqual(len(fingerprint.split(":")), 32)
        context1 = ca.server_context_for("example.test")
        context2 = ca.server_context_for("EXAMPLE.test")
        self.assertIs(context1, context2)
        self.assertIs(context1, ca.server_context_for("example.test"))
        self.assertEqual(len(list(ca.hosts_dir.glob("*.pem"))), 1)

        fresh = CertificateAuthority(self.home)
        fresh.ensure()
        self.assertEqual(fresh.fingerprint(), fingerprint)
        self.assertEqual(fresh.info()["cert_path"], str(ca.cert_path))

    def test_leaf_certificate_has_expected_san_for_dns_and_ip(self) -> None:
        from cryptography import x509

        ca = CertificateAuthority(self.home)
        ca.server_context_for("api.example.test")
        ca.server_context_for("127.0.0.1")
        certs = list(ca.hosts_dir.glob("*.pem"))
        self.assertEqual(len(certs), 2)
        kinds = set()
        for cert_path in certs:
            cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
            san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
            for name in san:
                kinds.add("ip" if isinstance(name, x509.IPAddress) else "dns")
        self.assertEqual(kinds, {"dns", "ip"})


if __name__ == "__main__":
    unittest.main()
