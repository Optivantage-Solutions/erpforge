#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Reusable, config-driven on-demand ephemeral staging manager (up | down | status).
# Creates a fresh HIPAA-neutralized copy behind a permanent staging URL using:
#   - a dedicated least-privilege PostgreSQL role (never prod admin creds; refuses to run unless isolated from other DBs)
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
: "${STAGING_ALIAS:=staging-erp}"
: "${STAGING_CADDY_CONTAINER:=erpforge-caddy-1}"
: "${STAGING_FIREWALL_CHECK_INTERVAL:=10}"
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
: "${STAGING_NON_STAGING_DB_CONNECT_ROLES:=}"
: "${STAGING_APP_DB_ROLE:=}"
: "${STAGING_LOCKDOWN_BACKUP_DIR:=}"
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

  if [[ "$STAGING_ENABLE_EGRESS_FIREWALL" != "1" ]]; then
    echo "STOP: staging firewall must remain enabled" >&2
    exit 2
  fi
  if [[ ! "$STAGING_CADDY_CONTAINER" =~ ^[a-zA-Z0-9][a-zA-Z0-9_.-]*$ ]] || [[ "$STAGING_CADDY_CONTAINER" == "$STAGING_CONTAINER" || "$STAGING_CADDY_CONTAINER" == "$STAGING_UPGRADE_CONTAINER" || "$STAGING_CADDY_CONTAINER" == "$PROD_CONTAINER" ]]; then
    echo "STOP: invalid STAGING_CADDY_CONTAINER '$STAGING_CADDY_CONTAINER'" >&2
    exit 2
  fi
  if [[ ! "$STAGING_ALIAS" =~ ^[a-zA-Z0-9][a-zA-Z0-9_.-]*$ ]]; then
    echo "STOP: invalid STAGING_ALIAS '$STAGING_ALIAS'" >&2
    exit 2
  fi
  case "$STAGING_DOCKER_NETWORK" in
    bridge|host|none|erpforge_frontend|erpforge_backend)
      echo "STOP: STAGING_DOCKER_NETWORK must be a dedicated staging network" >&2
      exit 2 ;;
  esac
  if [[ ! "$STAGING_DOCKER_BRIDGE" =~ ^[a-zA-Z0-9_.-]{1,15}$ ]]; then
    echo "STOP: invalid STAGING_DOCKER_BRIDGE '$STAGING_DOCKER_BRIDGE'" >&2
    exit 2
  fi
  if [[ ! "$STAGING_FIREWALL_CHECK_INTERVAL" =~ ^[1-9][0-9]*$ ]]; then
    echo "STOP: STAGING_FIREWALL_CHECK_INTERVAL must be a positive integer" >&2
    exit 2
  fi
  local addresses
  addresses=$(python3 - "$STAGING_DOCKER_SUBNET" <<'PY'
import ipaddress, sys
try:
 n=ipaddress.IPv4Network(sys.argv[1],strict=True)
 if not n.is_private or n.prefixlen > 28:
  raise ValueError("expected a private subnet with at least 16 addresses")
except ValueError as e:
 sys.exit("STOP: invalid STAGING_DOCKER_SUBNET: "+str(e))
print(n[1],n[2],n[3],n[-2])
PY
) || exit 2
  read -r STAGING_DOCKER_GATEWAY STAGING_MAIN_IP STAGING_UPGRADE_IP STAGING_CADDY_IP <<< "$addresses"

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

caddy_network_ip() {
  docker inspect -f "{{with index .NetworkSettings.Networks \"$STAGING_DOCKER_NETWORK\"}}{{.IPAddress}}{{end}}" "$STAGING_CADDY_CONTAINER"
}

ensure_staging_network() {
  if ! docker network inspect "$STAGING_DOCKER_NETWORK" >/dev/null 2>&1; then
    log "Creating dedicated IPv6-disabled staging network $STAGING_DOCKER_NETWORK ($STAGING_DOCKER_SUBNET, bridge $STAGING_DOCKER_BRIDGE)"
    docker network create \
      --driver bridge \
      --ipv6=false \
      --subnet "$STAGING_DOCKER_SUBNET" \
      --gateway "$STAGING_DOCKER_GATEWAY" \
      -o "com.docker.network.bridge.name=$STAGING_DOCKER_BRIDGE" \
      -o "com.docker.network.bridge.enable_icc=false" \
      --label "erpforge.ephemeral-staging=true" \
      "$STAGING_DOCKER_NETWORK" >/dev/null
  fi
  local actual
  actual=$(docker network inspect -f '{{.Driver}}|{{.EnableIPv6}}|{{(index .IPAM.Config 0).Subnet}}|{{index .Options "com.docker.network.bridge.name"}}|{{index .Options "com.docker.network.bridge.enable_icc"}}' "$STAGING_DOCKER_NETWORK")
  if [[ "$actual" != "bridge|false|$STAGING_DOCKER_SUBNET|$STAGING_DOCKER_BRIDGE|false" ]]; then
    echo "ERROR: existing network $STAGING_DOCKER_NETWORK does not match the required isolated IPv4 network ($actual)" >&2
    return 1
  fi
}

connect_caddy() {
  local caddy_ip
  caddy_ip=$(caddy_network_ip)
  if [[ -z "$caddy_ip" ]]; then
    docker network connect --ip "$STAGING_CADDY_IP" "$STAGING_DOCKER_NETWORK" "$STAGING_CADDY_CONTAINER"
    caddy_ip=$(caddy_network_ip)
  fi
  if [[ "$caddy_ip" != "$STAGING_CADDY_IP" ]]; then
    echo "ERROR: Caddy has unexpected address '$caddy_ip' on $STAGING_DOCKER_NETWORK" >&2
    return 1
  fi
}

disconnect_caddy() {
  if docker network inspect "$STAGING_DOCKER_NETWORK" >/dev/null 2>&1 && docker inspect "$STAGING_CADDY_CONTAINER" >/dev/null 2>&1; then
    local attached
    attached=$(docker inspect -f "{{with index .NetworkSettings.Networks \"$STAGING_DOCKER_NETWORK\"}}configured{{end}}" "$STAGING_CADDY_CONTAINER")
    if [[ "$attached" == configured ]]; then
      docker network disconnect -f "$STAGING_DOCKER_NETWORK" "$STAGING_CADDY_CONTAINER" >/dev/null
    fi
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
  # Caddy may initiate connections only to the staging web and websocket ports.
  # Its other traffic retains Docker's normal rules so live websites keep working.
  local port
  for port in 8069 8072; do
    iptables -A "$STAGING_IPTABLES_CHAIN" -s "$STAGING_CADDY_IP/32" -d "$STAGING_MAIN_IP/32" -i "$STAGING_DOCKER_BRIDGE" -o "$STAGING_DOCKER_BRIDGE" -p tcp --dport "$port" -j ACCEPT
  done
  iptables -A "$STAGING_IPTABLES_CHAIN" -s "$STAGING_CADDY_IP/32" -i "$STAGING_DOCKER_BRIDGE" -o "$STAGING_DOCKER_BRIDGE" -j DROP
  iptables -A "$STAGING_IPTABLES_CHAIN" -s "$STAGING_CADDY_IP/32" -i "$STAGING_DOCKER_BRIDGE" -j RETURN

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
  iptables -I DOCKER-USER 1 -i "$STAGING_DOCKER_BRIDGE" -j "$STAGING_IPTABLES_CHAIN"

  # --- 2. Host-protection chain (INPUT) blocking staging-to-host traffic (bridge gateway, host services) ---
  iptables -N "$STAGING_IPTABLES_INPUT_CHAIN"
  iptables -A "$STAGING_IPTABLES_INPUT_CHAIN" -s "$STAGING_CADDY_IP/32" -i "$STAGING_DOCKER_BRIDGE" -j RETURN
  iptables -A "$STAGING_IPTABLES_INPUT_CHAIN" -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
  iptables -A "$STAGING_IPTABLES_INPUT_CHAIN" -j DROP
  iptables -I INPUT 1 -i "$STAGING_DOCKER_BRIDGE" -j "$STAGING_IPTABLES_INPUT_CHAIN"
  iptables -I INPUT 1 -s "$STAGING_DOCKER_SUBNET" -j "$STAGING_IPTABLES_INPUT_CHAIN"

  {
    echo "-A DOCKER-USER -s $STAGING_DOCKER_SUBNET -j $STAGING_IPTABLES_CHAIN"
    echo "-A DOCKER-USER -i $STAGING_DOCKER_BRIDGE -j $STAGING_IPTABLES_CHAIN"
    echo "-A INPUT -i $STAGING_DOCKER_BRIDGE -j $STAGING_IPTABLES_INPUT_CHAIN"
    echo "-A INPUT -s $STAGING_DOCKER_SUBNET -j $STAGING_IPTABLES_INPUT_CHAIN"
    iptables -S "$STAGING_IPTABLES_CHAIN" | grep '^-A '
    iptables -S "$STAGING_IPTABLES_INPUT_CHAIN" | grep '^-A '
  } > "$STAGING_WORK_DIR/firewall.expected"
  check_firewall quiet
  log "Applied subnet-scoped staging firewall for $STAGING_DOCKER_SUBNET / $STAGING_DOCKER_BRIDGE (IMDS & host INPUT blocked; egress limited to DNS[$dns_servers], DB:$db_port, Entra HTTPS)"
}

check_firewall() {
  local mode="${1:-quiet}"
  local actual="" chain rules missing=0 required
  for chain in FORWARD DOCKER-USER INPUT "$STAGING_IPTABLES_CHAIN" "$STAGING_IPTABLES_INPUT_CHAIN"; do
    rules=$(iptables -S "$chain" 2>/dev/null || true)
    actual+="$rules"$'\n'
    if [[ "$mode" == report ]]; then
      case "$chain" in
        FORWARD) printf '%s\n' "$rules" | grep -- '-j DOCKER-USER' || true ;;
        DOCKER-USER|INPUT)
          printf '%s\n' "$rules" | awk -v a="$STAGING_IPTABLES_CHAIN" -v b="$STAGING_IPTABLES_INPUT_CHAIN" '$NF==a || $NF==b' ;;
        *) [[ -z "$rules" ]] || printf '%s\n' "$rules" ;;
      esac
    fi
  done

  required=$(cat <<REQ
-A FORWARD -j DOCKER-USER
-A DOCKER-USER -s $STAGING_DOCKER_SUBNET -j $STAGING_IPTABLES_CHAIN
-A DOCKER-USER -i $STAGING_DOCKER_BRIDGE -j $STAGING_IPTABLES_CHAIN
-A INPUT -i $STAGING_DOCKER_BRIDGE -j $STAGING_IPTABLES_INPUT_CHAIN
-A INPUT -s $STAGING_DOCKER_SUBNET -j $STAGING_IPTABLES_INPUT_CHAIN
-A $STAGING_IPTABLES_CHAIN -j DROP
-A $STAGING_IPTABLES_INPUT_CHAIN -j DROP
REQ
)
  if [[ -s "$STAGING_WORK_DIR/firewall.expected" ]]; then
    required+="
"
    required+=$(cat "$STAGING_WORK_DIR/firewall.expected")
  else
    echo "ERROR: no recorded firewall rules" >&2
    missing=1
  fi

  if ! printf '%s\n' "$actual" | python3 -c '
import sys
actual=set(sys.stdin.read().splitlines())
missing=[]
for line in sys.argv[1].splitlines():
 if line and line not in actual and line not in missing:
  missing.append(line)
for line in missing:
 print("ERROR: missing firewall rule: "+line,file=sys.stderr)
sys.exit(1 if missing else 0)
' "$required"; then
    missing=1
  fi

  if [[ -s "$STAGING_WORK_DIR/firewall.expected" ]]; then
    for chain in "$STAGING_IPTABLES_CHAIN" "$STAGING_IPTABLES_INPUT_CHAIN"; do
      if [[ "$(grep -F -- "-A $chain " "$STAGING_WORK_DIR/firewall.expected" || true)" != "$(printf '%s\n' "$actual" | grep -F -- "-A $chain " || true)" ]]; then
        echo "ERROR: firewall chain $chain differs from the installed rules" >&2
        missing=1
      fi
    done
  fi
  if (( missing )); then
    [[ "$mode" != report ]] || echo "firewall=missing"
    return 1
  fi
  [[ "$mode" != report ]] || echo "firewall=ok"
  return 0
}

stop_unprotected_staging() {
  local c running
  for c in "$STAGING_UPGRADE_CONTAINER" "$STAGING_CONTAINER"; do
    running=$(docker inspect -f '{{.State.Running}}' "$c" 2>/dev/null || echo false)
    if [[ "$running" == true ]]; then
      echo "ERROR: firewall protection is missing; stopping $c" >&2
      docker stop -t 5 "$c" >/dev/null 2>&1 || true
      running=$(docker inspect -f '{{.State.Running}}' "$c" 2>/dev/null || echo false)
      if [[ "$running" == true ]]; then
        docker kill "$c" >/dev/null 2>&1 || true
        running=$(docker inspect -f '{{.State.Running}}' "$c" 2>/dev/null || echo false)
      fi
      [[ "$running" != true ]] || echo "ERROR: could not stop unprotected container $c" >&2
    fi
  done
  return 1
}

enforce_firewall() {
  check_firewall "${1:-quiet}" || stop_unprotected_staging
}

watchdog_pid() {
  local f="$STAGING_WORK_DIR/firewall-watch.pid" pid
  [[ -f "$f" ]] || return 1
  pid=$(cat "$f")
  [[ "$pid" =~ ^[0-9]+$ && -r "/proc/$pid/cmdline" ]] || return 1
  kill -0 "$pid" 2>/dev/null || return 1
  tr '\0' '\n' < "/proc/$pid/cmdline" 2>/dev/null | grep -Fxq _firewall-watch || return 1
  echo "$pid"
}

start_watchdog() {
  local self config pid
  self=$(readlink -f "${BASH_SOURCE[0]}")
  config=$(readlink -f "$CONFIG_FILE")
  mkdir -p "$STAGING_WORK_DIR/log"
  ERPFORGE_STAGING_CONF="$config" setsid nohup bash "$self" _firewall-watch \
    </dev/null >>"$STAGING_WORK_DIR/log/firewall-watch.log" 2>&1 9>&- &
  pid=$!
  echo "$pid" > "$STAGING_WORK_DIR/firewall-watch.pid"
  sleep 0.2
  if ! watchdog_pid >/dev/null; then
    echo "ERROR: firewall watchdog failed to start" >&2
    return 1
  fi
}

stop_watchdog() {
  local pid state _
  if pid=$(watchdog_pid); then
    kill -TERM -- "-$pid" 2>/dev/null || kill -TERM "$pid" 2>/dev/null || true
    for _ in $(seq 1 20); do
      state=$(awk '{print $3}' "/proc/$pid/stat" 2>/dev/null || true)
      [[ -n "$state" && "$state" != Z ]] || break
      sleep 0.1
    done
    if watchdog_pid >/dev/null; then
      kill -KILL -- "-$pid" 2>/dev/null || true
    fi
  fi
  if [[ -f "$STAGING_WORK_DIR/firewall-watch.pid" ]]; then
    rm -f -- "$STAGING_WORK_DIR/firewall-watch.pid"
  fi
}

do_firewall_watch() {
  set +e
  while sleep "$STAGING_FIREWALL_CHECK_INTERVAL"; do
    [[ -d "$STAGING_WORK_DIR" ]] || exit 0
    if ! check_firewall quiet; then
      # Teardown removes containers before removing firewall rules.
      stop_unprotected_staging
      exit 1
    fi
    # Docker may recreate Caddy during a deployment. Restore only its attachment.
    if docker inspect "$STAGING_CONTAINER" >/dev/null 2>&1; then
      if [[ "$(caddy_network_ip 2>/dev/null || true)" != "$STAGING_CADDY_IP" ]]; then
        # Avoid racing with an exclusive up/down operation.
        if exec 8>"$STAGING_LOCK_FILE"; then
          if flock -n 8; then
            if docker inspect "$STAGING_CONTAINER" >/dev/null 2>&1 && docker network inspect "$STAGING_DOCKER_NETWORK" >/dev/null 2>&1; then
              connect_caddy >/dev/null 2>&1 || echo "WARNING: could not reconnect Caddy to staging network" >&2
            fi
            flock -u 8
          fi
          exec 8>&-
        fi
      fi
    fi
  done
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

  local remaining
  # 1. Keep the watchdog running while removing staging containers.
  docker rm -f "$STAGING_UPGRADE_CONTAINER" >/dev/null 2>&1 || true
  docker rm -f "$STAGING_CONTAINER" >/dev/null 2>&1 || true
  if docker inspect "$STAGING_CONTAINER" >/dev/null 2>&1 || docker inspect "$STAGING_UPGRADE_CONTAINER" >/dev/null 2>&1; then
    echo "ERROR: refusing to remove firewall rules while a staging container still exists" >&2
    return 1
  fi
  # A failed inspect can also mean Docker itself is unavailable. Require a successful listing.
  if ! remaining=$(docker ps -a --format '{{.Names}}'); then
    echo "ERROR: could not confirm staging containers are removed; retaining watchdog and firewall rules" >&2
    return 1
  fi
  if grep -Fxq -e "$STAGING_CONTAINER" -e "$STAGING_UPGRADE_CONTAINER" <<<"$remaining"; then
    echo "ERROR: refusing to remove firewall rules while a staging container still exists" >&2
    return 1
  fi
  stop_watchdog

  # 2. Only after containers are confirmed gone, disconnect Caddy and remove firewall rules and network.
  if ! disconnect_caddy; then
    echo "ERROR: could not disconnect Caddy from the staging network; retaining firewall rules" >&2
    return 1
  fi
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
  local running health db_exists role_exists fs_exists net_exists fw_rc=0
  if docker inspect "$STAGING_CONTAINER" >/dev/null 2>&1 || docker inspect "$STAGING_UPGRADE_CONTAINER" >/dev/null 2>&1 || docker network inspect "$STAGING_DOCKER_NETWORK" >/dev/null 2>&1; then
    if enforce_firewall report; then
      if watchdog_pid >/dev/null; then
        echo "firewall_watchdog=running"
      else
        echo "firewall_watchdog=stopped"
        local c active=0
        for c in "$STAGING_CONTAINER" "$STAGING_UPGRADE_CONTAINER"; do
          [[ "$(docker inspect -f '{{.State.Running}}' "$c" 2>/dev/null || true)" != true ]] || active=1
        done
        if (( active )); then
          echo "ERROR: firewall watchdog is not running" >&2
          stop_unprotected_staging || true
          fw_rc=1
        fi
      fi
    else
      fw_rc=1
    fi
  else
    echo "firewall=inactive (no staging copy)"
  fi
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
  echo "proxy=$STAGING_CADDY_CONTAINER address=$(caddy_network_ip 2>/dev/null || true) upstream=$STAGING_ALIAS:8069,$STAGING_ALIAS:8072"
  echo "database=$STAGING_DB exists=$db_exists role=$STAGING_DB_ROLE role_exists=$role_exists"
  echo "filestore=$STAGING_FILESTORE_DIR exists=$fs_exists"
  return "$fw_rc"
}

# One-time administrative permission change. Never called by up, down, or status.
lockdown_sql() {
  local roles sql configured
  configured="$STAGING_NON_STAGING_DB_CONNECT_ROLES"
  if [[ -n "$STAGING_APP_DB_ROLE" ]]; then
    configured="$STAGING_APP_DB_ROLE,$STAGING_NON_STAGING_DB_CONNECT_ROLES"
  fi
  roles=$(python3 - "$configured" "$STAGING_DB_ROLE" <<'PY'
import re, sys
roles=list(dict.fromkeys(r.strip() for r in sys.argv[1].split(",") if r.strip()))
for r in roles:
 if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]{0,62}",r) or r.upper()=="PUBLIC" or r==sys.argv[2]:
  sys.exit(f"STOP: invalid role name in STAGING_APP_DB_ROLE or STAGING_NON_STAGING_DB_CONNECT_ROLES: {r}")
print(", ".join("'"+r+"'" for r in roles))
PY
) || return 2
  sql=$(cat <<'SQL'
BEGIN;
DO $$
DECLARE
  db_rec record;
  legit_role text;
  legit_roles text[];
BEGIN
  legit_roles := ARRAY[current_user::text__EXTRA_ROLES__];
  FOREACH legit_role IN ARRAY legit_roles LOOP
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = legit_role) THEN
      RAISE EXCEPTION 'Configured database role % does not exist', legit_role;
    END IF;
  END LOOP;
  FOR db_rec IN
    SELECT datname, pg_get_userbyid(datdba) AS owner, datdba
    FROM pg_database
    WHERE datallowconn
      AND datname <> '__STAGING_DB__'
      AND datname <> 'rdsadmin'
    ORDER BY datname
  LOOP
    -- PostgreSQL can merely warn when a non-owner tries to revoke privileges.
    IF NOT (SELECT rolsuper FROM pg_roles WHERE rolname = current_user)
       AND NOT pg_has_role(current_user, db_rec.datdba, 'USAGE') THEN
      RAISE EXCEPTION 'Cannot change connection permissions on database % (owner %)', db_rec.datname, db_rec.owner;
    END IF;
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO %I', db_rec.datname, db_rec.owner);
    FOREACH legit_role IN ARRAY legit_roles LOOP
      EXECUTE format('GRANT CONNECT ON DATABASE %I TO %I', db_rec.datname, legit_role);
      IF legit_role <> current_user AND legit_role <> db_rec.owner THEN
        EXECUTE format('GRANT TEMP ON DATABASE %I TO %I', db_rec.datname, legit_role);
      END IF;
    END LOOP;
    EXECUTE format('REVOKE CONNECT, TEMP ON DATABASE %I FROM PUBLIC', db_rec.datname);
  END LOOP;
END $$;
COMMIT;
SQL
)
  if [[ -n "$roles" ]]; then
    sql=${sql//__EXTRA_ROLES__/, $roles}
  else
    sql=${sql//__EXTRA_ROLES__/}
  fi
  sql=${sql//__STAGING_DB__/$STAGING_DB}
  printf '%s\n' "$sql"
}

# Read-only catalog snapshot, used by check, apply, verify and rollback.
lockdown_snapshot() {
  pg_admin <<SQL
-- erpforge-lockdown-snapshot
SELECT json_build_object(
 'name', d.datname,
 'oid', d.oid,
 'owner', pg_get_userbyid(d.datdba),
 'datacl', d.datacl::text,
 'can_change', ((SELECT rolsuper FROM pg_roles WHERE rolname = current_user)
                OR pg_has_role(current_user, d.datdba, 'USAGE')),
 'current_user', current_user,
 'acl', coalesce((
   SELECT json_agg(json_build_object(
     'grantee', CASE WHEN x.grantee = 0 THEN NULL ELSE pg_get_userbyid(x.grantee) END,
     'privilege', x.privilege_type,
     'grantable', x.is_grantable)
     ORDER BY x.grantee, x.privilege_type)
   FROM aclexplode(coalesce(d.datacl, acldefault('d', d.datdba))) x
 ), '[]'::json),
 'roles', coalesce((
   SELECT json_object_agg(r.rolname, json_build_object(
     'connect', has_database_privilege(r.oid, d.oid, 'CONNECT'),
     'temp', has_database_privilege(r.oid, d.oid, 'TEMPORARY')))
   FROM pg_roles r WHERE r.rolcanlogin OR r.rolname = current_user
     OR r.rolname = NULLIF('$STAGING_APP_DB_ROLE','')
     OR r.rolname = ANY(string_to_array(replace('$STAGING_NON_STAGING_DB_CONNECT_ROLES',' ',''),','))
 ), '{}'::json)
)::text
FROM pg_database d
WHERE d.datallowconn
  AND d.datname <> '$STAGING_DB'
  AND d.datname <> 'rdsadmin'
ORDER BY d.datname;
SQL
}

lockdown_helper() {
  # The heredoc supplies the program on stdin; keep catalog data on fd 3.
  python3 - "$@" 3<&0 <<'PY'
import datetime, json, os, sys
from pathlib import Path

mode=sys.argv[1]
args=sys.argv[2:]
directory=Path(os.environ["STAGING_LOCKDOWN_BACKUP_DIR"])
latest=directory/"latest"
app=os.environ.get("STAGING_APP_DB_ROLE","")
extras=[r.strip() for r in os.environ.get("STAGING_NON_STAGING_DB_CONNECT_ROLES","").split(",") if r.strip()]
staging=os.environ["STAGING_DB_ROLE"]
prod=os.environ["PROD_DB"]

def fail(msg):
 print("ERROR: "+msg,file=sys.stderr)
 sys.exit(1)

def current():
 try:
  with os.fdopen(3) as source:
   rows=[json.loads(l) for l in source.read().splitlines() if l.strip()]
  if not isinstance(rows,list) or any(not isinstance(r,dict) or "acl" not in r for r in rows):
   raise ValueError()
  return rows
 except Exception:
  fail("could not read database permissions")

def problems(db):
 out=[]
 publics={a["privilege"] for a in db["acl"] if a["grantee"] is None}
 if "CONNECT" in publics:out.append("PUBLIC can connect")
 if "TEMPORARY" in publics:out.append("PUBLIC can create temporary tables")
 roles=db.get("roles",{})
 for r in [app or db["current_user"],db["owner"]]+extras:
  if not roles.get(r,{}).get("connect",False):
   out.append(f"{r} cannot connect")
 if app and not roles.get(app,{}).get("temp",False):
  out.append(f"{app} cannot create temporary tables")
 if roles.get(staging,{}).get("connect",False):
  out.append(f"staging role {staging} can connect")
 if not db["can_change"]:
  out.append(f"current administrator cannot change permissions (owner {db['owner']})")
 return out

def write_private(path,text):
 fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600)
 with os.fdopen(fd,"w") as f:f.write(text)
 os.chmod(path,0o600)

def load(path):
 try:
  d=json.loads(Path(path).read_text())
 except Exception:
  fail(f"could not read rollback snapshot {path}")
 if d.get("format")!=1 or d.get("prod_db")!=prod or not isinstance(d.get("databases"),list):
  fail("rollback snapshot does not belong to this database server configuration")
 return d

def select(path=None):
 if path:return Path(path)
 if not latest.is_file():fail(f"no rollback snapshot in {directory}")
 name=latest.read_text().strip()
 if not name or Path(name).name!=name:fail("invalid latest rollback snapshot pointer")
 return directory/name

def restored(path):
 return Path(str(path)+".restored")

if mode in ("check","verify"):
 rows=current()
 bad=0
 for db in rows:
  p=problems(db)
  if p:
   bad+=1
   print(f"{db['name']}\tOPEN\t"+"; ".join(p))
  else:
   print(f"{db['name']}\tLOCKED")
 if mode=="check":
  for db in rows:
   legitimate={app or db["current_user"],db["owner"],*extras}
   public=any(a["grantee"] is None and a["privilege"]=="CONNECT" for a in db["acl"])
   for r,v in sorted(db.get("roles",{}).items()):
    if not public and r not in legitimate and r!=staging and v["connect"]:
     print(f"{db['name']}\tNOTE\tadditional role {r} can connect")
 if mode=="verify" and (bad or not rows):
  sys.exit(1)

elif mode=="save":
 rows=current()
 if not rows:fail("no databases found; nothing was changed")
 for db in rows:
  if not db["can_change"]:
   fail(f"cannot change permissions on database {db['name']} (owner {db['owner']}); nothing was changed")
 directory.mkdir(parents=True,exist_ok=True,mode=0o700)
 os.chmod(directory,0o700)
 previous=None
 if latest.is_file():
  p=select()
  if not restored(p).exists():
   previous=load(p)
 if previous is not None:
  if all(not problems(db) for db in rows):
   print(str(select()))
   sys.exit(0)
  known={db["name"]:db for db in previous["databases"]}
  merged=[]
  for db in rows:
   old=known.get(db["name"])
   merged.append(old if old is not None and old["oid"]==db["oid"] else db)
  for name,old in known.items():
   if name not in {db["name"] for db in rows}:
    merged.append(old)
  rows=merged
 now=datetime.datetime.now(datetime.timezone.utc)
 stamp=now.strftime("%Y%m%dT%H%M%S%fZ")
 path=directory/f"db-lockdown-{stamp}.json"
 data={"format":1,"created_at":now.isoformat(),"prod_db":prod,"databases":rows}
 write_private(path,json.dumps(data,indent=2)+"\n")
 tmp=directory/".latest.tmp"
 write_private(tmp,path.name+"\n")
 os.replace(tmp,latest)
 print(str(path))

elif mode=="rollback-sql":
 path=select(args[0] if args else None)
 saved=load(path)
 payload=json.dumps(saved["databases"],separators=(",",":"))
 literal="'"+payload.replace("'","''")+"'"
 tag="$erpforge_rollback$"
 while tag in literal:tag=tag[:-1]+"x$"
 print("BEGIN;\nDO "+tag+"\nDECLARE\n saved jsonb := "+literal+"""::jsonb;
 item jsonb;
 a jsonb;
 db record;
 cur record;
 g oid;
 gsql text;
BEGIN
 FOR item IN SELECT value FROM jsonb_array_elements(saved) LOOP
   SELECT d.oid, d.datdba, d.datacl INTO db FROM pg_database d WHERE d.datname = item->>'name';
   IF NOT FOUND THEN
     -- A database removed after the lockdown cannot be restored; nothing to do.
     CONTINUE;
   END IF;
   IF db.oid::bigint <> (item->>'oid')::bigint OR pg_get_userbyid(db.datdba) <> item->>'owner' THEN
     RAISE EXCEPTION 'Rollback database % has changed identity or owner', item->>'name';
   END IF;
   IF NOT (SELECT rolsuper FROM pg_roles WHERE rolname=current_user)
      AND NOT pg_has_role(current_user,db.datdba,'USAGE') THEN
     RAISE EXCEPTION 'Cannot restore permissions on database %', item->>'name';
   END IF;

   FOR cur IN
     SELECT x.grantee, x.privilege_type, x.is_grantable
     FROM aclexplode(coalesce(db.datacl,acldefault('d',db.datdba))) x
   LOOP
     gsql := CASE WHEN cur.grantee=0 THEN 'PUBLIC' ELSE quote_ident(pg_get_userbyid(cur.grantee)) END;
     SELECT value INTO a FROM jsonb_array_elements(item->'acl')
       WHERE coalesce(value->>'grantee','') = CASE WHEN cur.grantee=0 THEN '' ELSE pg_get_userbyid(cur.grantee) END
         AND value->>'privilege'=cur.privilege_type;
     IF NOT FOUND THEN
       EXECUTE format('REVOKE %s ON DATABASE %I FROM %s',cur.privilege_type,item->>'name',gsql);
     ELSIF cur.is_grantable AND NOT (a->>'grantable')::boolean THEN
       EXECUTE format('REVOKE GRANT OPTION FOR %s ON DATABASE %I FROM %s',cur.privilege_type,item->>'name',gsql);
     END IF;
   END LOOP;

   FOR a IN SELECT value FROM jsonb_array_elements(item->'acl') LOOP
     IF a->>'grantee' IS NULL THEN
       g := 0; gsql := 'PUBLIC';
     ELSE
       SELECT r.oid INTO g FROM pg_roles r WHERE r.rolname=a->>'grantee';
       IF NOT FOUND THEN RAISE EXCEPTION 'Rollback role % no longer exists',a->>'grantee'; END IF;
       gsql := quote_ident(a->>'grantee');
     END IF;
     IF NOT EXISTS (
       SELECT 1 FROM pg_database d,
         LATERAL aclexplode(coalesce(d.datacl,acldefault('d',d.datdba))) x
       WHERE d.oid=db.oid AND x.grantee=g AND x.privilege_type=a->>'privilege'
         AND (x.is_grantable OR NOT (a->>'grantable')::boolean)
     ) THEN
       EXECUTE format('GRANT %s ON DATABASE %I TO %s%s',a->>'privilege',item->>'name',gsql,
         CASE WHEN (a->>'grantable')::boolean THEN ' WITH GRANT OPTION' ELSE '' END);
     END IF;
   END LOOP;
 END LOOP;
END """+tag+";\nCOMMIT;")

elif mode=="mark-restored":
 path=select(args[0] if args else None)
 write_private(restored(path),"restored\n")
elif mode=="select":
 print(str(select(args[0] if args else None)))
else:
 fail("unknown lockdown helper mode")
PY
}

do_lockdown_db() {
  local sql rows snapshot
  local usage="STOP: lockdown-db changes connection permissions on non-staging databases. Use --check, --dry-run, --verify, --confirm-approved-lockdown, --rollback-dry-run [snapshot], or --rollback --confirm-approved-rollback [snapshot] after approval."
  if [[ $# -lt 2 ]]; then
    echo "$usage" >&2
    return 2
  fi
  if [[ -n "$STAGING_APP_DB_ROLE" ]]; then
    if [[ ! "$STAGING_APP_DB_ROLE" =~ ^[a-zA-Z_][a-zA-Z0-9_]{0,62}$ ]] || [[ "$STAGING_APP_DB_ROLE" == "$STAGING_DB_ROLE" ]] || [[ "$(printf '%s' "$STAGING_APP_DB_ROLE" | tr '[:lower:]' '[:upper:]')" == "PUBLIC" ]]; then
      echo "STOP: invalid role name in STAGING_APP_DB_ROLE: $STAGING_APP_DB_ROLE" >&2
      return 2
    fi
  fi
  export STAGING_APP_DB_ROLE STAGING_NON_STAGING_DB_CONNECT_ROLES STAGING_DB_ROLE PROD_DIR PROD_DB
  if [[ -z "$STAGING_LOCKDOWN_BACKUP_DIR" ]]; then
    STAGING_LOCKDOWN_BACKUP_DIR="$PROD_DIR/backups/db-lockdown"
  fi
  export STAGING_LOCKDOWN_BACKUP_DIR

  case "$2" in
    --rollback-dry-run)
      [[ $# -le 3 ]] || { echo "$usage" >&2; return 2; }
      shift 2
      lockdown_helper rollback-sql "$@"
      ;;
    --rollback)
      if [[ $# -lt 3 || $# -gt 4 || "$3" != "--confirm-approved-rollback" ]]; then
        echo "$usage" >&2
        return 2
      fi
      shift 3
      snapshot=$(lockdown_helper select "$@") || return 1
      sql=$(lockdown_helper rollback-sql "$snapshot") || return 1
      printf '%s\n' "$sql" | pg_admin >/dev/null || return 1
      lockdown_helper mark-restored "$snapshot" || return 1
      log "Database connection permissions restored from $snapshot"
      ;;
    --check|--verify)
      [[ $# -eq 2 ]] || { echo "$usage" >&2; return 2; }
      lockdown_sql >/dev/null || return $?
      rows=$(lockdown_snapshot) || { echo "ERROR: could not read database permissions" >&2; return 1; }
      if [[ "$2" == "--check" ]]; then
        printf '%s\n' "$rows" | lockdown_helper check
      else
        printf '%s\n' "$rows" | lockdown_helper verify
      fi
      ;;
    --dry-run)
      [[ $# -eq 2 ]] || { echo "$usage" >&2; return 2; }
      lockdown_sql
      ;;
    --confirm-approved-lockdown)
      [[ $# -eq 2 ]] || { echo "$usage" >&2; return 2; }
      sql=$(lockdown_sql) || return $?
      rows=$(lockdown_snapshot) || { echo "ERROR: could not save database permissions; nothing was changed" >&2; return 1; }
      snapshot=$(printf '%s\n' "$rows" | lockdown_helper save) || return 1
      printf '%s\n' "$sql" | pg_admin >/dev/null || {
        echo "ERROR: database lockdown failed; rollback snapshot: $snapshot" >&2
        return 1
      }
      rows=$(lockdown_snapshot) || return 1
      printf '%s\n' "$rows" | lockdown_helper verify || {
        echo "ERROR: database lockdown verification failed; rollback snapshot: $snapshot" >&2
        return 1
      }
      log "One-time database connection lockdown completed; rollback snapshot: $snapshot"
      ;;
    *)
      echo "$usage" >&2
      return 2 ;;
  esac
}

# Read-only preflight: refuse before replacing an existing staging copy or dumping production.
preflight_db_permissions() {
  local public_dbs existing_role existing_leaks=""
  public_dbs=$(pg_admin <<SQL
SELECT DISTINCT d.datname
FROM pg_database d
CROSS JOIN LATERAL aclexplode(COALESCE(d.datacl, acldefault('d', d.datdba))) a
WHERE d.datallowconn
  AND d.datname <> '$STAGING_DB'
  AND a.grantee = 0
  AND a.privilege_type = 'CONNECT'
ORDER BY d.datname;
SQL
) || { echo "ERROR: could not check public database permissions" >&2; return 1; }
  existing_role=$(echo "SELECT count(*) FROM pg_roles WHERE rolname = '$STAGING_DB_ROLE';" | pg_admin) || { echo "ERROR: could not check the staging database role" >&2; return 1; }
  if [[ "$existing_role" != 0 ]]; then
    existing_leaks=$(pg_admin <<SQL
SELECT datname FROM pg_database
WHERE datallowconn AND datname <> '$STAGING_DB'
  AND has_database_privilege('$STAGING_DB_ROLE', datname, 'CONNECT')
ORDER BY datname;
SQL
) || { echo "ERROR: could not check staging database permissions" >&2; return 1; }
  fi
  if [[ -n "$public_dbs$existing_leaks" ]]; then
    echo "ERROR: staging could connect to non-staging database(s): $(printf '%s\n%s\n' "$public_dbs" "$existing_leaks" | sed '/^$/d' | sort -u | paste -sd, -)" >&2
    echo "Run the separate, approved one-time command: $0 lockdown-db --confirm-approved-lockdown" >&2
    return 1
  fi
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

  preflight_db_permissions || exit 1
  if [[ "$(docker inspect -f '{{.State.Running}}' "$STAGING_CADDY_CONTAINER" 2>/dev/null || true)" != true ]]; then
    echo "ERROR: Caddy container $STAGING_CADDY_CONTAINER is not running" >&2
    exit 1
  fi

  if docker inspect "$STAGING_CONTAINER" >/dev/null 2>&1     || docker inspect "$STAGING_UPGRADE_CONTAINER" >/dev/null 2>&1     || [[ "$(echo "SELECT count(*) FROM pg_database WHERE datname = '$STAGING_DB';" | pg_admin)" != "0" ]]; then
    log "Existing ephemeral staging copy detected; tearing it down first"
    do_down
  fi

  UP_SUCCEEDED=0
  trap cleanup_failed_up EXIT ERR

  mkdir -p "$STAGING_ROOT" "$STAGING_WORK_DIR" "$STAGING_WORK_DIR/config" "$STAGING_WORK_DIR/addons" "$STAGING_WORK_DIR/log"
  mkdir -p "$(dirname "$STAGING_FILESTORE_DIR")" "$STAGING_FILESTORE_DIR"

  # 1. Read-only dump of live DB
  local dump="$STAGING_WORK_DIR/prod.dump"
  log "Taking read-only pg_dump of $PROD_DB"
  docker exec -e PGOPTIONS='-c default_transaction_read_only=on' "$PROD_CONTAINER" \
    sh -c 'umask 077; PGPASSWORD="$PASSWORD" exec nice -n 15 pg_dump -h "$HOST" -U "$USER" -d "$1" --no-owner --no-privileges -Fc' _ "$PROD_DB" > "$dump"
  chmod 600 "$dump"
  log "Dump size: $(du -h "$dump" | cut -f1)"

  # 2. Create dedicated least-privilege staging DB role and verify isolation from other DBs
  local stg_db_pass
  stg_db_pass=$(python3 -c 'import secrets; print(secrets.token_hex(24))')
  log "Creating dedicated least-privilege DB role $STAGING_DB_ROLE and database $STAGING_DB"

  pg_admin <<SQL >/dev/null
DROP ROLE IF EXISTS "$STAGING_DB_ROLE";
CREATE ROLE "$STAGING_DB_ROLE" WITH LOGIN PASSWORD '$stg_db_pass' NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;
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
    echo "Database permissions are changed only by the separate approved lockdown-db command." >&2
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
DO \$\$ BEGIN
  IF to_regclass('public.ir_act_server') IS NOT NULL THEN
    UPDATE ir_act_server SET webhook_url='neutralization - disable webhook' WHERE state='webhook';
  END IF;
  IF to_regclass('public.mail_push') IS NOT NULL THEN
    DELETE FROM mail_push;
  END IF;
  IF to_regclass('public.mail_push_device') IS NOT NULL THEN
    DELETE FROM mail_push_device;
  END IF;
  IF to_regclass('public.iap_account') IS NOT NULL THEN
    UPDATE iap_account SET account_token='dummy_value+disabled';
  END IF;
END \$\$;

DELETE FROM ir_config_parameter WHERE key IN (
  'mail.web_push_vapid_private_key', 'mail.web_push_vapid_public_key', 'mail.sfu_server_key',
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

UPDATE res_company SET report_footer = jsonb_build_object('en_US', 'STAGING — NOT LIVE') WHERE true;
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
; Odoo checks DB existence via db_system (default 'postgres'); the CONNECT
; lockdown blocks the staging role there, so point it at the staging DB.
db_system = $STAGING_DB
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
  start_watchdog
  enforce_firewall quiet || exit 1

  # 10. Upgrade erpforge_entra_sso inside the isolated staging network (firewall already active)
  log "Upgrading erpforge_entra_sso on $STAGING_DB (isolated on $STAGING_DOCKER_NETWORK)"
  docker run --rm \
    --name "$STAGING_UPGRADE_CONTAINER" \
    --network "$STAGING_DOCKER_NETWORK" \
    --ip "$STAGING_UPGRADE_IP" \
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

  enforce_firewall quiet || exit 1

  # 11. Start ephemeral staging container on the isolated staging network (firewall already active)
  log "Starting $STAGING_CONTAINER on isolated network $STAGING_DOCKER_NETWORK"
  docker run -d \
    --name "$STAGING_CONTAINER" \
    --restart no \
    --memory "$STAGING_MEM_LIMIT" \
    --network "$STAGING_DOCKER_NETWORK" \
    --ip "$STAGING_MAIN_IP" \
    --network-alias "$STAGING_ALIAS" \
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
    enforce_firewall quiet || exit 1
    st=$({ docker inspect -f '{{.State.Health.Status}}' "$STAGING_CONTAINER" 2>/dev/null || echo unknown; } | tail -n 1)
    [[ "$st" == healthy ]] && break
    sleep 2
  done

  [[ "$st" == healthy ]] || { echo "ERROR: staging container not healthy ($st)" >&2; exit 1; }

  enforce_firewall quiet || exit 1
  connect_caddy

  UP_SUCCEEDED=1
  trap - EXIT ERR
  local elapsed
  elapsed=$(python3 -c "print(round($(date +%s.%N)-$t0, 1))")
  log "Staging ready in ${elapsed}s (health=$st, net=$STAGING_DOCKER_NETWORK, url=https://$STAGING_DOMAIN)"
}

validate_config

if [[ "$ACTION" == _firewall-watch ]]; then
  do_firewall_watch
  exit $?
fi

exec 9>"$STAGING_LOCK_FILE"
flock -n 9 || { echo "STOP: another staging operation is running" >&2; exit 2; }

case "$ACTION" in
  up) do_up ;;
  down) do_down ;;
  status) do_status ;;
  lockdown-db) do_lockdown_db "$@" ;;
  *) echo "Usage: $0 {up|down|status}" >&2; echo "       $0 lockdown-db {--check|--dry-run|--confirm-approved-lockdown|--verify|--rollback-dry-run|--rollback --confirm-approved-rollback}" >&2; exit 2 ;;
esac
