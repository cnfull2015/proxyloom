"""Integration test for the zero-dependency Node.js SDK against a live service."""

from __future__ import annotations

import os
import shutil
import subprocess
import unittest
from pathlib import Path

from tests.helpers import LocalHttpServer, LoomTestCase, run_cli
from proxyloom.sunny_backend import sunny_sdk_status

ROOT = Path(__file__).resolve().parents[1]
NODE_SCRIPT = ROOT / "sdk" / "nodejs" / "test" / "workspace.test.mjs"


def _node_binary() -> str | None:
    candidate = os.environ.get("PROXYLOOM_NODE") or shutil.which("node")
    if not candidate:
        return None
    if not Path(candidate).is_file():
        return None
    try:
        result = subprocess.run([candidate, "--version"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    raw_version = result.stdout.strip().lstrip("v").split(".", 1)[0]
    return candidate if raw_version.isdigit() and int(raw_version) >= 18 else None


NODE = _node_binary()


@unittest.skipUnless(NODE, "Node.js 18+ not found (set PROXYLOOM_NODE to its executable)")
class NodeSdkTests(LoomTestCase):
    def test_node_workspace_proxy_flows_sunny_and_exports(self) -> None:
        self.assertTrue((ROOT / "sdk" / "nodejs" / "index.cjs").is_file())
        started = run_cli(
            "--home", str(self.home), "--json", "start",
            "--api-port", "0", "--proxy-port", "0", "--wait", "20", timeout=35,
        )
        self.assertEqual(started.returncode, 0, started.stderr + started.stdout)
        self.addCleanup(lambda: run_cli("--home", str(self.home), "stop", timeout=20))
        with LocalHttpServer() as upstream:
            env = os.environ.copy()
            for name in ("PROXYLOOM_API_URL", "PROXYLOOM_TOKEN", "PROXYLOOM_ENV_FILE"):
                env.pop(name, None)
            env["PROXYLOOM_HOME"] = str(self.home)
            env["PROXYLOOM_TEST_UPSTREAM"] = upstream.url("/echo")
            sunny_available = bool(sunny_sdk_status().get("available"))
            env["PROXYLOOM_EXPECT_SUNNY"] = "1" if sunny_available else "0"
            result = subprocess.run(
                [str(NODE), str(NODE_SCRIPT)],
                cwd=str(ROOT / "sdk" / "nodejs"),
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
            )
        self.assertEqual(result.returncode, 0, result.stdout + "\n" + result.stderr)
        self.assertIn("NODE_SDK_OK", result.stdout)
        if sunny_available:
            self.assertIn("SUNNY_OK", result.stdout)
        else:
            self.assertIn("SUNNY_SKIPPED", result.stdout)


if __name__ == "__main__":
    unittest.main()
