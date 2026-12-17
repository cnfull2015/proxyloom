from __future__ import annotations

import re
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LINK_RE = re.compile(r"\[[^\]]*\]\(([^)]+)\)")
VERSION_RE = re.compile(r'(?m)^version\s*=\s*"([^"]+)"')


class PackagingAndDocsTests(unittest.TestCase):
    def test_versions_are_consistent(self) -> None:
        from proxyloom import __version__

        version_file = (ROOT / "src" / "proxyloom" / "_version.py").read_text(encoding="utf-8")
        match = re.search(r'__version__\s*=\s*"([^"]+)"', version_file)
        self.assertIsNotNone(match)
        self.assertEqual(__version__, match.group(1))
        match = VERSION_RE.search((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertIsNotNone(match)
        self.assertEqual(match.group(1), __version__)
        node_package = json.loads((ROOT / "sdk" / "nodejs" / "package.json").read_text(encoding="utf-8"))
        self.assertEqual(node_package["version"], __version__)
        self.assertEqual(node_package["name"], "proxyloom")
        changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertIn(f"## [{__version__}]", changelog)
        self.assertTrue((ROOT / "src" / "proxyloom" / "py.typed").is_file())
        self.assertIn('proxyloom = "proxyloom.cli:main"', (ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    def test_markdown_relative_links_resolve(self) -> None:
        markdown_files = [
            ROOT / "README.md",
            ROOT / "README.en.md",
            ROOT / "CONTRIBUTING.md",
            ROOT / "SECURITY.md",
            ROOT / "CHANGELOG.md",
            ROOT / "skills" / "README.md",
            ROOT / "skills" / "proxyloom" / "SKILL.md",
            ROOT / "skills" / "proxyloom" / "references" / "cli.md",
            ROOT / "skills" / "proxyloom" / "references" / "sdk.md",
            ROOT / "skills" / "proxyloom" / "references" / "workflows.md",
            *sorted((ROOT / "docs").glob("*.md")),
            ROOT / "examples" / "README.md",
            ROOT / "sdk" / "nodejs" / "README.md",
        ]
        missing: list[str] = []
        for path in markdown_files:
            self.assertTrue(path.is_file(), path)
            text = path.read_text(encoding="utf-8")
            # Ignore links inside fenced code blocks; only real markdown links matter.
            text = re.sub(r"```.*?```", "", text, flags=re.DOTALL)
            for raw_target in LINK_RE.findall(text):
                target = raw_target.strip().strip("<>").split("#", 1)[0]
                if not target or target.startswith(("http://", "https://", "mailto:")):
                    continue
                target_path = (path.parent / target).resolve() if not target.startswith("/") else Path(target)
                if not target_path.exists():
                    missing.append(f"{path.relative_to(ROOT)} -> {raw_target}")
        self.assertEqual(missing, [])

    def test_skill_frontmatter_and_references(self) -> None:
        skill = ROOT / "skills" / "proxyloom" / "SKILL.md"
        text = skill.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("---\n"))
        frontmatter, _, body = text[4:].partition("\n---\n")
        self.assertIn("name: proxyloom", frontmatter)
        self.assertRegex(frontmatter, r"(?m)^description: .{40,}")
        self.assertGreater(len(body), 500)
        for reference in ("cli.md", "sdk.md", "workflows.md"):
            ref_path = skill.parent / "references" / reference
            self.assertTrue(ref_path.is_file())
            self.assertIn(f"references/{reference}", body)
        self.assertIn("only capture traffic you own", body.lower())

    def test_required_project_files_exist(self) -> None:
        for relative in (
            "LICENSE",
            ".gitignore",
            ".github/workflows/ci.yml",
            "src/proxyloom/__init__.py",
            "src/proxyloom/__main__.py",
            "src/proxyloom/tool_specs.py",
            "src/proxyloom/operations.py",
            "src/proxyloom/session.py",
            "src/proxyloom/service_server.py",
            "src/proxyloom/service_client.py",
            "src/proxyloom/mcp.py",
            "src/proxyloom/workspace.py",
            "tests/helpers.py",
            "examples/quickstart.py",
            "examples/demo_upstream.py",
            "docs/architecture.md",
            "docs/agent-integration.md",
            "docs/https-mitm.md",
            "docs/mcp.md",
            "docs/sunny.md",
            "docs/nodejs.md",
            "src/SunnyNet/LICENSE",
            "src/SunnyNet/PROXYLOOM_VENDOR.md",
            "sdk/nodejs/package.json",
            "sdk/nodejs/index.cjs",
            "sdk/nodejs/index.js",
            "sdk/nodejs/index.d.ts",
            "sdk/nodejs/README.md",
        ):
            self.assertTrue((ROOT / relative).is_file(), relative)


if __name__ == "__main__":
    unittest.main()
