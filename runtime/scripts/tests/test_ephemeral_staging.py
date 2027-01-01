# SPDX-License-Identifier: Apache-2.0
"""Tests for runtime/scripts/ephemeral-staging.sh (guards, network/firewall ordering, DB role isolation, mocked up/down)."""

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


def _setup_mock_env(
    tmp_path: Path,
    *,
    fail_step: str = "",
    sticky_db: bool = False,
    sticky_container: bool = False,
    leaked_db: str = "",
):
    """Create fake docker, iptables, chown, and prod/staging dirs for isolated tests."""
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

    resolv_conf = tmp_path / "resolv.conf"
    resolv_conf.write_text("nameserver 10.60.0.2\nnameserver 127.0.0.53\n", encoding="utf-8")

    _write_exec(
        bin_dir / "docker",
        f"""#!/usr/bin/env bash
set -euo pipefail
STATE="{state_dir}"
FAIL_STEP="{fail_step}"
STICKY_DB="{1 if sticky_db else 0}"
STICKY_CONTAINER="{1 if sticky_container else 0}"
LEAKED_DB="{leaked_db}"
echo "docker $*" >> "$STATE/events.log"
cmd="$1"; shift || true
case "$cmd" in
  network)
    sub="$1"; shift || true
    case "$sub" in
      inspect)
        [[ -f "$STATE/net_exists" ]] && exit 0 || exit 1
        ;;
      create)
        touch "$STATE/net_exists"
        echo "mock-net-id"
        exit 0
        ;;
      rm)
        rm -f "$STATE/net_exists"
        exit 0
        ;;
    esac
    ;;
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
      if [[ "$sql" == *"has_database_privilege"* ]]; then
        [[ -n "$LEAKED_DB" ]] && echo "$LEAKED_DB"
        echo "$sql" >> "$STATE/sql.log"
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
        rm -f "$STATE/role_exists"
        echo "$sql" >> "$STATE/sql.log"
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
    if [[ "$*" == *"upgrade"* ]]; then
      [[ -f "$STATE/upgrade_container_exists" ]] && echo "ok" && exit 0
      exit 1
    fi
    if [[ ! -f "$STATE/container_exists" ]]; then
      exit 1
    fi
    if [[ "$*" == *"Health.Status"* ]]; then
      echo "healthy"
    elif [[ "$*" == *"State.Running"* ]]; then
      echo "true"
    else
      echo "ok"
    fi
    exit 0
    ;;
  rm)
    if [[ "$*" == *"upgrade"* ]]; then
      rm -f "$STATE/upgrade_container_exists"
      exit 0
    fi
    [[ "$STICKY_CONTAINER" == "1" ]] || rm -f "$STATE/container_exists"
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
echo "iptables $*" >> "$STATE/events.log"
echo "$*" >> "$STATE/iptables.log"
if [[ "$1" == "-S" ]]; then
  if [[ "$2" == "DOCKER-USER" && -f "$STATE/fw_egress_active" ]]; then
    echo "-A DOCKER-USER -s 172.30.240.0/24 -j ERPFORGE_STG_EGRESS"
  fi
  if [[ "$2" == "INPUT" && -f "$STATE/fw_input_active" ]]; then
    echo "-A INPUT -s 172.30.240.0/24 -j ERPFORGE_STG_INPUT"
  fi
  exit 0
fi
if [[ "$1" == "-I" && "$2" == "DOCKER-USER" ]]; then
  touch "$STATE/fw_egress_active"
fi
if [[ "$1" == "-I" && "$2" == "INPUT" ]]; then
  touch "$STATE/fw_input_active"
fi
if [[ "$1" == "-D" && "$2" == "DOCKER-USER" ]]; then
  rm -f "$STATE/fw_egress_active"
fi
if [[ "$1" == "-D" && "$2" == "INPUT" ]]; then
  rm -f "$STATE/fw_input_active"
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
STAGING_RESOLV_CONF={resolv_conf}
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


def test_staging_root_parent_of_live_dir_is_rejected(tmp_path):
    """Reject STAGING_ROOT that is a parent of PROD_DIR or PROD_FILESTORE_ROOT."""
    env, conf, _, _, prod_dir, _ = _setup_mock_env(tmp_path)
    parent = prod_dir.parent
    conf.write_text(
        conf.read_text(encoding="utf-8")
        + f"STAGING_ROOT={parent}\nSTAGING_WORK_DIR={parent}/ephemeral\nSTAGING_FILESTORE_DIR={parent}/fs\n",
        encoding="utf-8",
    )
    res = subprocess.run(["bash", str(SCRIPT), "down"], check=False, env=env, capture_output=True, text=True)
    assert res.returncode == 2
    assert "parent of any live directory" in res.stderr


def test_missing_extra_neutralize_sql_fails_closed(tmp_path):
    env, conf, _, _, _, _ = _setup_mock_env(tmp_path)
    conf.write_text(
        conf.read_text(encoding="utf-8") + f"STAGING_EXTRA_NEUTRALIZE_SQL={tmp_path}/does-not-exist.sql\n",
        encoding="utf-8",
    )
    res = subprocess.run(["bash", str(SCRIPT), "up"], check=False, env=env, capture_output=True, text=True)
    assert res.returncode == 2
    assert "STAGING_EXTRA_NEUTRALIZE_SQL" in res.stderr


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


def test_mocked_up_creates_ipv6_off_network_and_applies_firewall_before_any_container_starts(tmp_path):
    env, _, state_dir, stg_root, _, _ = _setup_mock_env(tmp_path)

    up = subprocess.run(["bash", str(SCRIPT), "up"], check=False, env=env, capture_output=True, text=True)
    assert up.returncode == 0, up.stdout + up.stderr

    # Dedicated staging DB creds, no prod password or non-whitelisted secret leaked
    stg_conf = (stg_root / "ephemeral" / "config" / "odoo.conf").read_text(encoding="utf-8")
    stg_env = (stg_root / "ephemeral" / "container.env").read_text(encoding="utf-8")
    assert "db_user = acme_staging_ephemeral_user" in stg_conf
    assert "SUPER_SECRET_PROD_PW" not in stg_conf
    assert "SUPER_SECRET_PROD_PW" not in stg_env
    assert "SMARTSHEET_ACCESS_TOKEN" not in stg_env
    assert "CUSTOM_APP_KEY=enc123" in stg_env

    # Ordering check: network create + DOCKER-USER & INPUT firewall rules MUST precede BOTH docker run calls
    events = (state_dir / "events.log").read_text(encoding="utf-8").splitlines()
    net_create_idx = next(i for i, e in enumerate(events) if e.startswith("docker network create"))
    egress_hook_idx = next(i for i, e in enumerate(events) if "iptables -I DOCKER-USER 1 -s 172.30.240.0/24 -j ERPFORGE_STG_EGRESS" in e)
    input_hook_idx = next(i for i, e in enumerate(events) if "iptables -I INPUT 1 -s 172.30.240.0/24 -j ERPFORGE_STG_INPUT" in e)
    run_indices = [i for i, e in enumerate(events) if e.startswith("docker run ")]
    assert len(run_indices) == 2, f"Expected upgrade + main docker run, got {run_indices}"
    assert net_create_idx < egress_hook_idx < run_indices[0]
    assert input_hook_idx < run_indices[0]

    # Dedicated network has IPv6 explicitly off and ICC disabled; both containers use it + intended DNS resolver
    assert "--ipv6=false" in events[net_create_idx]
    assert "enable_icc=false" in events[net_create_idx]
    for idx in run_indices:
        assert "--network erpforge-staging-net" in events[idx]
        assert "--dns 10.60.0.2" in events[idx]

    # Firewall rules: subnet-scoped, IMDS blocked, DNS restricted ONLY to 10.60.0.2 (no blanket port 53), INPUT blocked
    ipt = (state_dir / "iptables.log").read_text(encoding="utf-8")
    assert "169.254.169.254/32 -j DROP" in ipt
    assert "169.254.170.2/32 -j DROP" in ipt
    assert "-d 10.60.0.2/32 -p udp --dport 53 -j ACCEPT" in ipt
    assert "-d 10.60.0.2/32 -p tcp --dport 53 -j ACCEPT" in ipt
    assert "-A ERPFORGE_STG_EGRESS -p udp --dport 53 -j ACCEPT" not in ipt
    assert "-A ERPFORGE_STG_INPUT -j DROP" in ipt
    assert "-I INPUT 1 -i br-ef-stg -j ERPFORGE_STG_INPUT" in ipt

    # SQL checks: PUBLIC CONNECT revoked, has_database_privilege verified, RDS non-superuser GRANT->ALTER OWNER->REVOKE
    sql_log = (state_dir / "sql.log").read_text(encoding="utf-8")
    assert "REVOKE CONNECT, TEMP ON DATABASE" in sql_log
    assert "has_database_privilege('acme_staging_ephemeral_user'" in sql_log
    assert "GRANT %I TO %I', 'acme_staging_ephemeral_user', current_user" in sql_log
    assert "REVOKE %I FROM %I', 'acme_staging_ephemeral_user', current_user" in sql_log

    # Teardown order: remove containers FIRST, THEN remove firewall rules and network
    (state_dir / "events.log").write_text("", encoding="utf-8")
    down = subprocess.run(["bash", str(SCRIPT), "down"], check=False, env=env, capture_output=True, text=True)
    assert down.returncode == 0, down.stdout + down.stderr
    down_events = (state_dir / "events.log").read_text(encoding="utf-8").splitlines()
    rm_container_idx = next(i for i, e in enumerate(down_events) if "docker rm -f erpforge-staging-ephemeral" in e)
    rm_fw_idx = next(i for i, e in enumerate(down_events) if "iptables -D DOCKER-USER" in e or "iptables -F ERPFORGE_STG_EGRESS" in e)
    rm_net_idx = next(i for i, e in enumerate(down_events) if "docker network rm erpforge-staging-net" in e)
    assert rm_container_idx < rm_fw_idx < rm_net_idx

    assert not (stg_root / "ephemeral").exists()
    assert not (stg_root / "filestore" / "acme_staging_ephemeral").exists()
    assert not (state_dir / "db_exists").exists()
    assert not (state_dir / "role_exists").exists()
    assert not (state_dir / "container_exists").exists()
    assert not (state_dir / "fw_egress_active").exists()
    assert not (state_dir / "fw_input_active").exists()
    assert not (state_dir / "net_exists").exists()


def test_teardown_refuses_to_remove_firewall_if_container_persists(tmp_path):
    env, _, state_dir, _, _, _ = _setup_mock_env(tmp_path, sticky_container=True)
    (state_dir / "container_exists").write_text("1", encoding="utf-8")
    (state_dir / "fw_egress_active").write_text("1", encoding="utf-8")
    (state_dir / "fw_input_active").write_text("1", encoding="utf-8")

    down = subprocess.run(["bash", str(SCRIPT), "down"], check=False, env=env, capture_output=True, text=True)
    assert down.returncode != 0
    assert "refusing to remove firewall rules while a staging container still exists" in down.stderr
    assert (state_dir / "fw_egress_active").exists()
    assert (state_dir / "fw_input_active").exists()


def test_up_fails_and_cleans_up_if_staging_role_can_connect_to_non_staging_db(tmp_path):
    env, _, state_dir, stg_root, _, _ = _setup_mock_env(tmp_path, leaked_db="prod_db")
    up = subprocess.run(["bash", str(SCRIPT), "up"], check=False, env=env, capture_output=True, text=True)
    assert up.returncode != 0
    assert "still has CONNECT on non-staging database" in up.stderr
    assert not (stg_root / "ephemeral").exists()
    assert not (state_dir / "db_exists").exists()
    assert not (state_dir / "role_exists").exists()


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
