#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Offline behavior tests for seeding and the public sign-in check."""

import base64
import contextlib
import copy
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from client_config import load_config  # noqa: E402
from client_standard import build  # noqa: E402

EXAMPLE = HERE / "example-client.yaml"
DEFAULT_AVATAR = (
    b'<?xml version="1.0" encoding="UTF-8" ?><svg height="180" width="180" '
    b'xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink">'
    b'<rect fill="#8481DD" height="180" width="180"/>'
    b'<text fill="#ffffff" font-size="96" text-anchor="middle" x="90" y="125" '
    b'font-family="sans-serif">E</text></svg>'
)


class Record:
    def __init__(self, db, model, **values):
        object.__setattr__(self, "_db", db)
        object.__setattr__(self, "_name", model)
        object.__setattr__(self, "_values", dict(id=1, **values))

    def __getattr__(self, key):
        if key == "_fields":
            return self._values
        try:
            return self._values[key]
        except KeyError:
            raise AttributeError(key) from None

    def __getitem__(self, key):
        if isinstance(key, int):
            return self
        return self._values[key]

    def __bool__(self):
        return bool(self._values)

    def __len__(self):
        return 1 if self._values else 0

    def write(self, values):
        if self._db.fail_write:
            raise RuntimeError("simulated write failure")
        self._db.writes.append((self._name, dict(values)))
        self._values.update(values)
        if self._db.add_mail:
            self._db.mail += 1


class Cursor:
    dbname = "example_prod"

    def __init__(self, db):
        self.db = db
        self.result = None

    def execute(self, sql, params=None):
        if sql.startswith("SET TRANSACTION READ ONLY"):
            self.readonly = True
        elif sql.startswith("SHOW"):
            self.result = ("on" if getattr(self, "readonly", False) else "off",)
        elif "FROM ir_attachment" in sql:
            model, _, field = params if len(params) == 3 else ("res.partner", params[0], "image_1920")
            raw = self.db.image if model == "res.partner" and field == "image_1920" else b""
            if model == "res.company" and field == "logo":
                raw = self.db.logo
            if not raw:
                self.result = None
            elif sql.startswith("SELECT id"):
                self.result = (1, hashlib.sha1(raw).hexdigest())
            else:
                self.result = (len(raw), hashlib.sha1(raw).hexdigest())
        else:
            raise AssertionError(sql)

    def fetchone(self):
        return self.result

    def rollback(self):
        self.db.rollbacks += 1

    def commit(self):
        self.db.commits += 1


class Model:
    def __init__(self, db, name):
        self.db = db
        self.name = name

    def sudo(self):
        return self

    def with_context(self, **kwargs):
        return self

    def search_count(self, domain):
        return self.db.mail

    def browse(self, _id):
        return SimpleNamespace(raw=self.db.image)

    def search(self, domain, **kwargs):
        db = self.db
        if self.name == "res.company":
            return db.company
        if self.name == "res.users":
            return db.users
        if self.name == "hr.employee":
            return []
        if self.name in ("res.country", "res.country.state", "res.currency"):
            code = domain[0][2]
            if self.name == "res.currency":
                return Record(db, self.name, name=code, active=True)
            if code == "ZZ":
                return Empty()
            record = Record(db, self.name, code=code)
            record._values["id"] = 100 + sum(ord(ch) for ch in code)
            return record
        if self.name == "res.lang":
            return Record(db, self.name, date_format="%m/%d/%Y")
        raise AssertionError(self.name)


class Empty(Record):
    def __init__(self):
        object.__setattr__(self, "_values", {})

    def __iter__(self):
        return iter(())


class Users(list):
    @property
    def ids(self):
        return [u.id for u in self]

    def __getitem__(self, key):
        return list.__getitem__(self, key)


class Database:
    context = {}

    def __init__(self, existing=False, active=True):
        self.writes = []
        self.mail = 0
        self.commits = 0
        self.rollbacks = 0
        self.fail_write = False
        self.add_mail = False
        self.image = DEFAULT_AVATAR
        self.logo = b"old logo" if existing else b""
        self.cr = Cursor(self)

        def loc(model, code):
            return Model(self, model).search([("code", "=", code)])

        self.partner = Record(
            self, "company.partner",
            street="Old Street" if existing else False,
            street2=False,
            city="Old City" if existing else False,
            zip="11111" if existing else False,
            state_id=loc("res.country.state", "NJ") if existing else Empty(),
            country_id=loc("res.country", "US"),
            phone=False, email=False, website=False,
        )
        company = Record(
            self, "company", name="Existing LLC" if existing else "My Company",
            partner_id=self.partner, uses_default_logo=not existing,
            logo="old" if existing else False, tz="UTC",
            currency_id=Record(self, "currency", name="USD"),
        )
        self.company = company
        self.user_partner = Record(
            self, "user.partner", name=False, email=False, function=False, tz="UTC"
        )
        self.user_partner._values.update(id=2, name=False)
        self.users = Users([Record(self, "user", active=active, partner_id=self.user_partner)])

    def __call__(self, **kwargs):
        return self

    def __getitem__(self, name):
        return Model(self, name)

    def __contains__(self, name):
        return name in ("mail.mail", "hr.employee")

    def flush_all(self):
        pass


def asset(name, data):
    return {
        "file": name,
        "bytes": len(data),
        "sha1": hashlib.sha1(data).hexdigest(),
        "data": base64.b64encode(data).decode(),
    }


class SeedTests(unittest.TestCase):
    def run_seed(self, db=None, change=None, **options):
        db = db or Database()
        cfg = copy.deepcopy(load_config(EXAMPLE))
        cfg["admin_user"]["title"] = "Example Title"
        cfg["_assets"] = {
            "company.logo": asset("logo.png", b"new company logo"),
            "admin_user.photo": asset("photo.png", b"new user photo"),
        }
        if change:
            change(cfg)
        output = io.StringIO()
        error = None
        scope = {"env": db}
        with contextlib.redirect_stdout(output):
            try:
                exec(compile(build("seed", cfg, options), "odoo_seed.py", "exec"), scope)
            except RuntimeError as exc:
                error = str(exc)
        plan = {(row["area"], row["field"]): row for row in scope.get("PLAN", [])}
        return SimpleNamespace(db=db, plan=plan, error=error, output=output.getvalue())

    def written(self, result):
        return {(name, key) for name, values in result.db.writes for key in values}

    def test_dry_run_writes_nothing(self):
        r = self.run_seed()
        self.assertIsNone(r.error)
        self.assertEqual(r.db.writes, [])
        self.assertEqual(r.db.commits, 0)
        self.assertEqual(r.plan[("admin_user", "title (job position)")]["action"], "FILL")

    def test_errors_abort_before_any_write_or_commit(self):
        r = self.run_seed(
            change=lambda c: c["company"].update(state="ZZ"), apply=True, commit=True
        )
        self.assertIn("ABORT", r.error or "")
        self.assertEqual(r.db.writes, [])
        self.assertEqual(r.db.commits, 0)
        self.assertGreater(r.db.rollbacks, 0)

    def test_mail_change_or_write_failure_rolls_back(self):
        for flag in ("fail_write", "add_mail"):
            with self.subTest(flag=flag):
                db = Database()
                setattr(db, flag, True)
                r = self.run_seed(db, apply=True, commit=True)
                self.assertIn("ABORT", r.error or "")
                self.assertEqual(db.commits, 0)

    def test_archived_user_is_skipped_entirely(self):
        r = self.run_seed(Database(active=False), apply=True, commit=True)
        self.assertIsNone(r.error)
        self.assertEqual([name for name, _ in r.db.writes if name == "user.partner"], [])
        self.assertEqual(r.plan[("admin_user", "user")]["action"], "SKIP")
        self.assertNotIn(("admin_user", "name"), r.plan)

    def test_avatar_detection_uses_image_content(self):
        r = self.run_seed(apply=True)
        self.assertEqual(r.plan[("admin_user", "photo")]["action"], "FILL")
        db = Database()
        db.image = b"tiny custom image"
        r = self.run_seed(db, apply=True)
        self.assertEqual(r.plan[("admin_user", "photo")]["action"], "SKIP")
        self.assertNotIn(("user.partner", "image_1920"), self.written(r))

    def test_existing_values_are_kept_by_default(self):
        r = self.run_seed(Database(existing=True), apply=True)
        self.assertIsNone(r.error)
        written = self.written(r)
        for item in (
            ("company", "name"), ("company", "logo"),
            ("company.partner", "street"), ("company.partner", "street2"),
            ("company.partner", "city"), ("company.partner", "zip"),
        ):
            self.assertNotIn(item, written)
        self.assertEqual(r.db.commits, 0)

    def test_optional_replacements_are_independent(self):
        expected = {
            "legal_name": {("company", "name")},
            "logo": {("company", "logo")},
            "address": {("company.partner", f) for f in ("street", "street2", "city", "zip", "state_id", "country_id")},
        }
        base = self.written(self.run_seed(Database(existing=True), apply=True))
        for option, fields in expected.items():
            with self.subTest(option=option):
                r = self.run_seed(Database(existing=True), apply=True, replace=[option])
                self.assertIsNone(r.error)
                self.assertEqual(self.written(r) - base, fields)

    def test_cli_replacements(self):
        def run(*args):
            return subprocess.run(
                [sys.executable, str(HERE / "client_standard.py"), *args, "--config", str(EXAMPLE)],
                capture_output=True, text=True,
            )
        out = run("seed", "--replace", "logo")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn(json.dumps(["logo"]).replace("'", ""), out.stdout)
        self.assertIn('"apply": false', out.stdout)
        self.assertNotEqual(run("audit", "--replace", "logo").returncode, 0)
        self.assertNotEqual(run("seed", "--replace", "unknown").returncode, 0)


class HostAuditTests(unittest.TestCase):
    def check_page(self, html):
        with tempfile.TemporaryDirectory() as tmp:
            page = Path(tmp) / "page.html"
            page.write_text(html)
            curl = Path(tmp) / "curl"
            curl.write_text(
                "#!/usr/bin/env bash\n"
                'for arg in "$@"; do\n'
                '  if [ "$arg" = "-w" ]; then echo 200; exit 0; fi\n'
                "done\n"
                'cat "$FAKE_PAGE"\n'
            )
            curl.chmod(0o755)
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"], FAKE_PAGE=str(page))
            out = subprocess.run(
                ["bash", str(HERE / "host_audit.sh"), "--domain", "app.example.com"],
                capture_output=True, text=True, env=env,
            )
        rows = [line.split("|") for line in out.stdout.splitlines()]
        return next((row[2:] for row in rows if row[1] == "public.login_microsoft"), None)

    def test_branded_login_link(self):
        for html in (
            '<a href="/auth_entra/login" class="button">Employee Sign In</a>',
            "<a\n class='button'\n href='/auth_entra/login?redirect=%2Fodoo'>Continue</a>",
            '<a href="https://app.example.com/auth_entra/login">Continue</a>',
        ):
            with self.subTest(html=html):
                result = self.check_page(html)
                self.assertEqual(result[0], "PASS")
                self.assertIn("/auth_entra/login", result[1])

    def test_older_login_page(self):
        self.assertEqual(self.check_page("<a href='/web/old'>Sign in with Microsoft</a>")[0], "PASS")

    def test_page_without_microsoft_sign_in(self):
        self.assertEqual(self.check_page('<a href="/auth_entra/login_other">Other</a>')[0], "FAIL")
        self.assertEqual(self.check_page("<p>/auth_entra/login</p>")[0], "FAIL")


class WebsocketAuditTests(unittest.TestCase):
    def run_audit(self, status):
        fake = """#!/usr/bin/env python3
import json, os, sys, time
args = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(json.dumps(args) + "\\n")
if "-D" in args:
    status = os.environ["FAKE_WS_STATUS"]
    if not status:
        sys.exit(7)
    with open(args[args.index("-D") + 1], "w", newline="") as f:
        f.write("HTTP/1.1 " + status + " Test\\r\\nConnection: Upgrade\\r\\n\\r\\n")
    if status == "101":
        time.sleep(20)
elif "-w" in args:
    print("200")
"""
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "args"
            curl = Path(tmp) / "curl"
            curl.write_text(fake)
            curl.chmod(0o755)
            env = dict(os.environ, PATH=tmp + os.pathsep + os.environ["PATH"],
                       FAKE_LOG=str(log), FAKE_WS_STATUS=status)
            out = subprocess.run(
                ["bash", str(HERE / "host_audit.sh"), "--domain", "app.example.com"],
                capture_output=True, text=True, env=env, timeout=10,
            )
            calls = [json.loads(line) for line in log.read_text().splitlines()]
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stderr, "")
        row = next((line for line in out.stdout.splitlines()
                    if line.startswith("CHECK|public.websocket|")), None)
        return row, next(call for call in calls if "-D" in call)

    def test_websocket_upgrade_passes(self):
        row, args = self.run_audit("101")
        self.assertEqual(row, "CHECK|public.websocket|PASS|websocket upgrade returned 101")
        for expected in ("--http1.1", "Connection: Upgrade", "Upgrade: websocket",
                         "Sec-WebSocket-Version: 13", "Origin: https://app.example.com",
                         "https://app.example.com/websocket"):
            self.assertIn(expected, args)

    def test_websocket_failure(self):
        for status in ("200", "302", "400", "502"):
            with self.subTest(status=status):
                row, _ = self.run_audit(status)
                self.assertIsNotNone(row)
                self.assertIn("|FAIL|", row)
                self.assertIn(f"returned {status},", row)

    def test_websocket_unreachable(self):
        row, _ = self.run_audit("")
        self.assertIsNotNone(row)
        self.assertIn("|FAIL|", row)
        self.assertIn("no response", row)


class WebsocketRoutingAuditTests(unittest.TestCase):
    def audit(self, conf_text, caddy_text, extra=None, setup=None):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            conf = tmp / "odoo.conf"
            caddy = tmp / "site.caddy"
            conf.write_text("[options]\ndb_name = example_prod\n" + conf_text)
            caddy.write_text(caddy_text)
            curl = tmp / "curl"
            curl.write_text("#!/usr/bin/env bash\nexit 7\n")
            curl.chmod(0o755)
            env = dict(os.environ, PATH=str(tmp) + os.pathsep + os.environ["PATH"])
            arguments = ["--conf", str(conf)]
            if setup is not None:
                arguments = setup(tmp, arguments)
            out = subprocess.run(
                ["bash", str(HERE / "host_audit.sh"), "--domain", "app.example.com",
                 "--database", "example_prod", *arguments, "--caddy", str(caddy), *(extra or [])],
                capture_output=True, text=True, env=env, timeout=10,
            )
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stderr, "")
        return {line.split("|", 2)[1]: line.split("|", 2)[2]
                for line in out.stdout.splitlines() if line.startswith("CHECK|")}

    @staticmethod
    def site(ws, lp=None, domain="app.example.com"):
        lp = ws if lp is None else lp
        return (
            f"{domain} {{\n"
            "  @db path /web/database /web/database/*\n"
            "  handle @db {\n    respond 404\n  }\n"
            f"  handle /websocket* {{\n    reverse_proxy erp:{ws}\n  }}\n"
            f"  handle /longpolling* {{\n    reverse_proxy erp:{lp}\n  }}\n"
            "  handle {\n    reverse_proxy erp:8069\n  }\n"
            "}\n"
        )

    def test_matching_routes_pass(self):
        for conf, port in (
            ("", 8069), ("workers = 0\n", 8069), ("workers =\n", 8069),
            ("workers = 1\n", 8072), ("workers = 2\n", 8072),
            ("workers = 2\ngevent_port = 9000\n", 9000),
            ("workers = 0\nhttp_port = 9001\n", 9001),
        ):
            with self.subTest(conf=conf):
                row = self.audit(conf, self.site(port))["caddy.websocket_routing"]
                self.assertTrue(row.startswith("PASS|"), row)

    def test_mismatches_fail_with_hint(self):
        for conf, ws, lp, expected in (
            ("", 8072, 8072, 8069),
            ("workers = 0\n", 8072, 8072, 8069),
            ("workers = 2\n", 8069, 8069, 8072),
            ("workers = 2\n", 8072, 8069, 8072),
            ("workers = 0\n", 8069, 8072, 8069),
        ):
            with self.subTest(conf=conf, ws=ws, lp=lp):
                rows = self.audit(conf, self.site(ws, lp))
                row = rows["caddy.websocket_routing"]
                self.assertTrue(row.startswith("FAIL|websocket routing mismatch:"), row)
                self.assertIn(f"must go to port {expected}", row)
                self.assertIn("Fix the Caddy route", row)
                self.assertTrue(rows["public.websocket"].startswith("FAIL|"))
                self.assertIn(f"must go to port {expected}", rows["public.websocket"])

    def test_fallback_and_other_sites(self):
        other = self.site(8072, domain="other.example.com")
        fallback = "app.example.com {\n  handle {\n    reverse_proxy erp:8069\n  }\n}\n"
        rows = self.audit("workers = 0\n", other + fallback)
        self.assertTrue(rows["caddy.websocket_routing"].startswith("PASS|"), rows)
        rows = self.audit("workers = 2\n", fallback)
        self.assertTrue(rows["caddy.websocket_routing"].startswith("FAIL|"), rows)

    def test_single_host_template(self):
        template = (HERE.parents[1] / "runtime" / "docker" / "Caddyfile").read_text()
        for workers in ("0", "2"):
            with self.subTest(workers=workers):
                row = self.audit(f"workers = {workers}\n", template)["caddy.websocket_routing"]
                self.assertTrue(row.startswith("PASS|"), row)

    def test_invalid_workers_fail(self):
        row = self.audit("workers = two\n", self.site(8069))["caddy.websocket_routing"]
        self.assertTrue(row.startswith("FAIL|invalid workers"), row)


    def runtime_audit(self, conf, port, command=None, compose=None,
                      env_workers="", caddy_workers=None, omit_conf=False, fail_docker=False):
        def setup(tmp, arguments):
            if compose is not None:
                path = tmp / "docker-compose.yml"
                path.write_text(json.dumps({"services": {"erp-demo": {"command": compose}}}))
                arguments.append("--compose")
                arguments.append(str(path))
            if command is not None:
                docker = tmp / "docker"
                docker.write_text(
                    "#!" + sys.executable + "\n"
                    + "import json, os, sys\n"
                    + "data = json.load(open(" + repr(str(tmp / "docker.json")) + "))\n"
                    + "a = sys.argv[1:]\n"
                    + "if data['fail']:\n    sys.exit(1)\n"
                    + "if a[:2] == ['container', 'inspect']:\n"
                    + "    fmt = a[3]\n"
                    + "    if '.Config.Env' in fmt:\n"
                    + "        if data['env'] != '': print(data['env'])\n"
                    + "    elif fmt == '{{.Id}}': print('id')\n"
                    + "    else:\n"
                    + "        for arg in data['command']: print(arg)\n"
                    + "elif a[0] == 'exec' and a[1] == 'caddy':\n"
                    + "    value = 'ODOO_WORKERS=' + data['caddy'] + chr(0) + 'DB_PASSWORD=secret-test' + chr(0)\n"
                    + "    sys.stdout.write(value)\n"
                    + "elif a[0] == 'exec':\n"
                    + "    sys.stdout.write(data['conf'])\n"
                    + "else:\n    sys.exit(1)\n"
                )
                docker.chmod(0o755)
                (tmp / "docker.json").write_text(json.dumps({
                    "command": command, "env": env_workers,
                    "caddy": "" if caddy_workers is None else str(caddy_workers),
                    "conf": "[options]\n" + conf, "fail": fail_docker,
                }))
                if omit_conf:
                    arguments = []
                arguments.extend(["--container", "erp"])
                if caddy_workers is not None:
                    arguments.extend(["--caddy-container", "caddy"])
            return arguments
        return self.audit(conf, self.site(port), setup=setup)

    def test_command_line_workers_override_absent_config(self):
        for mode in ("command", "compose"):
            with self.subTest(mode=mode):
                kwargs = {mode: ["odoo", "--workers=2"]}
                rows = self.runtime_audit("", 8072, **kwargs)
                self.assertTrue(rows["runtime.workers"].startswith("PASS|"), rows)
                self.assertTrue(rows["caddy.websocket_routing"].startswith("PASS|"), rows)

    def test_runtime_disagreement_fails(self):
        for kwargs in (
            {"command": ["odoo", "--workers", "2"]},
            {"compose": ["odoo", "--workers=2"]},
            {"command": ["odoo"], "env_workers": "2"},
        ):
            with self.subTest(kwargs=kwargs):
                rows = self.runtime_audit("workers = 0\n", 8069, **kwargs)
                self.assertTrue(rows["runtime.workers"].startswith("FAIL|workers disagreement:"), rows)
                self.assertTrue(rows["caddy.websocket_routing"].startswith("FAIL|"), rows)

    def test_matching_runtime_and_container_config(self):
        rows = self.runtime_audit(
            "workers = 2\n", 8072, command=["odoo", "--workers=2"],
            caddy_workers=2, omit_conf=True,
        )
        self.assertTrue(rows["runtime.workers"].startswith("PASS|"), rows)
        self.assertTrue(rows["runtime.caddy_workers"].startswith("PASS|"), rows)
        self.assertTrue(rows["caddy.websocket_routing"].startswith("PASS|"), rows)
        self.assertNotIn("secret-test", str(rows))

    def test_stale_caddy_workers_fail(self):
        rows = self.runtime_audit(
            "workers = 2\n", 8072, command=["odoo"], caddy_workers=0
        )
        self.assertTrue(rows["runtime.caddy_workers"].startswith("FAIL|"), rows)

    def test_unavailable_runtime_fails(self):
        rows = self.runtime_audit("", 8069, command=["odoo"], fail_docker=True)
        self.assertTrue(rows["runtime.workers"].startswith("FAIL|"), rows)
        self.assertTrue(rows["caddy.websocket_routing"].startswith("FAIL|"), rows)


if __name__ == "__main__":
    unittest.main()
