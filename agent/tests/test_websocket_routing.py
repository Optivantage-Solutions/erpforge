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


def run_entrypoint(tmp_path, conf_text, env_workers=None, command=None):
    conf = tmp_path / "odoo.conf"
    if conf_text is not None:
        conf.write_text(conf_text)
    routing = tmp_path / "workers"
    output = tmp_path / "args"
    fake = tmp_path / "fake-odoo"
    fake.write_text('#!/usr/bin/env bash\nprintf "%s\\n" "$@" > "$FAKE_ARGS"\n')
    fake.chmod(0o755)
    # Run a copy with isolated data directories.
    script = tmp_path / "entrypoint.sh"
    source = (ROOT / "runtime/docker/entrypoint.sh").read_text()
    script.write_text(source.replace(
        "mkdir -p /var/lib/erp/filestore /var/log/erp /mnt/extra-addons", ":"
    ))
    env = dict(os.environ, ODOO_RC=str(conf), ODOO_BIN=str(fake),
               ERP_ROUTING_FILE=str(routing), FAKE_ARGS=str(output))
    for key in ("HOST", "USER", "PASSWORD", "PORT", "POSTGRES_DB", "ODOO_WORKERS", "ERP_SYNC_WORKERS"):
        env.pop(key, None)
    if env_workers is not None:
        env["ODOO_WORKERS"] = env_workers
    result = subprocess.run(
        ["bash", str(script), *(command or ["odoo"])],
        env=env, capture_output=True, text=True, timeout=10,
    )
    caddy_compose = yaml.safe_load((ROOT / "runtime/docker/docker-compose.yml").read_text())
    caddy_script = caddy_compose["services"]["caddy"]["entrypoint"][2].replace("$$", "$")
    bin_dir = tmp_path / "caddy-bin"
    bin_dir.mkdir(exist_ok=True)
    caddy = bin_dir / "caddy"
    caddy.write_text('#!/usr/bin/env bash\nprintf "%s\\n" "$ODOO_WORKERS"\n')
    caddy.chmod(0o755)
    caddy_result = subprocess.run(
        ["/bin/sh", "-ec", caddy_script.replace("/run/erpforge/workers", str(routing))],
        env=dict(os.environ, PATH=str(bin_dir) + os.pathsep + os.environ["PATH"]),
        capture_output=True, text=True, timeout=10,
    )
    return result, conf, output, caddy_result


@pytest.mark.parametrize(
    "initial, requested, expected",
    [
        ("[options]\nworkers = 2\nproxy_mode = True\n", None, "2"),
        ("[options]\nproxy_mode = True\n", None, "0"),
        ("[options]\nworkers = 2\n", "0", "0"),
        ("[options]\nworkers = 0\n", "3", "3"),
        ("[options]\nworkers = 2\n[other]\nkey = value\n", "4", "4"),
    ],
)
def test_single_host_preserves_or_changes_workers_for_odoo_and_caddy(
    tmp_path, initial, requested, expected
):
    result, conf, output, caddy = run_entrypoint(tmp_path, initial, requested)
    assert result.returncode == 0, result.stderr
    assert conf.read_text().count("workers =") == 1
    assert f"workers = {expected}\n" in conf.read_text()
    assert f"--workers={expected}\n" in output.read_text()
    assert caddy.returncode == 0, caddy.stderr
    assert caddy.stdout.strip() == expected


def test_single_host_rejects_conflicting_worker_settings(tmp_path):
    result, _, output, caddy = run_entrypoint(
        tmp_path, "[options]\nworkers = 2\n", "0", ["odoo", "--workers=2"]
    )
    assert result.returncode != 0
    assert not output.exists()
    assert caddy.returncode != 0


def test_single_host_compose_uses_existing_configuration():
    compose = yaml.safe_load((ROOT / "runtime/docker/docker-compose.yml").read_text())
    erp = compose["services"]["erp"]
    caddy = compose["services"]["caddy"]
    assert erp["command"] == ["odoo"]
    assert erp["environment"]["ODOO_WORKERS"] == "${ODOO_WORKERS:-}"
    assert "erp_routing:/run/erpforge" in erp["volumes"]
    assert "erp_routing:/run/erpforge:ro" in caddy["volumes"]
