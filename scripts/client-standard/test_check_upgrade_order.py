#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
import contextlib
import io
import shutil
import tempfile
import unittest
from pathlib import Path

import check_upgrade_order as guard


class UpgradeOrderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.previous = self.root / "previous"
        self.current = self.root / "current"
        self.module(self.previous, "app_module", "1.0.0")
        self.module(self.previous, "erpforge_entra_sso", "1.4.0")
        shutil.copytree(self.previous, self.current)

    def module(self, root, name, version, content="old"):
        path = root / name
        path.mkdir(parents=True, exist_ok=True)
        (path / "__manifest__.py").write_text(repr({"name": name, "version": version}))
        (path / "models.py").write_text(content)

    def app(self, root=None):
        self.module(root or self.current, "app_module", "1.1.0", "new app")

    def sso(self, root=None):
        self.module(root or self.current, "erpforge_entra_sso", "1.6.2", "new sso")

    def db(self, sso_state="installed"):
        return {
            "app_module": ("20.0.1.0.0", "installed"),
            "erpforge_entra_sso": ("20.0.1.4.0", sso_state),
        }

    def test_blocks_other_module_copied_before_its_step(self):
        self.app()
        self.sso()
        errors, _ = guard.check(self.current, self.previous, self.db(), upgrade=["app_module"])
        self.assertTrue(errors)
        self.assertTrue(all("erpforge_entra_sso" in e for e in errors))

    def test_allows_ordered_steps(self):
        self.app()
        self.assertEqual(guard.check(self.current, self.previous, self.db(), upgrade=["app_module"])[0], [])
        shutil.rmtree(self.previous)
        shutil.copytree(self.current, self.previous)
        self.sso()
        db = {"app_module": ("20.0.1.1.0", "installed"), "erpforge_entra_sso": ("20.0.1.4.0", "installed")}
        self.assertEqual(guard.check(self.current, self.previous, db, upgrade=["erpforge_entra_sso"])[0], [])

    def test_allows_combined_upgrade_and_all(self):
        self.app()
        self.sso()
        for upgrade in (["app_module", "erpforge_entra_sso"], ["all"]):
            self.assertEqual(guard.check(self.current, self.previous, self.db(), upgrade=upgrade)[0], [])

    def test_detects_content_change_without_version_bump(self):
        self.module(self.current, "erpforge_entra_sso", "1.4.0", "changed")
        errors, _ = guard.check(self.current, self.previous, self.db(), upgrade=[])
        self.assertEqual(len(errors), 1)

    def test_database_detects_earlier_mismatch(self):
        self.sso(self.previous)
        self.sso()
        errors, _ = guard.check(self.current, database=self.db())
        self.assertEqual(len(errors), 1)
        self.assertIn("1.6.2", errors[0])

    def test_ignores_uninstalled_modules_and_bytecode(self):
        self.sso()
        self.assertEqual(guard.check(self.current, self.previous, self.db("uninstalled"))[0], [])
        cache = self.current / "app_module" / "__pycache__"
        cache.mkdir()
        (cache / "models.pyc").write_bytes(b"cache")
        shutil.copy2(self.previous / "erpforge_entra_sso" / "__manifest__.py",
                     self.current / "erpforge_entra_sso" / "__manifest__.py")
        shutil.copy2(self.previous / "erpforge_entra_sso" / "models.py",
                     self.current / "erpforge_entra_sso" / "models.py")
        self.assertEqual(guard.check(self.current, self.previous)[0], [])

    def test_blocks_removed_installed_module(self):
        shutil.rmtree(self.current / "erpforge_entra_sso")
        errors, _ = guard.check(self.current, self.previous, self.db(), upgrade=["all"])
        self.assertIn("removed", errors[0])

    def test_pending_states(self):
        errors, _ = guard.check(self.current, database=self.db("to upgrade"))
        self.assertTrue(errors)
        self.module(self.current, "new_module", "1.0.0")
        db = self.db()
        db["new_module"] = ("", "to install")
        self.assertTrue(guard.check(self.current, database=db)[0])
        self.assertEqual(guard.check(self.current, database=db, install=["new_module"])[0], [])

    def test_versions(self):
        self.assertTrue(guard.versions_match("1.0", "20.0.1.0"))
        self.assertTrue(guard.versions_match("20.0.1.6.2", "20.0.1.6.2"))
        self.assertFalse(guard.versions_match("1.6.2", "20.0.1.4.0"))
        self.assertFalse(guard.versions_match("19.0.1.6.2", "20.0.1.6.2"))

    def run_cli(self, *args):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return guard.main(list(args))

    def test_exit_codes(self):
        args = ("--previous", str(self.previous), "--current", str(self.current))
        self.assertEqual(self.run_cli(*args), 0)
        self.sso()
        self.assertEqual(self.run_cli(*args), 1)
        self.assertEqual(self.run_cli(*args, "--upgrade", "erpforge_entra_sso"), 0)
        self.assertEqual(self.run_cli("--current", str(self.current)), 2)
        self.assertEqual(self.run_cli("--current", str(self.root / "missing"), "--previous", str(self.previous)), 2)
        bad = self.root / "db.txt"
        bad.write_text("not valid")
        self.assertEqual(self.run_cli("--current", str(self.current), "--database-modules", str(bad)), 2)


if __name__ == "__main__":
    unittest.main()
