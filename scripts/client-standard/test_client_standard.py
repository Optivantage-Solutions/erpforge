#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Offline tests for the client standard scripts. No database and no network."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from client_config import ConfigError, load_config  # noqa: E402

EXAMPLE = HERE / "example-client.yaml"
TOOL = HERE / "client_standard.py"


class ConfigTests(unittest.TestCase):
    def write(self, text):
        tmp = tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False)
        tmp.write(text)
        tmp.close()
        return tmp.name

    def test_example_loads_with_defaults(self):
        cfg = load_config(EXAMPLE)
        self.assertEqual(cfg["company"]["timezone"], "America/New_York")
        self.assertEqual(cfg["company"]["currency"], "USD")
        self.assertEqual(cfg["company"]["date_format"], "%m/%d/%Y")
        self.assertNotEqual(cfg["company"]["display_name"], cfg["company"]["legal_name"])

    def test_secret_keys_are_rejected(self):
        text = EXAMPLE.read_text() + "\nentra:\n  client_secret: nope\n"
        with self.assertRaises(ConfigError):
            load_config(self.write(text))

    def test_unknown_key_is_rejected(self):
        text = EXAMPLE.read_text().replace("company:\n", "company:\n  nickname: x\n", 1)
        with self.assertRaises(ConfigError):
            load_config(self.write(text))

    def test_missing_required_key_is_rejected(self):
        text = EXAMPLE.read_text().replace("legal_name: Example Client LLC", 'legal_name: ""')
        with self.assertRaises(ConfigError):
            load_config(self.write(text))


class BuildTests(unittest.TestCase):
    def run_tool(self, *args):
        return subprocess.run([sys.executable, str(TOOL), *args], capture_output=True, text=True)

    def test_seed_dry_run_is_read_only_by_default(self):
        out = self.run_tool("seed", "--config", str(EXAMPLE))
        self.assertEqual(out.returncode, 0, out.stderr)
        compile(out.stdout, "seed", "exec")
        self.assertIn('"apply": false', out.stdout)
        self.assertIn("SET TRANSACTION READ ONLY", out.stdout)

    def test_audit_builds(self):
        out = self.run_tool("audit", "--config", str(EXAMPLE))
        self.assertEqual(out.returncode, 0, out.stderr)
        compile(out.stdout, "audit", "exec")

    def test_commit_needs_apply(self):
        out = self.run_tool("seed", "--config", str(EXAMPLE), "--commit")
        self.assertNotEqual(out.returncode, 0)


if __name__ == "__main__":
    unittest.main()
