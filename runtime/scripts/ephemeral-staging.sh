#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Reusable, config-driven on-demand ephemeral staging manager (up | down | status).
# Creates a fresh HIPAA-neutralized copy behind a permanent staging URL using:
#   - a dedicated least-privilege PostgreSQL role (never prod admin creds; PUBLIC CONNECT revoked on non-staging DBs)
#   - a dedicated IPv6-disabled Docker network with pre-start subnet-scoped iptables egress + host-INPUT isolation
#   - staging filestore strictly outside the production filestore tree
#   - strict DB/container/path validation and automatic cleanup on failed create
set -euo pipefail
umask 077

ACTION="${1:-}"
CONFIG_FILE="${ERPFORGE_STAGING_CONF:-/opt/erpforge/staging.env}"
if [[ ! -f "$CONFIG_FILE" ]]; then
  echo "ERROR: missing config file $CONFIG_FILE" >&2
  exit 1
fi
# shellcheck disable=SC1090
source "$CONFIG_FILE"

: "${PROD_DIR:=/opt/erpforge}"
: "${PROD_FILESTORE_ROOT:=/opt/erpforge/filestore}"
: "${PROD_CONTAINER:=erpforge-erp-1}"
: "${PROD_DB:?PROD_DB is required}"
: "${STAGING_DOMAIN:?STAGING_DOMAIN is required}"
: "${STAGING_DB:?STAGING_DB is required}"
: "${STAGING_DB_ROLE:=${STAGING_DB}_user}"
: "${STAGING_CONTAINER:=erpforge-staging-ephemeral}"
: "${STAGING_UPGRADE_CONTAINER:=${STAGING_CONTAINER}-upgrade}"
: "${STAGING_ROOT:=/opt/erpforge-staging}"
: "${STAGING_WORK_DIR:=$STAGING_ROOT/ephemeral}"
: "${STAGING_FILESTORE_DIR:=$STAGING_ROOT/filestore/$STAGING_DB}"
: "${STAGING_DOCKER_NETWORK:=erpforge-staging-net}"
: "${STAGING_DOCKER_SUBNET:=172.30.240.0/24}"
: "${STAGING_DOCKER_BRIDGE:=br-ef-stg}"
: "${STAGING_LOCAL_PORT:=8179}"
: "${STAGING_IMAGE:=erpforge-community:20.0}"
: "${STAGING_MEM_LIMIT:=1024m}"
: "${STAGING_WORKERS:=2}"
: "${STAGING_OVERLAY_ADDONS_DIR:=}"
: "${STAGING_S3_ATTACH_BUCKET:=}"
: "${STAGING_S3_ATTACH_PREFIX:=attachments/}"
: "${STAGING_S3_REGION:=us-east-1}"
: "${STAGING_PASSTHROUGH_ENV_KEYS:=}"
: "${STAGING_EXTRA_CLEAR_PARAM_PATTERNS:=%smartsheet%,%twilio%,%bedrock%,%xai%,%grok%,%graph%,%sms_api%}"
: "${STAGING_EXTRA_NEUTRALIZE_SQL:=}"
: "${STAGING_ALLOWED_EGRESS_HOSTS:=login.microsoftonline.com,login.live.com,aadcdn.msauth.net,aadcdn.msftauth.net}"
: "${STAGING_DNS_SERVERS:=}"
: "${STAGING_RESOLV_CONF:=/etc/resolv.conf}"
: "${STAGING_IPTABLES_CHAIN:=ERPFORGE_STG_EGRESS}"
: "${STAGING_IPTABLES_INPUT_CHAIN:=ERPFORGE_STG_INPUT}"
: "${STAGING_ENABLE_EGRESS_FIREWALL:=1}"
: "${STAGING_REVOKE_PUBLIC_CONNECT:=1}"
: "${STAGING_NON_STAGING_DB_CONNECT_ROLES:=}"
: "${STAGING_LOCK_FILE:=/tmp/erpforge-ephemeral-staging.lock}"

log() { printf '[%s] %s\n' "$(TZ=America/New_York date '+%H:%M:%S ET')" "$*"; }

canon_path() {
  python3 -c 'import os, sys; print(os.path.realpath(sys.argv[1]))' "$1"
}

is_strict_subpath() {
  local child_raw="$1"
  local parent_raw="$2"
  python3 - "$child_raw" "$parent_raw" <<'PY'
import os, sys
child = os.path.realpath(sys.argv[1])
parent = os.path.realpath(sys.argv[2])
if parent in ("", "/"):
    sys.exit(1)
if child == parent:
    sys.exit(1)
if os.path.commonpath([child, parent]) != parent:
    sys.exit(1)
sys.exit(0)
PY
}

validate_config() {
  # 1. Strict DB name pattern: lowercase alphanumeric/underscore, must contain "staging", no path chars.
  if [[ ! "$STAGING_DB" =~ ^[a-z][a-z0-9_]*staging[a-z0-9_]*$ ]] || (( ${#STAGING_DB} > 56 )); then
    echo "STOP: invalid STAGING_DB '$STAGING_DB' (must match ^[a-z][a-z0-9_]*staging[a-z0-9_]*$ and <=56 chars)" >&2
    exit 2
  fi
  if [[ "$STAGING_DB" == "$PROD_DB" ]]; then
    echo "STOP: STAGING_DB must not equal PROD_DB" >&2
    exit 2
  fi

  # 2. Strict DB role name pattern.
  if [[ ! "$STAGING_DB_ROLE" =~ ^[a-z][a-z0-9_]{2,62}$ ]] || [[ "$STAGING_DB_ROLE" == "erp_admin" ]] || [[ "$STAGING_DB_ROLE" == "postgres" ]]; then
    echo "STOP: invalid STAGING_DB_ROLE '$STAGING_DB_ROLE'" >&2
    exit 2
  fi

  # 3. Strict container & network name patterns.
  if [[ ! "$STAGING_CONTAINER" =~ ^erpforge-staging[a-z0-9_-]*$ ]] || [[ "$STAGING_CONTAINER" == "$PROD_CONTAINER" ]]; then
    echo "STOP: invalid STAGING_CONTAINER '$STAGING_CONTAINER'" >&2
    exit 2
  fi
  if [[ ! "$STAGING_UPGRADE_CONTAINER" =~ ^erpforge-staging[a-z0-9_-]*$ ]] || [[ "$STAGING_UPGRADE_CONTAINER" == "$PROD_CONTAINER" ]]; then
    echo "STOP: invalid STAGING_UPGRADE_CONTAINER '$STAGING_UPGRADE_CONTAINER'" >&2
    exit 2
  fi
  if [[ ! "$STAGING_DOCKER_NETWORK" =~ ^[a-z][a-z0-9_-]{1,62}$ ]]; then
    echo "STOP: invalid STAGING_DOCKER_NETWORK '$STAGING_DOCKER_NETWORK'" >&2
    exit 2
  fi
  if [[ ! "$STAGING_DOCKER_SUBNET" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+/[0-9]+$ ]]; then
    echo "STOP: invalid STAGING_DOCKER_SUBNET '$STAGING_DOCKER_SUBNET'" >&2
    exit 2
  fi

  # 4. Canonicalized path guards: STAGING_ROOT must not be /, equal to, inside, OR a parent of any live directory.
  local c_root c_prod c_prod_fs c_work c_fs
  c_root=$(canon_path "$STAGING_ROOT")
  c_prod=$(canon_path "$PROD_DIR")
  c_prod_fs=$(canon_path "$PROD_FILESTORE_ROOT")
  c_work=$(canon_path "$STAGING_WORK_DIR")
  c_fs=$(canon_path "$STAGING_FILESTORE_DIR")

  if [[ "$c_root" == "/" || "$c_root" == "$c_prod" || "$c_root" == "$c_prod_fs" ]]; then
    echo "STOP: unsafe STAGING_ROOT '$c_root'" >&2
    exit 2
  fi
  if is_strict_subpath "$c_root" "$c_prod" || is_strict_subpath "$c_root" "$c_prod_fs"; then
    echo "STOP: STAGING_ROOT '$c_root' must be outside production trees ($c_prod, $c_prod_fs)" >&2
    exit 2
  fi
  if is_strict_subpath "$c_prod" "$c_root" || is_strict_subpath "$c_prod_fs" "$c_root"; then
    echo "STOP: STAGING_ROOT '$c_root' must not be a parent of any live directory ($c_prod, $c_prod_fs)" >&2
    exit 2
  fi
  if ! is_strict_subpath "$c_work" "$c_root"; then
    echo "STOP: STAGING_WORK_DIR '$STAGING_WORK_DIR' (canonical '$c_work') must be strictly inside STAGING_ROOT '$c_root'" >&2
    exit 2
  fi
  if ! is_strict_subpath "$c_fs" "$c_root"; then
    echo "STOP: STAGING_FILESTORE_DIR '$STAGING_FILESTORE_DIR' (canonical '$c_fs') must be strictly inside STAGING_ROOT '$c_root'" >&2
    exit 2
  fi
  if [[ "$c_fs" == "$c_prod_fs" ]] || is_strict_subpath "$c_fs" "$c_prod_fs"; then
    echo "STOP: STAGING_FILESTORE_DIR '$c_fs' must be outside live filestore '$c_prod_fs'" >&2
    exit 2
  fi
  if [[ -L "$STAGING_WORK_DIR" || -L "$STAGING_FILESTORE_DIR" ]]; then
    echo "STOP: staging work/filestore path must not be a symlink" >&2
    exit 2
  fi

  # 5. If STAGING_EXTRA_NEUTRALIZE_SQL is configured, it MUST exist and be readable (never silently skipped).
  if [[ -n "$STAGING_EXTRA_NEUTRALIZE_SQL" ]]; then
    if [[ ! -f "$STAGING_EXTRA_NEUTRALIZE_SQL" || ! -r "$STAGING_EXTRA_NEUTRALIZE_SQL" ]]; then
      echo "STOP: configured STAGING_EXTRA_NEUTRALIZE_SQL '$STAGING_EXTRA_NEUTRALIZE_SQL' does not exist or is not readable" >&2
      exit 2
    fi
  fi

  STAGING_ROOT="$c_root"
  STAGING_WORK_DIR="$c_work"
  STAGING_FILESTORE_DIR="$c_fs"
}

safe_rm_under_root() {
  local target="$1"
  if [[ -L "$target" ]]; then
    echo "STOP: refusing to remove symlink '$target'" >&2
    return 1
  fi
  if ! is_strict_subpath "$target" "$STAGING_ROOT"; then
    echo "STOP: refusing to remove '$target' outside STAGING_ROOT '$STAGING_ROOT'" >&2
    return 1
  fi
  rm -rf -- "$target"
}

pg_admin() {
  docker exec -i "$PROD_CONTAINER" sh -c 'PGPASSWORD="$PASSWORD" exec psql -h "$HOST" -U "$USER" -d postgres -At -v ON_ERROR_STOP=1'
}

pg_staging_admin() {
  docker exec -i "$PROD_CONTAINER" sh -c 'PGPASSWORD="$PASSWORD" exec psql -h "$HOST" -U "$USER" -d "$1" -At -v ON_ERROR_STOP=1' _ "$STAGING_DB"
}

resolve_dns_servers() {
  python3 - "$STAGING_DNS_SERVERS" "$STAGING_RESOLV_CONF" <<'PY'
import ipaddress, os, sys

configured, resolv_conf = sys.argv[1], sys.argv[2]
candidates = []
if configured.strip():
    candidates = [x.strip() for x in configured.split(",") if x.strip()]
elif os.path.isfile(resolv_conf):
    with open(resolv_conf, encoding="utf-8") as f:
        for line in f:
            s = line.strip()
            if s.startswith("nameserver "):
                parts = s.split()
                if len(parts) >= 2:
                    candidates.append(parts[1])

valid = []
for raw in candidates:
    try:
        ip = ipaddress.IPv4Address(raw)
    except ipaddress.AddressValueError:
        continue
    if ip.is_loopback or str(ip) in ("169.254.169.254", "169.254.170.2"):
        continue
    if str(ip) not in valid:
        valid.append(str(ip))

if not valid:
    sys.stderr.write("ERROR: no valid non-loopback IPv4 DNS resolvers found (set STAGING_DNS_SERVERS)\n")
    sys.exit(1)

print("\n".join(valid))
PY
}

ensure_staging_network() {
  if ! docker network inspect "$STAGING_DOCKER_NETWORK" >/dev/null 2>&1; then
    log "Creating dedicated IPv6-disabled staging network $STAGING_DOCKER_NETWORK ($STAGING_DOCKER_SUBNET, bridge $STAGING_DOCKER_BRIDGE)"
    docker network create \
      --driver bridge \
      --ipv6=false \
      --subnet "$STAGING_DOCKER_SUBNET" \
      -o "com.docker.network.bridge.name=$STAGING_DOCKER_BRIDGE" \
      -o "com.docker.network.bridge.enable_icc=false" \
      "$STAGING_DOCKER_NETWORK" >/dev/null
  fi
}

remove_egress_firewall() {
  if [[ "$STAGING_ENABLE_EGRESS_FIREWALL" != "1" ]]; then
    return 0
  fi
  if ! command -v iptables >/dev/null 2>&1; then
    return 0
  fi
  # Remove DOCKER-USER jumps to egress chain, then flush & delete chain.
  while iptables -S DOCKER-USER 2>/dev/null | grep -q " -j $STAGING_IPTABLES_CHAIN$"; do
    local rule
    rule=$(iptables -S DOCKER-USER | grep " -j $STAGING_IPTABLES_CHAIN$" | head -n 1 | sed 's/^-A /-D /')
    # shellcheck disable=SC2086
    iptables $rule || break
  done
  iptables -F "$STAGING_IPTABLES_CHAIN" 2>/dev/null || true
  iptables -X "$STAGING_IPTABLES_CHAIN" 2>/dev/null || true

  # Remove INPUT jumps to host-isolation chain, then flush & delete chain.
  while iptables -S INPUT 2>/dev/null | grep -q " -j $STAGING_IPTABLES_INPUT_CHAIN$"; do
    local irule
    irule=$(iptables -S INPUT | grep " -j $STAGING_IPTABLES_INPUT_CHAIN$" | head -n 1 | sed 's/^-A /-D /')
    # shellcheck disable=SC2086
    iptables $irule || break
  done
  iptables -F "$STAGING_IPTABLES_INPUT_CHAIN" 2>/dev/null || true
  iptables -X "$STAGING_IPTABLES_INPUT_CHAIN" 2>/dev/null || true
}

apply_egress_firewall() {
  local db_host="$1"
  local db_port="$2"
  local dns_servers="$3"
  if [[ "$STAGING_ENABLE_EGRESS_FIREWALL" != "1" ]]; then
    log "Egress firewall disabled by config (STAGING_ENABLE_EGRESS_FIREWALL=$STAGING_ENABLE_EGRESS_FIREWALL)"
    return 0
  fi
  command -v iptables >/dev/null 2>&1 || { echo "ERROR: iptables is required for staging container isolation" >&2; return 1; }

  remove_egress_firewall

  # --- 1. Egress chain (DOCKER-USER) scoped to the entire staging subnet ---
  iptables -N "$STAGING_IPTABLES_CHAIN"
  # Allow established/related return traffic
  iptables -A "$STAGING_IPTABLES_CHAIN" -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
  # Explicitly block EC2 / ECS instance metadata endpoints so staging cannot assume host IAM role
  iptables -A "$STAGING_IPTABLES_CHAIN" -d 169.254.169.254/32 -j DROP
  iptables -A "$STAGING_IPTABLES_CHAIN" -d 169.254.170.2/32 -j DROP

  # Allow DNS ONLY to the intended resolver IP(s)
  local dns_ip
  for dns_ip in $dns_servers; do
    iptables -A "$STAGING_IPTABLES_CHAIN" -d "$dns_ip/32" -p udp --dport 53 -j ACCEPT
    iptables -A "$STAGING_IPTABLES_CHAIN" -d "$dns_ip/32" -p tcp --dport 53 -j ACCEPT
  done

  # Allow ONLY the configured RDS/PostgreSQL host:port
  local db_ips
  db_ips=$(python3 - "$db_host" <<'PY'
import socket, sys
ips = sorted({info[4][0] for info in socket.getaddrinfo(sys.argv[1], None, socket.AF_INET)})
print("\n".join(ips))
PY
)
  for ip in $db_ips; do
    iptables -A "$STAGING_IPTABLES_CHAIN" -d "$ip/32" -p tcp --dport "$db_port" -j ACCEPT
  done

  # Allow HTTPS (443) ONLY to configured Microsoft Entra sign-in hosts (fails closed on unresolved hosts)
  local allowed_ips
  allowed_ips=$(python3 - "$STAGING_ALLOWED_EGRESS_HOSTS" <<'PY'
import socket, sys
ips = set()
for host in [h.strip() for h in sys.argv[1].split(",") if h.strip()]:
    try:
        for info in socket.getaddrinfo(host, 443, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
print("\n".join(sorted(ips)))
PY
)
  for ip in $allowed_ips; do
    iptables -A "$STAGING_IPTABLES_CHAIN" -d "$ip/32" -p tcp --dport 443 -j ACCEPT
  done

  # Drop all other outbound traffic from the staging subnet
  iptables -A "$STAGING_IPTABLES_CHAIN" -j DROP
  iptables -I DOCKER-USER 1 -s "$STAGING_DOCKER_SUBNET" -j "$STAGING_IPTABLES_CHAIN"

  # --- 2. Host-protection chain (INPUT) blocking staging-to-host traffic (bridge gateway, host services) ---
  iptables -N "$STAGING_IPTABLES_INPUT_CHAIN"
  iptables -A "$STAGING_IPTABLES_INPUT_CHAIN" -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
  iptables -A "$STAGING_IPTABLES_INPUT_CHAIN" -j DROP
  iptables -I INPUT 1 -i "$STAGING_DOCKER_BRIDGE" -j "$STAGING_IPTABLES_INPUT_CHAIN"
  iptables -I INPUT 1 -s "$STAGING_DOCKER_SUBNET" -j "$STAGING_IPTABLES_INPUT_CHAIN"

  log "Applied subnet-scoped staging firewall for $STAGING_DOCKER_SUBNET / $STAGING_DOCKER_BRIDGE (IMDS & host INPUT blocked; egress limited to DNS[$dns_servers], DB:$db_port, Entra HTTPS)"
}

verify_teardown_complete() {
  local errors=()
  if docker inspect "$STAGING_CONTAINER" >/dev/null 2>&1; then
    errors+=("container $STAGING_CONTAINER still exists")
  fi
  if docker inspect "$STAGING_UPGRADE_CONTAINER" >/dev/null 2>&1; then
    errors+=("upgrade container $STAGING_UPGRADE_CONTAINER still exists")
  fi
  if [[ "$STAGING_ENABLE_EGRESS_FIREWALL" == "1" ]] && command -v iptables >/dev/null 2>&1; then
    if iptables -S DOCKER-USER 2>/dev/null | grep -q " -j $STAGING_IPTABLES_CHAIN$"; then
      errors+=("DOCKER-USER jump to $STAGING_IPTABLES_CHAIN still present")
    fi
    if iptables -S INPUT 2>/dev/null | grep -q " -j $STAGING_IPTABLES_INPUT_CHAIN$"; then
      errors+=("INPUT jump to $STAGING_IPTABLES_INPUT_CHAIN still present")
    fi
  fi
  if docker network inspect "$STAGING_DOCKER_NETWORK" >/dev/null 2>&1; then
    errors+=("docker network $STAGING_DOCKER_NETWORK still exists")
  fi
  local db_left role_left
  db_left=$(echo "SELECT count(*) FROM pg_database WHERE datname = '$STAGING_DB';" | pg_admin)
  if [[ "$db_left" != "0" ]]; then
    errors+=("database $STAGING_DB still exists (count=$db_left)")
  fi
  role_left=$(echo "SELECT count(*) FROM pg_roles WHERE rolname = '$STAGING_DB_ROLE';" | pg_admin)
  if [[ "$role_left" != "0" ]]; then
    errors+=("role $STAGING_DB_ROLE still exists (count=$role_left)")
  fi
  if [[ -e "$STAGING_FILESTORE_DIR" ]]; then
    errors+=("filestore $STAGING_FILESTORE_DIR still exists")
  fi
  if [[ -e "$STAGING_WORK_DIR" ]]; then
    errors+=("work dir $STAGING_WORK_DIR still exists")
  fi
  if (( ${#errors[@]} > 0 )); then
    printf 'ERROR: teardown incomplete: %s\n' "${errors[*]}" >&2
    return 1
  fi
  return 0
}

do_down() {
  local t0
  t0=$(date +%s.%N)
  log "Tearing down staging ($STAGING_CONTAINER, $STAGING_DB, $STAGING_DB_ROLE)"

  # 1. Remove staging containers FIRST and confirm they are gone before touching firewall rules.
  docker rm -f "$STAGING_UPGRADE_CONTAINER" >/dev/null 2>&1 || true
  docker rm -f "$STAGING_CONTAINER" >/dev/null 2>&1 || true
  if docker inspect "$STAGING_CONTAINER" >/dev/null 2>&1 || docker inspect "$STAGING_UPGRADE_CONTAINER" >/dev/null 2>&1; then
    echo "ERROR: refusing to remove firewall rules while a staging container still exists" >&2
    return 1
  fi

  # 2. Only after containers are confirmed gone, remove firewall rules and the dedicated network.
  remove_egress_firewall || true
  docker network rm "$STAGING_DOCKER_NETWORK" >/dev/null 2>&1 || true

  # 3. Terminate connections, reclaim staging DB ownership for non-superuser RDS admin, drop DB and role.
  pg_admin <<SQL >/dev/null || true
SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '$STAGING_DB' AND pid <> pg_backend_pid();
DO \$\$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '$STAGING_DB_ROLE') THEN
    EXECUTE format('GRANT %I TO %I', '$STAGING_DB_ROLE', current_user);
  END IF;
  IF EXISTS (SELECT 1 FROM pg_database WHERE datname = '$STAGING_DB') THEN
    EXECUTE format('ALTER DATABASE %I OWNER TO %I', '$STAGING_DB', current_user);
  END IF;
END \$\$;
DROP DATABASE IF EXISTS "$STAGING_DB";
DROP ROLE IF EXISTS "$STAGING_DB_ROLE";
SQL

  # 4. Remove staging filestore and work dir under STAGING_ROOT.
  if [[ -e "$STAGING_FILESTORE_DIR" ]]; then
    safe_rm_under_root "$STAGING_FILESTORE_DIR" || true
  fi
  if [[ -e "$STAGING_WORK_DIR" ]]; then
    safe_rm_under_root "$STAGING_WORK_DIR" || true
  fi

  verify_teardown_complete
  local elapsed
  elapsed=$(python3 -c "print(round($(date +%s.%N)-$t0, 1))")
  log "Teardown verified complete in ${elapsed}s"
}

do_status() {
  local running health db_exists role_exists fs_exists net_exists
  running=$({ docker inspect -f '{{.State.Running}}' "$STAGING_CONTAINER" 2>/dev/null || echo false; } | tail -n 1)
  health=$({ docker inspect -f '{{.State.Health.Status}}' "$STAGING_CONTAINER" 2>/dev/null || echo none; } | tail -n 1)
  db_exists=$(echo "SELECT count(*) FROM pg_database WHERE datname = '$STAGING_DB';" | pg_admin)
  role_exists=$(echo "SELECT count(*) FROM pg_roles WHERE rolname = '$STAGING_DB_ROLE';" | pg_admin)
  fs_exists=no
  [[ -d "$STAGING_FILESTORE_DIR" ]] && fs_exists=yes
  net_exists=no
  docker network inspect "$STAGING_DOCKER_NETWORK" >/dev/null 2>&1 && net_exists=yes
  echo "domain=$STAGING_DOMAIN"
  echo "container=$STAGING_CONTAINER running=$running health=$health network=$STAGING_DOCKER_NETWORK($net_exists)"
  echo "database=$STAGING_DB exists=$db_exists role=$STAGING_DB_ROLE role_exists=$role_exists"
  echo "filestore=$STAGING_FILESTORE_DIR exists=$fs_exists"
}

UP_SUCCEEDED=0
cleanup_failed_up() {
  local rc=$?
  trap - EXIT ERR
  if [[ "$UP_SUCCEEDED" != "1" ]]; then
    log "ERROR: staging create failed (exit=$rc); cleaning up unneutralized dump, DB, role, container, network, firewall, and files"
    set +e
    do_down
    set -e
  fi
  exit "$rc"
}

do_up() {
  local t0
  t0=$(date +%s.%N)
  log "Creating fresh neutralized staging copy for https://$STAGING_DOMAIN"

  if docker inspect "$STAGING_CONTAINER" >/dev/null 2>&1     || docker inspect "$STAGING_UPGRADE_CONTAINER" >/dev/null 2>&1     || [[ "$(echo "SELECT count(*) FROM pg_database WHERE datname = '$STAGING_DB';" | pg_admin)" != "0" ]]; then
    log "Existing ephemeral staging copy detected; tearing it down first"
    do_down
  fi

  UP_SUCCEEDED=0
  trap cleanup_failed_up EXIT ERR

  mkdir -p -m 700 "$STAGING_ROOT" "$STAGING_WORK_DIR" "$STAGING_WORK_DIR/config" "$STAGING_WORK_DIR/addons" "$STAGING_WORK_DIR/log"
  mkdir -p -m 700 "$(dirname "$STAGING_FILESTORE_DIR")" "$STAGING_FILESTORE_DIR"

  # 1. Read-only dump of live DB
  local dump="$STAGING_WORK_DIR/prod.dump"
  log "Taking read-only pg_dump of $PROD_DB"
  docker exec -e PGOPTIONS='-c default_transaction_read_only=on' "$PROD_CONTAINER" \
    sh -c 'umask 077; PGPASSWORD="$PASSWORD" exec nice -n 15 pg_dump -h "$HOST" -U "$USER" -d "$1" --no-owner --no-privileges -Fc' _ "$PROD_DB" > "$dump"
  chmod 600 "$dump"
  log "Dump size: $(du -h "$dump" | cut -f1)"

  # 2. Create dedicated least-privilege staging DB role and isolate it from all non-staging DBs
  local stg_db_pass
  stg_db_pass=$(python3 -c 'import secrets; print(secrets.token_hex(24))')
  log "Creating dedicated least-privilege DB role $STAGING_DB_ROLE and database $STAGING_DB"

  local extra_roles_sql=""
  if [[ -n "$STAGING_NON_STAGING_DB_CONNECT_ROLES" ]]; then
    extra_roles_sql=$(python3 - "$STAGING_NON_STAGING_DB_CONNECT_ROLES" <<'PY'
import re, sys
roles = [r.strip() for r in sys.argv[1].split(",") if r.strip()]
for r in roles:
    if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]{0,62}", r):
        sys.stderr.write(f"STOP: invalid role name in STAGING_NON_STAGING_DB_CONNECT_ROLES: {r}\n")
        sys.exit(2)
print(", ".join("'" + r + "'" for r in roles))
PY
)
  fi

  local revoke_block=""
  if [[ "$STAGING_REVOKE_PUBLIC_CONNECT" == "1" ]]; then
    revoke_block=$(cat <<REVSQL
DO \$\$
DECLARE
  db_rec record;
  legit_role text;
  legit_roles text[] := ARRAY[current_user${extra_roles_sql:+, $extra_roles_sql}];
BEGIN
  FOR db_rec IN
    SELECT datname FROM pg_database
    WHERE datallowconn
      AND datname <> '$STAGING_DB'
      AND datname <> 'rdsadmin'
  LOOP
    EXECUTE format('REVOKE CONNECT, TEMP ON DATABASE %I FROM PUBLIC', db_rec.datname);
    FOREACH legit_role IN ARRAY legit_roles LOOP
      EXECUTE format('GRANT CONNECT ON DATABASE %I TO %I', db_rec.datname, legit_role);
    END LOOP;
  END LOOP;
END \$\$;
REVSQL
)
  fi

  pg_admin <<SQL >/dev/null
DROP ROLE IF EXISTS "$STAGING_DB_ROLE";
CREATE ROLE "$STAGING_DB_ROLE" WITH LOGIN PASSWORD '$stg_db_pass' NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;
$revoke_block
CREATE DATABASE "$STAGING_DB" TEMPLATE template0;
REVOKE ALL ON DATABASE "$STAGING_DB" FROM PUBLIC;
GRANT CONNECT, TEMP ON DATABASE "$STAGING_DB" TO "$STAGING_DB_ROLE";
SQL

  # Verify via has_database_privilege() that staging role CANNOT connect to PROD_DB or any other non-staging DB
  local leaked_dbs
  leaked_dbs=$(pg_admin <<SQL
SELECT datname
FROM pg_database
WHERE datallowconn
  AND datname <> '$STAGING_DB'
  AND has_database_privilege('$STAGING_DB_ROLE', datname, 'CONNECT')
ORDER BY datname;
SQL
)
  if [[ -n "$leaked_dbs" ]]; then
    echo "ERROR: staging role $STAGING_DB_ROLE still has CONNECT on non-staging database(s): $leaked_dbs" >&2
    exit 1
  fi

  # 3. Restore dump into staging DB, then immediately delete unneutralized dump
  docker exec -i "$PROD_CONTAINER" \
    sh -c 'PGPASSWORD="$PASSWORD" exec nice -n 15 pg_restore -h "$HOST" -U "$USER" -d "$1" --no-owner --no-privileges --role="$USER" --single-transaction --exit-on-error' _ "$STAGING_DB" < "$dump"
  rm -f -- "$dump"

  # 4. Copy filestore outside live filestore tree + optional read-only S3 attachment sync
  log "Copying filestore to $STAGING_FILESTORE_DIR (outside $PROD_FILESTORE_ROOT)"
  if [[ -d "$PROD_FILESTORE_ROOT/$PROD_DB" ]]; then
    cp -a "$PROD_FILESTORE_ROOT/$PROD_DB/." "$STAGING_FILESTORE_DIR/"
  fi
  if [[ -n "$STAGING_S3_ATTACH_BUCKET" ]]; then
    aws s3 sync "s3://$STAGING_S3_ATTACH_BUCKET/$STAGING_S3_ATTACH_PREFIX" "$STAGING_FILESTORE_DIR/" --only-show-errors --region "$STAGING_S3_REGION"
  fi
  chown -R 1000:1000 "$STAGING_FILESTORE_DIR" "$STAGING_WORK_DIR/log"

  # 5. Copy live addons + optional staging overlay addons
  cp -a "$PROD_DIR/addons/." "$STAGING_WORK_DIR/addons/"
  if [[ -n "$STAGING_OVERLAY_ADDONS_DIR" && -d "$STAGING_OVERLAY_ADDONS_DIR" ]]; then
    for d in "$STAGING_OVERLAY_ADDONS_DIR"/*; do
      [[ -d "$d" ]] || continue
      local mod
      mod=$(basename "$d")
      rm -rf "$STAGING_WORK_DIR/addons/$mod"
      cp -a "$d" "$STAGING_WORK_DIR/addons/$mod"
      log "Overlayed addon: $mod"
    done
  fi
  find "$STAGING_WORK_DIR/addons" -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
  chmod -R a+rX "$STAGING_WORK_DIR/addons"

  # 6. Generic HIPAA and outbound-integration neutralization BEFORE Odoo opens the DB
  log "Applying generic neutralization to $STAGING_DB"
  local clear_clause
  clear_clause=$(python3 - "$STAGING_EXTRA_CLEAR_PARAM_PATTERNS" <<'PY'
import sys
pats = [p.strip() for p in sys.argv[1].split(",") if p.strip()]
if not pats:
    print("FALSE")
else:
    print(" OR ".join("key ILIKE '" + p.replace("'", "''") + "'" for p in pats))
PY
)
  pg_staging_admin <<SQL >/dev/null
BEGIN;
DO \$\$ BEGIN
  IF current_database() <> '$STAGING_DB' THEN
    RAISE EXCEPTION 'Refusing to neutralize %', current_database();
  END IF;
END \$\$;

UPDATE mail_mail SET state='cancel', failure_reason='Cancelled: staging neutralization'
  WHERE state IN ('outgoing','exception');
DELETE FROM ir_mail_server;
UPDATE fetchmail_server SET active=false;
UPDATE ir_cron SET active=false;
DELETE FROM ir_cron_trigger;
UPDATE sms_sms SET state='canceled' WHERE state NOT IN ('sent','canceled');

DELETE FROM ir_config_parameter WHERE key IN (
  'database.secret', 'mail.catchall.domain', 'mail.default.from',
  'web.base.url.freeze', 'iap.account.token'
) OR $clear_clause;

INSERT INTO ir_config_parameter (key, value, create_uid, write_uid, create_date, write_date)
VALUES
  ('database.is_neutralized', 'True', 1, 1, now(), now()),
  ('web.base.url', 'https://$STAGING_DOMAIN', 1, 1, now(), now()),
  ('web.base.url.freeze', 'True', 1, 1, now(), now()),
  ('database.uuid', gen_random_uuid()::text, 1, 1, now(), now()),
  ('erpforge_entra_sso.environment_label', 'Staging', 1, 1, now(), now()),
  ('erpforge_entra_sso.block_outgoing_mail', 'True', 1, 1, now(), now()),
  ('erpforge_entra_sso.environment_banner', 'STAGING — NOT LIVE DATA • OUTGOING MAIL BLOCKED', 1, 1, now(), now())
ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, write_date = now();

UPDATE res_company SET report_footer = 'STAGING — NOT LIVE' WHERE true;
COMMIT;
SQL

  # Required vertical/client-specific neutralization SQL when configured (fail closed if missing)
  if [[ -n "$STAGING_EXTRA_NEUTRALIZE_SQL" ]]; then
    if [[ ! -f "$STAGING_EXTRA_NEUTRALIZE_SQL" || ! -r "$STAGING_EXTRA_NEUTRALIZE_SQL" ]]; then
      echo "ERROR: configured STAGING_EXTRA_NEUTRALIZE_SQL '$STAGING_EXTRA_NEUTRALIZE_SQL' missing or unreadable" >&2
      exit 1
    fi
    log "Applying extra neutralization SQL from $STAGING_EXTRA_NEUTRALIZE_SQL"
    pg_staging_admin < "$STAGING_EXTRA_NEUTRALIZE_SQL" >/dev/null
  fi

  # 6b. Transfer staging DB and object ownership to STAGING_DB_ROLE (RDS non-superuser safe: GRANT -> ALTER OWNER -> REVOKE)
  pg_staging_admin <<SQL >/dev/null
DO \$\$
DECLARE r record;
BEGIN
  EXECUTE format('GRANT %I TO %I', '$STAGING_DB_ROLE', current_user);
  EXECUTE format('ALTER DATABASE %I OWNER TO %I', '$STAGING_DB', '$STAGING_DB_ROLE');
  EXECUTE format('GRANT ALL ON SCHEMA public TO %I', '$STAGING_DB_ROLE');
  EXECUTE format('ALTER SCHEMA public OWNER TO %I', '$STAGING_DB_ROLE');
  FOR r IN SELECT tablename FROM pg_tables WHERE schemaname = 'public' LOOP
    EXECUTE format('ALTER TABLE public.%I OWNER TO %I', r.tablename, '$STAGING_DB_ROLE');
  END LOOP;
  FOR r IN SELECT sequencename FROM pg_sequences WHERE schemaname = 'public' LOOP
    EXECUTE format('ALTER SEQUENCE public.%I OWNER TO %I', r.sequencename, '$STAGING_DB_ROLE');
  END LOOP;
  FOR r IN SELECT table_name FROM information_schema.views WHERE table_schema = 'public' LOOP
    EXECUTE format('ALTER VIEW public.%I OWNER TO %I', r.table_name, '$STAGING_DB_ROLE');
  END LOOP;
  EXECUTE format('REVOKE %I FROM %I', '$STAGING_DB_ROLE', current_user);
END \$\$;
SQL

  # 7. Build staging odoo.conf using ONLY the dedicated staging DB role & password
  cp "$PROD_DIR/odoo.conf" "$STAGING_WORK_DIR/config/odoo.conf"
  sed -i -E '/^[[:space:]]*(db_user|db_password|db_name|dbfilter|list_db|workers|max_cron_threads|proxy_mode|limit_memory_soft|limit_memory_hard|http_interface|logfile|data_dir|addons_path|s3_attachment_[a-z_]+)[[:space:]]*=/d' "$STAGING_WORK_DIR/config/odoo.conf"
  cat >> "$STAGING_WORK_DIR/config/odoo.conf" <<CONF

; ---- EPHEMERAL STAGING overrides ----
db_user = $STAGING_DB_ROLE
db_password = $stg_db_pass
db_name = $STAGING_DB
dbfilter = ^$STAGING_DB$
list_db = False
proxy_mode = True
workers = $STAGING_WORKERS
max_cron_threads = 0
limit_memory_soft = 536870912
limit_memory_hard = 805306368
http_interface = 0.0.0.0
data_dir = /var/lib/erp
logfile = /var/log/erp/odoo.log
addons_path = /opt/erp/src/odoo/addons,/opt/erp/auto/addons,/opt/erp/custom/src/private,/mnt/extra-addons
s3_attachment_enabled = False
CONF
  chown 1000:1000 "$STAGING_WORK_DIR/config/odoo.conf"
  chmod 600 "$STAGING_WORK_DIR/config/odoo.conf"

  # 8. Build container env file (dedicated staging DB role + Entra SSO + config-listed passthrough keys only)
  local env_file="$STAGING_WORK_DIR/container.env"
  : > "$env_file"
  chmod 600 "$env_file"
  local db_host db_port
  read -r db_host db_port < <(python3 - "$PROD_DIR/.env" "$env_file" "$STAGING_DB" "$STAGING_DB_ROLE" "$stg_db_pass" "$STAGING_DOMAIN" "$STAGING_PASSTHROUGH_ENV_KEYS" <<'PY'
import sys
prod_env, out_env, stg_db, stg_role, stg_pass, stg_domain, passthrough = sys.argv[1:]
kv = {}
for line in open(prod_env, encoding="utf-8"):
    s = line.strip()
    if not s or s.startswith("#") or "=" not in s:
        continue
    k, v = s.split("=", 1)
    kv[k.strip()] = v.strip()

mapping = {
    "HOST": kv.get("DB_HOST", ""),
    "PORT": kv.get("DB_PORT", "5432"),
    "USER": stg_role,
    "PASSWORD": stg_pass,
    "POSTGRES_DB": stg_db,
    "ERPFORGE_ENTRA_TENANT_ID": kv.get("ERPFORGE_ENTRA_TENANT_ID", ""),
    "ERPFORGE_ENTRA_CLIENT_ID": kv.get("ERPFORGE_ENTRA_CLIENT_ID", ""),
    "ERPFORGE_ENTRA_CLIENT_SECRET": kv.get("ERPFORGE_ENTRA_CLIENT_SECRET", ""),
    "ERPFORGE_ENTRA_SSO_ONLY": "true",
    "ERPFORGE_ENTRA_BASE_URL": f"https://{stg_domain}",
    "ERPFORGE_ENVIRONMENT_LABEL": "Staging",
    "ERPFORGE_BLOCK_OUTGOING_MAIL": "true",
}
for extra_key in [k.strip() for k in passthrough.split(",") if k.strip()]:
    if extra_key in kv:
        mapping[extra_key] = kv[extra_key]

with open(out_env, "w", encoding="utf-8") as f:
    for k, v in mapping.items():
        f.write(f"{k}={v}\n")

print(mapping["HOST"], mapping["PORT"])
PY
)

  # 9. Create dedicated IPv6-disabled staging network & install subnet-scoped firewall BEFORE ANY container starts
  local dns_servers
  dns_servers=$(resolve_dns_servers)
  local dns_flags=()
  local dns_ip
  for dns_ip in $dns_servers; do
    dns_flags+=(--dns "$dns_ip")
  done

  ensure_staging_network
  apply_egress_firewall "$db_host" "$db_port" "$dns_servers"

  # 10. Upgrade erpforge_entra_sso inside the isolated staging network (firewall already active)
  log "Upgrading erpforge_entra_sso on $STAGING_DB (isolated on $STAGING_DOCKER_NETWORK)"
  docker run --rm \
    --name "$STAGING_UPGRADE_CONTAINER" \
    --network "$STAGING_DOCKER_NETWORK" \
    "${dns_flags[@]}" \
    --env-file "$env_file" \
    --memory "$STAGING_MEM_LIMIT" \
    -v "$STAGING_FILESTORE_DIR:/var/lib/erp/filestore/$STAGING_DB" \
    -v "$STAGING_WORK_DIR/log:/var/log/erp" \
    -v "$STAGING_WORK_DIR/config/odoo.conf:/etc/erp/odoo.conf:ro" \
    -v "$STAGING_WORK_DIR/addons:/mnt/extra-addons:ro" \
    "$STAGING_IMAGE" \
    odoo -d "$STAGING_DB" -u erpforge_entra_sso --stop-after-init --no-http --max-cron-threads=0 --log-level=warn \
    > "$STAGING_WORK_DIR/log/upgrade-entra.log" 2>&1

  # 11. Start ephemeral staging container on the isolated staging network (firewall already active)
  log "Starting $STAGING_CONTAINER on isolated network $STAGING_DOCKER_NETWORK"
  docker run -d \
    --name "$STAGING_CONTAINER" \
    --restart no \
    --memory "$STAGING_MEM_LIMIT" \
    --network "$STAGING_DOCKER_NETWORK" \
    "${dns_flags[@]}" \
    -p "127.0.0.1:$STAGING_LOCAL_PORT:8069" \
    --env-file "$env_file" \
    -v "$STAGING_FILESTORE_DIR:/var/lib/erp/filestore/$STAGING_DB" \
    -v "$STAGING_WORK_DIR/log:/var/log/erp" \
    -v "$STAGING_WORK_DIR/config/odoo.conf:/etc/erp/odoo.conf:ro" \
    -v "$STAGING_WORK_DIR/addons:/mnt/extra-addons:ro" \
    --health-cmd "curl -fsS http://127.0.0.1:8069/web/login >/dev/null || exit 1" \
    --health-interval 10s \
    --health-timeout 5s \
    --health-retries 18 \
    "$STAGING_IMAGE" \
    odoo > /dev/null

  local st=starting
  for _ in $(seq 1 60); do
    st=$({ docker inspect -f '{{.State.Health.Status}}' "$STAGING_CONTAINER" 2>/dev/null || echo unknown; } | tail -n 1)
    [[ "$st" == healthy ]] && break
    sleep 2
  done

  [[ "$st" == healthy ]] || { echo "ERROR: staging container not healthy ($st)" >&2; exit 1; }

  UP_SUCCEEDED=1
  trap - EXIT ERR
  local elapsed
  elapsed=$(python3 -c "print(round($(date +%s.%N)-$t0, 1))")
  log "Staging ready in ${elapsed}s (health=$st, net=$STAGING_DOCKER_NETWORK, url=https://$STAGING_DOMAIN)"
}

validate_config

exec 9>"$STAGING_LOCK_FILE"
flock -n 9 || { echo "STOP: another staging operation is running" >&2; exit 2; }

case "$ACTION" in
  up) do_up ;;
  down) do_down ;;
  status) do_status ;;
  *) echo "Usage: $0 {up|down|status}" >&2; exit 2 ;;
esac
