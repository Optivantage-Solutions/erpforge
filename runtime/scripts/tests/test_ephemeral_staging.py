# SPDX-License-Identifier: Apache-2.0
"""Tests for runtime/scripts/ephemeral-staging.sh (guards, network/firewall ordering, DB role isolation, mocked up/down)."""

from __future__ import annotations

import json
import os
import signal
import stat
import subprocess
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "ephemeral-staging.sh"


DOCKER_MOCK = (SCRIPT.parent / "tests" / "staging_mock_docker.txt").read_text(encoding="utf-8")

IPTABLES_MOCK = (SCRIPT.parent / "tests" / "staging_mock_iptables.txt").read_text(encoding="utf-8")


@pytest.fixture(autouse=True)
def _stop_test_watchdogs(tmp_path):
    yield
    for f in tmp_path.rglob("firewall-watch.pid"):
        try:
            pid = int(f.read_text().strip())
            cmdline = Path(f"/proc/{pid}/cmdline").read_bytes()
            if b"_firewall-watch" in cmdline:
                os.killpg(pid, signal.SIGTERM)
        except (FileNotFoundError, ProcessLookupError, ValueError):
            pass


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
    (bin_dir / "docker").rename(bin_dir / "docker-base")
    for name, body in (("docker", DOCKER_MOCK), ("iptables", IPTABLES_MOCK)):
        _write_exec(bin_dir / name, body.replace("__STATE__", repr(str(state_dir))))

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
    # CONNECT lockdown: Odoo's existence check must not need the server's "postgres" DB
    assert "db_system = acme_staging_ephemeral" in stg_conf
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
    assert "REVOKE CONNECT, TEMP ON DATABASE" not in sql_log
    assert "FROM PUBLIC" in sql_log  # only the new staging database itself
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


def _run(env, *args):
    return subprocess.run(["bash", str(SCRIPT), *args], check=False, env=env, capture_output=True, text=True, timeout=30)


def _fw(state_dir):
    return json.loads((state_dir / "fw.json").read_text())


def _remove_rules(state_dir, chain, text=""):
    fw = _fw(state_dir)
    fw[chain] = [r for r in fw[chain] if text and text not in r]
    (state_dir / "fw.json").write_text(json.dumps(fw))


def test_up_only_checks_permissions_and_refuses_before_changing_anything(tmp_path):
    env, conf, state, root, _, _ = _setup_mock_env(tmp_path)
    (state / "public_connect").touch()
    with conf.open("a") as f:
        f.write("STAGING_REVOKE_PUBLIC_CONNECT=1\n")  # legacy setting must not enable changes
    (state / "container_exists").touch()
    (state / "db_exists").touch()
    res = _run(env, "up")
    assert res.returncode != 0
    assert "lockdown-db --confirm-approved-lockdown" in res.stderr
    events = (state / "events.log").read_text()
    assert "docker rm" not in events
    assert "pg_dump" not in events
    assert (state / "container_exists").exists()
    assert "REVOKE CONNECT" not in (state / "sql.log").read_text()
    assert not (root / "ephemeral").exists()


def test_lockdown_requires_explicit_flag_and_supports_dry_run(tmp_path):
    env, _, state, _, _, _ = _setup_mock_env(tmp_path)
    (state / "public_connect").touch()
    for args in [("lockdown-db",), ("lockdown-db", "--yes"), ("lockdown-db", "--confirm-approved-lockdown", "extra")]:
        res = _run(env, *args)
        assert res.returncode == 2
    dry = _run(env, "lockdown-db", "--dry-run")
    assert dry.returncode == 0, dry.stderr
    assert "REVOKE CONNECT, TEMP ON DATABASE" in dry.stdout
    assert dry.stdout.index("GRANT CONNECT ON DATABASE") < dry.stdout.index("REVOKE CONNECT, TEMP ON DATABASE")
    assert (state / "public_connect").exists()
    assert not (state / "sql.log").exists()

    applied = _run(env, "lockdown-db", "--confirm-approved-lockdown")
    assert applied.returncode == 0, applied.stderr
    assert not (state / "public_connect").exists()
    up = _run(env, "up")
    assert up.returncode == 0, up.stdout + up.stderr


def test_caddy_is_attached_after_firewall_with_alias_and_detached_on_down(tmp_path):
    env, _, state, _, _, _ = _setup_mock_env(tmp_path)
    up = _run(env, "up")
    assert up.returncode == 0, up.stdout + up.stderr
    events = (state / "events.log").read_text().splitlines()
    main = next(e for e in events if e.startswith("docker run -d"))
    assert "--network erpforge-staging-net" in main
    assert "--network-alias staging-erp" in main
    attach = next(e for e in events if e.startswith("docker network connect"))
    assert attach == "docker network connect --ip 172.30.240.254 erpforge-staging-net erpforge-caddy-1"
    first_run = next(i for i, e in enumerate(events) if e.startswith("docker run "))
    for port in (8069, 8072):
        rule = next(i for i, e in enumerate(events) if e.startswith("iptables -A ERPFORGE_STG_EGRESS -s 172.30.240.254/32") and f"--dport {port} -j ACCEPT" in e)
        assert rule < first_run
    assert events.index(main) < events.index(attach)
    assert (state / "caddy_attached").exists()

    down = _run(env, "down")
    assert down.returncode == 0, down.stdout + down.stderr
    assert not (state / "caddy_attached").exists()
    events = (state / "events.log").read_text().splitlines()
    removed = max(i for i, e in enumerate(events) if e == "docker rm -f erpforge-staging-ephemeral")
    detached = next(i for i, e in enumerate(events) if e.startswith("docker network disconnect"))
    assert removed < detached


def test_neutralization_writes_translated_footer_and_disables_outbound_integrations(tmp_path):
    env, _, state, _, _, _ = _setup_mock_env(tmp_path)
    up = _run(env, "up")
    assert up.returncode == 0, up.stdout + up.stderr
    sql = (state / "sql.log").read_text()
    assert "report_footer = jsonb_build_object('en_US', 'STAGING — NOT LIVE')" in sql
    assert "UPDATE ir_act_server SET webhook_url='neutralization - disable webhook' WHERE state='webhook';" in sql
    assert "DELETE FROM mail_push;" in sql
    assert "DELETE FROM mail_push_device;" in sql
    assert "UPDATE iap_account SET account_token='dummy_value+disabled';" in sql


def test_status_reports_firewall_rules(tmp_path):
    env, _, state, _, _, _ = _setup_mock_env(tmp_path)
    idle = _run(env, "status")
    assert idle.returncode == 0, idle.stdout + idle.stderr
    assert "firewall=inactive" in idle.stdout
    up = _run(env, "up")
    assert up.returncode == 0, up.stdout + up.stderr
    status = _run(env, "status")
    assert status.returncode == 0, status.stdout + status.stderr
    assert "firewall=ok" in status.stdout
    assert "firewall_watchdog=running" in status.stdout
    assert "-A DOCKER-USER -s 172.30.240.0/24 -j ERPFORGE_STG_EGRESS" in status.stdout
    assert "-A INPUT -i br-ef-stg -j ERPFORGE_STG_INPUT" in status.stdout
    assert not (state / "container_stopped").exists()


@pytest.mark.parametrize("chain,text", [
    ("DOCKER-USER", "ERPFORGE_STG_EGRESS"),
    ("INPUT", "ERPFORGE_STG_INPUT"),
    ("ERPFORGE_STG_EGRESS", "-A ERPFORGE_STG_EGRESS -j DROP"),
    ("ERPFORGE_STG_INPUT", "-A ERPFORGE_STG_INPUT -j DROP"),
    ("FORWARD", "DOCKER-USER"),
])
def test_status_stops_staging_when_firewall_rule_is_missing(tmp_path, chain, text):
    env, _, state, root, _, _ = _setup_mock_env(tmp_path)
    up = _run(env, "up")
    assert up.returncode == 0, up.stdout + up.stderr
    fw = _fw(state)
    fw[chain] = [r for r in fw[chain] if text not in r]
    (state / "fw.json").write_text(json.dumps(fw))
    status = _run(env, "status")
    assert status.returncode != 0
    assert "firewall=missing" in status.stdout
    assert "running=false" in status.stdout
    assert (state / "container_stopped").exists()
    assert (root / "ephemeral").exists()  # retain data for investigation


def test_watchdog_periodically_stops_unprotected_staging_and_down_stops_watchdog(tmp_path):
    env, conf, state, root, _, _ = _setup_mock_env(tmp_path)
    with conf.open("a") as f:
        f.write("STAGING_FIREWALL_CHECK_INTERVAL=1\n")
    up = _run(env, "up")
    assert up.returncode == 0, up.stdout + up.stderr
    pidfile = root / "ephemeral" / "firewall-watch.pid"
    pid = int(pidfile.read_text())
    _remove_rules(state, "INPUT")
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and not (state / "container_stopped").exists():
        time.sleep(0.1)
    assert (state / "container_stopped").exists()

    down = _run(env, "down")
    assert down.returncode == 0, down.stdout + down.stderr
    assert not Path(f"/proc/{pid}").exists() or Path(f"/proc/{pid}/stat").read_text().split()[2] == "Z"

    up = _run(env, "up")
    assert up.returncode == 0, up.stdout + up.stderr
    pid = int(pidfile.read_text())
    down = _run(env, "down")
    assert down.returncode == 0, down.stdout + down.stderr
    assert not Path(f"/proc/{pid}").exists() or Path(f"/proc/{pid}/stat").read_text().split()[2] == "Z"


def test_teardown_fails_when_database_still_exists(tmp_path):
    env, _, state_dir, _, _, _ = _setup_mock_env(tmp_path, sticky_db=True)
    (state_dir / "db_exists").write_text("1", encoding="utf-8")
    down = subprocess.run(["bash", str(SCRIPT), "down"], check=False, env=env, capture_output=True, text=True)
    assert down.returncode != 0
    assert "teardown incomplete" in down.stderr


def _alive(pid):
    try:
        stat_fields = Path(f"/proc/{pid}/stat").read_text().split()
    except FileNotFoundError:
        return False
    return stat_fields[2] != "Z"


@pytest.mark.parametrize("failure", ["container", "upgrade_container", "docker_list"])
def test_teardown_keeps_watchdog_until_containers_are_confirmed_removed(tmp_path, failure):
    env, _, state, root, _, _ = _setup_mock_env(tmp_path, sticky_container=failure == "container")
    up = _run(env, "up")
    assert up.returncode == 0, up.stdout + up.stderr
    pidfile = root / "ephemeral" / "firewall-watch.pid"
    pid = int(pidfile.read_text())

    blocker = {
        "container": "container_exists",
        "upgrade_container": "upgrade_container_exists",
        "docker_list": "docker_ps_fail",
    }[failure]
    (state / blocker).touch()
    if failure == "upgrade_container":
        # Make the upgrade container survive removal.
        wrapper = tmp_path / "bin" / "docker"
        original = wrapper.read_text()
        wrapper.write_text(original.replace(
            'if a[:1]==["rm"]:\n',
            'if a[:1]==["rm"] and a[-1].endswith("-upgrade") and has("keep_upgrade"): done()\nif a[:1]==["rm"]:\n',
            1,
        ))
        (state / "keep_upgrade").touch()

    down = _run(env, "down")
    assert down.returncode != 0
    assert pidfile.exists() and _alive(pid)
    assert (state / "fw_egress_active").exists()
    assert (state / "fw_input_active").exists()
    assert "erpforge-staging-ephemeral" in (state / "watchdog-during-removal").read_text()

    if failure == "container":
        base = tmp_path / "bin" / "docker-base"
        base.write_text(base.read_text().replace('STICKY_CONTAINER="1"', 'STICKY_CONTAINER="0"'))
    elif failure == "upgrade_container":
        (state / "keep_upgrade").unlink()
    else:
        (state / "docker_ps_fail").unlink()

    down = _run(env, "down")
    assert down.returncode == 0, down.stdout + down.stderr
    assert not _alive(pid)
    assert not (state / "container_exists").exists()
    assert not (state / "upgrade_container_exists").exists()
    assert not (state / "fw_egress_active").exists()


def test_lockdown_uses_configured_roles_and_restores_saved_permissions(tmp_path):
    env, conf, state, _, prod, _ = _setup_mock_env(tmp_path)
    with conf.open("a") as f:
        f.write("STAGING_APP_DB_ROLE=client_app\nSTAGING_NON_STAGING_DB_CONNECT_ROLES=client_backup,client_app\n")
    (state / "public_connect").touch()

    check = _run(env, "lockdown-db", "--check")
    assert check.returncode == 0, check.stderr
    assert "PUBLIC can connect" in check.stdout
    assert _run(env, "lockdown-db", "--verify").returncode == 1
    dry = _run(env, "lockdown-db", "--dry-run")
    assert dry.returncode == 0, dry.stderr
    assert dry.stdout.count("'client_app'") == 1
    assert "'client_backup'" in dry.stdout
    assert not (prod / "backups").exists()
    assert not (state / "sql.log").exists()

    applied = _run(env, "lockdown-db", "--confirm-approved-lockdown")
    assert applied.returncode == 0, applied.stdout + applied.stderr
    snapshots = list((prod / "backups" / "db-lockdown").glob("*.json"))
    assert len(snapshots) == 1
    snapshot = snapshots[0]
    assert stat.S_IMODE(snapshot.stat().st_mode) == 0o600
    assert stat.S_IMODE(snapshot.parent.stat().st_mode) == 0o700
    saved = json.loads(snapshot.read_text())
    assert any(a["grantee"] is None and a["privilege"] == "CONNECT" for a in saved["databases"][0]["acl"])
    assert _run(env, "lockdown-db", "--verify").returncode == 0
    assert _run(env, "lockdown-db", "--confirm-approved-lockdown").returncode == 0
    assert list((prod / "backups" / "db-lockdown").glob("*.json")) == snapshots

    assert _run(env, "lockdown-db", "--rollback").returncode == 2
    preview = _run(env, "lockdown-db", "--rollback-dry-run")
    assert preview.returncode == 0, preview.stderr
    assert "BEGIN;" in preview.stdout and "COMMIT;" in preview.stdout
    assert not (state / "public_connect").exists()

    restored = _run(env, "lockdown-db", "--rollback", "--confirm-approved-rollback")
    assert restored.returncode == 0, restored.stdout + restored.stderr
    assert (state / "public_connect").exists()
    assert Path(str(snapshot) + ".restored").exists()

    # A new lockdown after rollback records a fresh original state.
    assert _run(env, "lockdown-db", "--confirm-approved-lockdown").returncode == 0
    assert len(list((prod / "backups" / "db-lockdown").glob("*.json"))) == 2


@pytest.mark.parametrize("role", ["PUBLIC", "public", "acme_staging_ephemeral_user", "bad;role", "one,two"])
def test_lockdown_rejects_invalid_application_role(tmp_path, role):
    env, conf, state, _, prod, _ = _setup_mock_env(tmp_path)
    with conf.open("a") as f:
        f.write(f"STAGING_APP_DB_ROLE={role}\n")
    (state / "public_connect").touch()
    res = _run(env, "lockdown-db", "--confirm-approved-lockdown")
    assert res.returncode != 0
    assert (state / "public_connect").exists()
    assert not (state / "sql.log").exists()
    assert not (prod / "backups").exists()


@pytest.mark.parametrize("failure", ["unowned_db", "snapshot_fail"])
def test_lockdown_stops_before_changes_when_ownership_or_snapshot_fails(tmp_path, failure):
    env, _, state, _, prod, _ = _setup_mock_env(tmp_path)
    (state / "public_connect").touch()
    (state / failure).touch()
    res = _run(env, "lockdown-db", "--confirm-approved-lockdown")
    assert res.returncode != 0
    assert (state / "public_connect").exists()
    assert not (state / "sql.log").exists()
    assert not (prod / "backups").exists()


@pytest.mark.parametrize("failure", ["ignore_lockdown", "staging_leak"])
def test_lockdown_fails_verification_and_keeps_rollback_snapshot(tmp_path, failure):
    env, conf, state, *_ = _setup_mock_env(tmp_path)
    custom = tmp_path / "custom-snapshots"
    with conf.open("a") as f:
        f.write(f"STAGING_LOCKDOWN_BACKUP_DIR={custom}\n")
    (state / "public_connect").touch()
    (state / failure).touch()
    res = _run(env, "lockdown-db", "--confirm-approved-lockdown")
    assert res.returncode != 0
    assert "verification failed" in res.stderr
    assert _run(env, "lockdown-db", "--verify").returncode == 1
    snapshot, = custom.glob("*.json")

    data = json.loads(snapshot.read_text())
    data["prod_db"] = "another_database"
    snapshot.write_text(json.dumps(data))
    res = _run(env, "lockdown-db", "--rollback", "--confirm-approved-rollback", str(snapshot))
    assert res.returncode != 0
    assert "does not belong" in res.stderr


def test_up_refuses_without_changes_when_permission_query_fails(tmp_path):
    env, _, state, root, _, _ = _setup_mock_env(tmp_path)
    wrapper = tmp_path / "bin" / "docker"
    text = wrapper.read_text()
    wrapper.write_text(text.replace(
        ' if "aclexplode" in sql:',
        ' if "aclexplode" in sql:\n  done(rc=1)\n if False:',
        1,
    ))
    (state / "container_exists").touch()
    res = _run(env, "up")
    assert res.returncode != 0
    assert "could not check public database permissions" in res.stderr
    assert (state / "container_exists").exists()
    assert not (root / "ephemeral").exists()
