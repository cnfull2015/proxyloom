from __future__ import annotations

import ssl
import unittest

from tests.helpers import (
    CRYPTOGRAPHY_AVAILABLE,
    LocalHttpServer,
    LoomTestCase,
    https_via_proxy,
    run_cli,
)

from proxyloom import Proxy


@unittest.skipUnless(CRYPTOGRAPHY_AVAILABLE, "HTTPS interception tests require cryptography")
class HttpsTests(LoomTestCase):
    def test_mitm_captures_https_get_and_post(self) -> None:
        with LocalHttpServer(tls=True, cert_dir=self.tmp / "upstream") as upstream, Proxy(
            home=self.home,
            port=0,
            control_port=0,
            https=True,
            upstream_verify=False,
        ) as proxy:
            status = proxy.client.status()
            self.assertTrue(status["https"]["enabled"])
            ca_path = status["https"]["ca_cert"]
            self.assertTrue(ca_path and ca_path.endswith("ca.cert.pem"))
            context = ssl.create_default_context(cafile=ca_path)

            response = https_via_proxy(
                proxy.url,
                upstream.host,
                upstream.port,
                path="/json?value=secure",
                headers={"X-Secret": "captured"},
                context=context,
            )
            self.assertEqual(response.status, 200)
            self.assertEqual(response.json["value"], "secure")
            flow = proxy.wait_for(lambda f: f.kind == "http")
            self.assertTrue(flow.mitm)
            self.assertEqual(flow.scheme, "https")
            self.assertEqual(flow.method, "GET")
            self.assertEqual(flow.status, 200)
            self.assertEqual(flow.url, f"https://127.0.0.1:{upstream.port}/json?value=secure")
            self.assertEqual(flow.path, "/json?value=secure")
            self.assertEqual(flow.request_headers["x-secret"], "captured")
            self.assertEqual(flow.response_json["value"], "secure")

            posted = https_via_proxy(
                proxy.url,
                upstream.host,
                upstream.port,
                method="POST",
                path="/echo",
                headers={"Content-Type": "application/json"},
                body=b'{"secure":"yes"}',
                context=context,
            )
            self.assertEqual(posted.status, 200)
            self.assertEqual(posted.json["body_text"], '{"secure":"yes"}')
            post_flow = proxy.wait_for(lambda f: f.method == "POST")
            self.assertEqual(post_flow.request_json, {"secure": "yes"})
            self.assertEqual(post_flow.response_json["body_text"], '{"secure":"yes"}')
            self.assertEqual(proxy.client.status()["stats"]["by_kind"], {"http": 2, "tunnel": 0})
            self.assertEqual(len([f for f in proxy.flows() if f.kind == "tunnel"]), 0)

            replayed = proxy.replay(flow.id)
            self.assertEqual(replayed.replay_of, flow.id)
            self.assertEqual(replayed.scheme, "https")
            self.assertTrue(replayed.mitm)
            self.assertEqual(replayed.status, 200)
            self.assertEqual(replayed.response_json["value"], "secure")

    def test_mitm_verifies_upstream_with_default_trust_or_custom_ca(self) -> None:
        with LocalHttpServer(tls=True, cert_dir=self.tmp / "upstream") as upstream, Proxy(
            home=self.home / "trusted",
            port=0,
            control_port=0,
            https=True,
            upstream_ca_file=upstream.cert_path,
            upstream_verify=True,
        ) as trusted:
            ca_cert = trusted.client.status()["https"]["ca_cert"]
            context = ssl.create_default_context(cafile=ca_cert)
            ok = https_via_proxy(
                trusted.url, upstream.host, upstream.port, path="/json?value=verified", context=context
            )
            self.assertEqual(ok.status, 200)
            self.assertEqual(ok.json["value"], "verified")

        with LocalHttpServer(tls=True, cert_dir=self.tmp / "upstream2") as upstream, Proxy(
            home=self.home / "untrusted",
            port=0,
            control_port=0,
            https=True,
            upstream_verify=True,
        ) as strict:
            ca_cert = strict.client.status()["https"]["ca_cert"]
            context = ssl.create_default_context(cafile=ca_cert)
            response = https_via_proxy(
                strict.url, upstream.host, upstream.port, path="/json?value=should-fail", context=context
            )
            self.assertEqual(response.status, 502)
            self.assertIn("upstream connection failed", response.json["error"])
            flow = strict.wait_for(lambda f: f.kind == "http")
            self.assertIsNone(flow.status)
            self.assertIn("upstream connection failed", flow.error)
            self.assertEqual(strict.client.status()["settings"]["upstream_verify"], True)

    def test_connect_tunnel_without_https_is_opaque_and_counted(self) -> None:
        with LocalHttpServer(tls=True, cert_dir=self.tmp / "upstream") as upstream, Proxy(
            home=self.home, port=0, control_port=0, https=False
        ) as proxy:
            context = ssl.create_default_context(cafile=str(upstream.cert_path))
            response = https_via_proxy(
                proxy.url,
                upstream.host,
                upstream.port,
                path="/echo",
                headers={"X-Tunnel": "secret"},
                context=context,
            )
            self.assertEqual(response.status, 200)
            self.assertEqual(response.json["path"], "/echo")
            echoed_headers = {name.lower(): value for name, value in response.json["headers"]}
            self.assertEqual(echoed_headers["x-tunnel"], "secret")
            tunnel = proxy.wait_for(lambda f: f.kind == "tunnel", timeout=5.0)
            self.assertEqual(tunnel.status, 200)
            self.assertEqual(tunnel.method, "CONNECT")
            self.assertEqual(tunnel.host, "127.0.0.1")
            self.assertEqual(tunnel.port, upstream.port)
            self.assertEqual(tunnel.url, f"127.0.0.1:{upstream.port}")
            self.assertFalse(tunnel.mitm)
            self.assertIsNone(tunnel.error)
            self.assertGreater(tunnel.bytes_client_to_server, 0)
            self.assertGreater(tunnel.bytes_server_to_client, 0)
            self.assertEqual(proxy.flows(kind="http"), [])
            self.assertEqual(proxy.flows(kind="tunnel")[0].id, tunnel.id)

    def test_ca_persists_across_restart_and_cli_can_show_it(self) -> None:
        with Proxy(home=self.home, port=0, control_port=0, https=True, upstream_verify=False) as first:
            info1 = first.client.status()["https"]
            self.assertIsNotNone(info1["ca_fingerprint_sha256"])
        with Proxy(home=self.home, port=0, control_port=0, https=True, upstream_verify=False) as second:
            info2 = second.client.status()["https"]
            self.assertEqual(info2["ca_cert"], info1["ca_cert"])
            self.assertEqual(info2["ca_fingerprint_sha256"], info1["ca_fingerprint_sha256"])
        result = run_cli("--home", str(self.home), "--json", "ca", "show")
        self.assertEqual(result.returncode, 0, result.stderr)
        import json

        payload = json.loads(result.stdout)
        self.assertTrue(payload["exists"])
        self.assertEqual(payload["fingerprint_sha256"], info1["ca_fingerprint_sha256"])

    def test_mitm_tls_client_without_ca_trust_fails_cleanly(self) -> None:
        with LocalHttpServer(tls=True, cert_dir=self.tmp / "upstream") as upstream, Proxy(
            home=self.home,
            port=0,
            control_port=0,
            https=True,
            upstream_verify=False,
            timeout=2.0,
        ) as proxy:
            with self.assertRaises((ssl.SSLError, ConnectionError, OSError)):
                https_via_proxy(
                    proxy.url,
                    upstream.host,
                    upstream.port,
                    path="/json",
                    context=ssl.create_default_context(),
                    timeout=4.0,
                )
            # A failed client handshake is recorded as a tunnel-level error and
            # must not prevent a properly trusting client from succeeding.
            failed = proxy.wait_for(lambda f: f.kind == "tunnel" and f.error is not None, timeout=4.0)
            self.assertIn("client TLS handshake failed", failed.error)
            ca_cert = proxy.client.status()["https"]["ca_cert"]
            ok = https_via_proxy(
                proxy.url,
                upstream.host,
                upstream.port,
                path="/json?value=recovered",
                context=ssl.create_default_context(cafile=ca_cert),
            )
            self.assertEqual(ok.status, 200)
            self.assertEqual(ok.json["value"], "recovered")
            self.assertEqual(len(proxy.flows(kind="http")), 1)


if __name__ == "__main__":
    unittest.main()
