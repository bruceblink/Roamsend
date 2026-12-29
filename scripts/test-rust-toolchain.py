#!/usr/bin/env python3
"""检查当前工作区、CI 和发布入口使用同一固定 Rust 版本。"""

from pathlib import Path
import tomllib
import unittest


ROOT = Path(__file__).resolve().parents[1]


class ToolchainTests(unittest.TestCase):
    def test_workspaces_and_workflows_use_same_version(self):
        def channel(path):
            with (ROOT / path).open("rb") as stream:
                return tomllib.load(stream)["toolchain"]["channel"]

        version = channel("rust-toolchain.toml")
        self.assertRegex(version, r"^\d+\.\d+\.\d+$")
        self.assertEqual(channel("experiments/rune-r0/rust-toolchain.toml"), version)
        workflows = ROOT / ".github/workflows"
        ci = (workflows / "ci.yml").read_text(encoding="utf-8")
        probe = (workflows / "rune-r0-probe.yml").read_text(encoding="utf-8")
        release = (workflows / "release.yml").read_text(encoding="utf-8")
        self.assertIn(f"uses: dtolnay/rust-toolchain@{version}\n", ci)
        self.assertIn(f"rustup toolchain install {version} ", probe)
        self.assertIn(f"RUSTUP_TOOLCHAIN: {version}-${{{{ matrix.rust_target }}}}", release)
        self.assertIn(f"rustup toolchain install {version}-${{{{ matrix.rust_target }}}} ", release)


if __name__ == "__main__":
    unittest.main()
