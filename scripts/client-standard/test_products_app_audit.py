# SPDX-License-Identifier: Apache-2.0
import tempfile
import unittest
from pathlib import Path

import yaml

from client_config import load_config

HERE = Path(__file__).resolve().parent


def audit(modules, config=None):
    source = (HERE / "odoo_audit.py").read_text()
    start = source.index("products_setting = ")
    end = source.index('ldap_state, _ = module_state("auth_ldap")')
    results = {}

    def version_tuple(value):
        return tuple(int(p or 0) for p in value.split("."))

    config = config or {}
    namespace = {
        "text": lambda v: "" if v is None or v is False else str(v).strip(),
        "cfg": lambda path: config.get(path, ""),
        "module_state": lambda name: modules.get(name, ("uninstalled", "")),
        "version_tuple": version_tuple,
        "check": lambda cid, status, detail="": results.__setitem__(cid, status),
    }
    exec(compile(source[start:end], "odoo_audit.py", "exec"), namespace)
    return results


INSTALLED = ("installed", "20.0.1.0.0")


class ProductsAppAuditTest(unittest.TestCase):
    def test_required_with_sales_or_inventory(self):
        for base in ("sale", "sale_management", "stock"):
            with self.subTest(base=base):
                self.assertEqual(audit({base: INSTALLED})["module.erpforge_products_app"], "FAIL")
                self.assertEqual(
                    audit({base: INSTALLED, "erpforge_products_app": INSTALLED})["module.erpforge_products_app"],
                    "PASS",
                )

    def test_showroom_integration(self):
        modules = {"sale": INSTALLED, "erpforge_products_app": INSTALLED, "erpforge_showroom_catalog": INSTALLED}
        self.assertEqual(audit(modules)["module.erpforge_products_app_showroom"], "FAIL")
        modules["erpforge_products_app_showroom"] = INSTALLED
        self.assertEqual(audit(modules)["module.erpforge_products_app_showroom"], "PASS")

    def test_not_applicable_disabled_and_invalid(self):
        key = "module.erpforge_products_app"
        self.assertEqual(audit({})[key], "INFO")
        self.assertEqual(audit({"stock": INSTALLED}, {"standard.products_app": "disabled"})[key], "INFO")
        self.assertEqual(audit({"stock": INSTALLED}, {"standard.products_app": "maybe"})[key], "FAIL")

    def test_config_accepts_opt_out(self):
        config = yaml.safe_load((HERE / "example-client.yaml").read_text())
        config["standard"]["products_app"] = "disabled"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "client.yaml"
            path.write_text(yaml.safe_dump(config))
            self.assertEqual(load_config(path)["standard"]["products_app"], "disabled")
