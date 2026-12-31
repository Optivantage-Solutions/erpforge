# SPDX-License-Identifier: Apache-2.0
"""Tests for runtime/scripts/ephemeral-staging.sh (guards, path attacks, mocked up/down)."""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "ephemeral-staging.sh"


def _write_exec(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _setup_mock_env(tmp_path: Path, *, fail_step: str = "", sticky_db: bool = False):
    """Create fake docker, iptables, aws, and prod/staging dirs for isolated tests."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    state_dir = tmp_path / "state"
    state_dir.mkdir()

    prod_dir = tmp_path / "prod"
    (prod_dir / "addons" / "erpforge_entra_sso").mkdir(parents=True)
    (prod_dir / "odoo.conf").write_text(
        "[options]\ndb_host = 127.0.0.1\ndb_port = 5432\ndb_user = erp_admin\ndb_password = SUPER_SECRET_PROD_PW\ndb_name = prod_db\n",
        encoding="utf-8",
    )
    (prod_dir / ".env").write_text(
        "DB_HOST=127.0.0.1\nDB_PORT=5432\nDB_USER=erp_admin\nDB_PASSWORD=SUPER_SECRET_PROD_PW\n"
        "ERPFORGE_ENTRA_TENANT_ID=tid\nERPFORGE_ENTRA_CLIENT_ID=cid\nERPFORGE_ENTRA_CLIENT_SECRET=csec\n"
        "CUSTOM_APP_KEY=enc123\nSMARTSHEET_ACCESS_TOKEN=should_not_leak\n",
        encoding="utf-8",
    )
    prod_fs = tmp_path / "prod_filestore"
    (prod_fs / "prod_db").mkdir(parents=True)
    (prod_fs / "prod_db" / "sample.bin").write_text("data", encoding="utf-8")

    stg_root = tmp_path / "staging_root"
    stg_root.mkdir()

    _write_exec(
        bin_dir / "docker",
        f"""#!/usr/bin/env bash
set -euo pipefail
STATE="{state_dir}"
FAIL_STEP="{fail_step}"
STICKY_DB="{1 if sticky_db else 0}"
cmd="$1"; shift || true
case "$cmd" in
  exec)
    args="$*"
    if [[ "$args" == *"pg_dump"* ]]; then
      echo "MOCK_DUMP_DATA"
      exit 0
    fi
    if [[ "$args" == *"pg_restore"* ]]; then
      cat >/dev/null
      if [[ "$FAIL_STEP" == "restore" ]]; then
        echo "simulated restore failure" >&2
        exit 1
      fi
      exit 0
    fi
    if [[ "$args" == *"psql"* ]]; then
      sql=$(cat)
      if [[ "$sql" == *"SELECT count(*) FROM pg_database"* ]]; then
        [[ -f "$STATE/db_exists" ]] && echo 1 || echo 0
        exit 0
      fi
      if [[ "$sql" == *"SELECT count(*) FROM pg_roles"* ]]; then
        [[ -f "$STATE/role_exists" ]] && echo 1 || echo 0
        exit 0
      fi
      if [[ "$sql" == *"CREATE ROLE"* ]]; then
        touch "$STATE/role_exists"
        touch "$STATE/db_exists"
        echo "$sql" >> "$STATE/sql.log"
        exit 0
      fi
      if [[ "$sql" == *"DROP DATABASE"* ]]; then
        [[ "$STICKY_DB" == "1" ]] || rm -f "$STATE/db_exists"
        exit 0
      fi
      if [[ "$sql" == *"DROP ROLE"* ]]; then
        rm -f "$STATE/role_exists"
        exit 0
      fi
      echo "$sql" >> "$STATE/sql.log"
      exit 0
    fi
    ;;
  run)
    if [[ " $* " == *" -d "* && "$*" == *"--name"* ]]; then
      touch "$STATE/container_exists"
      echo "mock-cid"
      exit 0
    fi
    if [[ "$FAIL_STEP" == "upgrade" ]]; then
      echo "simulated upgrade failure" >&2
      exit 1
    fi
    exit 0
    ;;
  inspect)
    if [[ ! -f "$STATE/container_exists" ]]; then
      exit 1
    fi
    if [[ "$*" == *"IPAddress"* ]]; then
      echo "172.20.0.99"
    elif [[ "$*" == *"Health.Status"* ]]; then
      echo "healthy"
    elif [[ "$*" == *"State.Running"* ]]; then
      echo "true"
    else
      echo "ok"
    fi
    exit 0
    ;;
  rm)
    rm -f "$STATE/container_exists"
    exit 0
    ;;
esac
exit 0
""",
    )

    _write_exec(
        bin_dir / "iptables",
        f"""#!/usr/bin/env bash
STATE="{state_dir}"
echo "$*" >> "$STATE/iptables.log"
if [[ "$1" == "-S" ]]; then
  [[ -f "$STATE/fw_active" ]] && echo "-A DOCKER-USER -s 172.20.0.99/32 -j ERPFORGE_STG_EGRESS"
  exit 0
fi
if [[ "$1" == "-I" ]]; then
  touch "$STATE/fw_active"
fi
if [[ "$1" == "-D" || "$1" == "-X" ]]; then
  rm -f "$STATE/fw_active"
fi
exit 0
""",
    )

    _write_exec(bin_dir / "chown", "#!/usr/bin/env bash\nexit 0\n")

    conf = tmp_path / "staging.env"
    conf.write_text(
        f"""PROD_DIR={prod_dir}
PROD_FILESTORE_ROOT={prod_fs}
PROD_CONTAINER=erpforge-erp-1
PROD_DB=prod_db
STAGING_DOMAIN=staging.example.com
STAGING_DB=acme_staging_ephemeral
STAGING_CONTAINER=erpforge-staging-ephemeral
STAGING_ROOT={stg_root}
STAGING_WORK_DIR={stg_root}/ephemeral
STAGING_FILESTORE_DIR={stg_root}/filestore/acme_staging_ephemeral
STAGING_PASSTHROUGH_ENV_KEYS=CUSTOM_APP_KEY
STAGING_ALLOWED_EGRESS_HOSTS=127.0.0.1
STAGING_LOCK_FILE={tmp_path}/staging.lock
""",
        encoding="utf-8",
    )
    env = dict(os.environ)
    env["PATH"] = f"{bin_dir}:{env['PATH']}"
    env["ERPFORGE_STAGING_CONF"] = str(conf)
    return env, conf, state_dir, stg_root, prod_dir, prod_fs


def test_script_has_no_hardcoded_homecare_or_client_settings():
    text = SCRIPT.read_text(encoding="utf-8").lower()
    for forbidden in ("homecare", "thrive"):
        assert forbidden not in text, f"Found {forbidden!r} hardcoded in generic script"


@pytest.mark.parametrize(
    "override",
    [
        "STAGING_DB=../prod_db",
        "STAGING_DB=prod_db",
        "STAGING_DB=random_db_without_keyword",
        "STAGING_DB_ROLE=erp_admin",
        "STAGING_CONTAINER=erpforge-erp-1",
        "STAGING_WORK_DIR=/opt/erpforge",
    ],
)
def test_path_and_name_attacks_are_rejected(tmp_path, override):
    env, conf, _, _, _, _ = _setup_mock_env(tmp_path)
    conf.write_text(conf.read_text(encoding="utf-8") + override + "\n", encoding="utf-8")
    res = subprocess.run(["bash", str(SCRIPT), "down"], check=False, env=env, capture_output=True, text=True)
    assert res.returncode == 2
    assert "STOP:" in res.stderr


def test_filestore_inside_live_filestore_is_rejected(tmp_path):
    env, conf, _, _, _, prod_fs = _setup_mock_env(tmp_path)
    conf.write_text(
        conf.read_text(encoding="utf-8") + f"STAGING_FILESTORE_DIR={prod_fs}/acme_staging_ephemeral\n",
        encoding="utf-8",
    )
    res = subprocess.run(["bash", str(SCRIPT), "down"], check=False, env=env, capture_output=True, text=True)
    assert res.returncode == 2
    assert "STOP:" in res.stderr


def test_symlink_escape_is_rejected(tmp_path):
    env, conf, _, stg_root, prod_dir, _ = _setup_mock_env(tmp_path)
    link = stg_root / "escape"
    link.symlink_to(prod_dir)
    conf.write_text(conf.read_text(encoding="utf-8") + f"STAGING_WORK_DIR={link}\n", encoding="utf-8")
    res = subprocess.run(["bash", str(SCRIPT), "down"], check=False, env=env, capture_output=True, text=True)
    assert res.returncode == 2
    assert "STOP:" in res.stderr
    assert prod_dir.exists()


def test_mocked_up_and_down_isolate_creds_firewall_and_clean_up(tmp_path):
    env, _, state_dir, stg_root, _, _ = _setup_mock_env(tmp_path)

    up = subprocess.run(["bash", str(SCRIPT), "up"], check=False, env=env, capture_output=True, text=True)
    assert up.returncode == 0, up.stdout + up.stderr

    stg_conf = (stg_root / "ephemeral" / "config" / "odoo.conf").read_text(encoding="utf-8")
    stg_env = (stg_root / "ephemeral" / "container.env").read_text(encoding="utf-8")
    assert "db_user = acme_staging_ephemeral_user" in stg_conf
    assert "SUPER_SECRET_PROD_PW" not in stg_conf
    assert "SUPER_SECRET_PROD_PW" not in stg_env
    assert "SMARTSHEET_ACCESS_TOKEN" not in stg_env
    assert "CUSTOM_APP_KEY=enc123" in stg_env

    ipt = (state_dir / "iptables.log").read_text(encoding="utf-8")
    assert "169.254.169.254/32 -j DROP" in ipt
    assert "-I DOCKER-USER 1 -s 172.20.0.99/32 -j ERPFORGE_STG_EGRESS" in ipt

    down = subprocess.run(["bash", str(SCRIPT), "down"], check=False, env=env, capture_output=True, text=True)
    assert down.returncode == 0, down.stdout + down.stderr
    assert not (stg_root / "ephemeral").exists()
    assert not (stg_root / "filestore" / "acme_staging_ephemeral").exists()
    assert not (state_dir / "db_exists").exists()
    assert not (state_dir / "role_exists").exists()
    assert not (state_dir / "container_exists").exists()
    assert not (state_dir / "fw_active").exists()


def test_failed_up_automatically_cleans_up_unneutralized_artifacts(tmp_path):
    env, _, state_dir, stg_root, _, _ = _setup_mock_env(tmp_path, fail_step="restore")
    up = subprocess.run(["bash", str(SCRIPT), "up"], check=False, env=env, capture_output=True, text=True)
    assert up.returncode != 0
    assert not (stg_root / "ephemeral").exists()
    assert not (stg_root / "filestore" / "acme_staging_ephemeral").exists()
    assert not (state_dir / "db_exists").exists()
    assert not (state_dir / "role_exists").exists()


def test_teardown_fails_when_database_still_exists(tmp_path):
    env, _, state_dir, _, _, _ = _setup_mock_env(tmp_path, sticky_db=True)
    (state_dir / "db_exists").write_text("1", encoding="utf-8")
    down = subprocess.run(["bash", str(SCRIPT), "down"], check=False, env=env, capture_output=True, text=True)
    assert down.returncode != 0
    assert "teardown incomplete" in down.stderr
