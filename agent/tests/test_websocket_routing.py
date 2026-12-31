# SPDX-License-Identifier: Apache-2.0
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
BOOTSTRAP = ROOT / "runtime" / "scripts" / "bootstrap-host.sh"


def run_bootstrap(tmp_path, args=(), existing=None):
    """Run the real bootstrap with local fake aws, chown and docker commands."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    fake = {
        "aws": """#!/usr/bin/env bash
echo '{"host":"db.example.invalid","port":"5432","username":"erp","password":"test-only","dbname":"erp"}'
""",
        "chown": "#!/usr/bin/env bash\nexit 0\n",
        "docker": "#!/usr/bin/env bash\nexit 0\n",
    }
    for name, content in fake.items():
        path = bin_dir / name
        path.write_text(content)
        path.chmod(0o755)
    source = tmp_path / "source"
    source.mkdir(exist_ok=True)
    (source / "docker-compose.aws.yml").write_text("services: {}\n")
    erp = tmp_path / "erp"
    erp.mkdir(exist_ok=True)
    if existing is not None:
        (erp / "odoo.conf").write_text("[options]\n" + existing)
    env = dict(os.environ, PATH=str(bin_dir) + os.pathsep + os.environ["PATH"],
               ERP_ROOT=str(erp), IMAGE_URI="example.com/erp:test")
    env.pop("ODOO_WORKERS", None)
    env.pop("DRY_RUN", None)
    # Use an isolated copy so the test never writes to the system log directory.
    scripts = tmp_path / "scripts"
    (scripts / "lib").mkdir(parents=True, exist_ok=True)
    (scripts / "lib" / "common.sh").write_text(
        (BOOTSTRAP.parent / "lib" / "common.sh").read_text()
    )
    script = scripts / BOOTSTRAP.name
    content, count = re.subn(
        r'^LOG_DIR=.*$', f'LOG_DIR="{tmp_path / "logs"}"',
        BOOTSTRAP.read_text(), flags=re.MULTILINE,
    )
    assert count == 1
    script.write_text(content)
    result = subprocess.run(
        ["bash", str(script), "--db-secret-arn", "test", "--domain", "app.example.com",
         "--runtime-src", str(source), *args],
        env=env, capture_output=True, text=True, timeout=30,
    )
    return result, erp


@pytest.mark.parametrize(
    "args, existing, workers, port",
    [
        ([], None, 0, "8069"),
        (["--workers", "0"], None, 0, "8069"),
        (["--workers", "2"], None, 2, "8072"),
        ([], "workers = 3\n", 3, "8072"),
        ([], "proxy_mode = True\n", 0, "8069"),
        (["--workers", "0"], "workers = 3\n", 0, "8069"),
    ],
)
def test_bootstrap_routes_websockets_by_workers(tmp_path, args, existing, workers, port):
    result, erp = run_bootstrap(tmp_path, args, existing)
    assert result.returncode == 0, result.stdout + result.stderr
    assert f"workers = {workers}\n" in (erp / "odoo.conf").read_text()
    assert f"ODOO_WORKERS={workers}\n" in (erp / ".env").read_text()
    caddy = (erp / "runtime" / "Caddyfile").read_text()
    for path in ("/websocket*", "/longpolling*"):
        match = re.search(r"handle " + re.escape(path) + r" \{\s*reverse_proxy erp:(\d+)", caddy)
        assert match and match.group(1) == port


@pytest.mark.parametrize("workers", ["-1", "two"])
def test_bootstrap_rejects_invalid_workers(tmp_path, workers):
    result, erp = run_bootstrap(tmp_path, ["--workers", workers])
    assert result.returncode != 0
    assert "workers must be a non-negative integer" in result.stdout + result.stderr
    assert not (erp / "odoo.conf").exists()


def test_single_host_compose_uses_one_worker_setting():
    compose = yaml.safe_load((ROOT / "runtime/docker/docker-compose.yml").read_text())
    setting = "${ODOO_WORKERS:-0}"
    assert compose["services"]["caddy"]["environment"]["ODOO_WORKERS"] == setting
    assert compose["services"]["erp"]["command"] == ["odoo", "--workers=" + setting]
    caddy = (ROOT / "runtime/docker/Caddyfile").read_text()
    for name in ("websocket", "longpolling"):
        assert f"@{name}_gevent {{" in caddy
        assert f"handle @{name}_gevent {{\n\t\treverse_proxy erp:8072" in caddy
        assert f"handle /{name}* {{\n\t\treverse_proxy erp:8069" in caddy
