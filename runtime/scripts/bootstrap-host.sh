#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Idempotent dedicated-host runtime bootstrap for ErpForge on Amazon Linux 2023.
#
# Fetches RDS credentials from Secrets Manager, writes /opt/erpforge/.env + odoo.conf,
# configures Caddy for $DOMAIN, and brings up docker-compose.aws.yml.
# Never prints secret values.
#
# Usage:
#   bootstrap-host.sh \
#     --db-secret-arn arn:aws:secretsmanager:... \
#     --domain erp.example.com \
#     [--image-uri ghcr.io/org/erpforge:sha] \
#     [--runtime-src /opt/erpforge/runtime] \
#     [--db-name acme_erp] \
#     [--init-modules base,web,my_addon] \
#     [--addons-update MODULES]
#
# Environment:
#   AWS_REGION / AWS_DEFAULT_REGION   (default: us-east-1)
#   DRY_RUN=1                         Print planned actions; do not write secrets or start containers
#   ODOO_VERSION                      Default 20.0 when building locally
#   IMAGE_URI                         Registry image (skips local build when set)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/common.sh disable=SC1091
source "${SCRIPT_DIR}/lib/common.sh"

ERP_ROOT="${ERP_ROOT:-/opt/erpforge}"
LOG_DIR="${LOG_DIR:-/var/log/erpforge}"
# Community image runs as uid/gid 1000 (erp). Host bind mounts must match.
ERP_UID="${ERP_UID:-1000}"
ERP_GID="${ERP_GID:-1000}"
REGION="${AWS_REGION:-${AWS_DEFAULT_REGION:-us-east-1}}"
DB_SECRET_ARN=""
DOMAIN=""
IMAGE_URI="${IMAGE_URI:-}"
RUNTIME_SRC="${RUNTIME_SRC:-}"
ADDONS_UPDATE=""
INIT_MODULES=""
DB_NAME_OVERRIDE=""
DB_NAME=""
ODOO_VERSION="${ODOO_VERSION:-20.0}"
ADMIN_PASSWD="${ADMIN_PASSWD:-}"
ODOO_WORKERS_INPUT="${ODOO_WORKERS:-}"
COMPOSE_FILE_NAME="docker-compose.aws.yml"

usage() {
  cat <<'EOF'
Usage: bootstrap-host.sh --db-secret-arn ARN --domain FQDN [options]

Options:
  --db-secret-arn ARN     Secrets Manager ARN for RDS credentials (required)
  --domain FQDN           Public hostname for Caddy / Let's Encrypt (required)
  --image-uri URI         Pre-built image (ECR/GHCR). If omitted, builds on-host.
  --runtime-src PATH      Directory containing Dockerfile / compose / Caddyfile
  --db-name NAME          Postgres DB name (default: secret .dbname or "erp")
  --init-modules CSV      First-boot -i modules before compose up (stop-after-init)
  --addons-update CSV     Modules to install/update after start (-i/-u)
  --odoo-version VER      Community major line when building (default: 20.0)
  --workers N           Odoo workers (default: existing odoo.conf value, or 0)
  --admin-passwd STR      Optional admin_passwd for odoo.conf
  -h, --help              Show this help
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --db-secret-arn) DB_SECRET_ARN="${2:-}"; shift 2 ;;
    --domain) DOMAIN="${2:-}"; shift 2 ;;
    --image-uri) IMAGE_URI="${2:-}"; shift 2 ;;
    --runtime-src) RUNTIME_SRC="${2:-}"; shift 2 ;;
    --db-name) DB_NAME_OVERRIDE="${2:-}"; shift 2 ;;
    --init-modules) INIT_MODULES="${2:-}"; shift 2 ;;
    --addons-update) ADDONS_UPDATE="${2:-}"; shift 2 ;;
    --odoo-version) ODOO_VERSION="${2:-}"; shift 2 ;;
    --workers)
      [[ -n "${2:-}" ]] || optivantage_die "--workers requires a number"
      ODOO_WORKERS_INPUT="$2"; shift 2 ;;
    --admin-passwd) ADMIN_PASSWD="${2:-}"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) optivantage_die "unknown argument: $1" ;;
  esac
done

[[ -n "${DB_SECRET_ARN}" ]] || optivantage_die "--db-secret-arn is required"
[[ -n "${DOMAIN}" ]] || optivantage_die "--domain is required"

if [[ -z "${RUNTIME_SRC}" ]]; then
  if [[ -f "${ERP_ROOT}/runtime/docker-compose.aws.yml" ]]; then
    RUNTIME_SRC="${ERP_ROOT}/runtime"
  elif [[ -f "${SCRIPT_DIR}/../docker/docker-compose.aws.yml" ]]; then
    RUNTIME_SRC="$(cd "${SCRIPT_DIR}/../docker" && pwd)"
  else
    optivantage_die "cannot locate runtime docker files; pass --runtime-src"
  fi
fi

[[ -f "${RUNTIME_SRC}/${COMPOSE_FILE_NAME}" ]] \
  || optivantage_die "missing ${RUNTIME_SRC}/${COMPOSE_FILE_NAME}"

# Derive both the Odoo configuration and Caddy routing from one worker count.
ODOO_WORKERS_RESOLVED=0
if [[ -n "$ODOO_WORKERS_INPUT" ]]; then
  ODOO_WORKERS_RESOLVED="$ODOO_WORKERS_INPUT"
elif [[ -f "$ERP_ROOT/odoo.conf" ]]; then
  [[ -r "$ERP_ROOT/odoo.conf" ]] || optivantage_die "cannot read existing odoo.conf; pass --workers"
  ODOO_WORKERS_RESOLVED="$(awk '
    /^[[:space:]]*workers[[:space:]]*=/ {
      sub(/^[^=]*=[[:space:]]*/, ""); gsub(/[[:space:]]/, ""); print; exit
    }' "$ERP_ROOT/odoo.conf")"
  ODOO_WORKERS_RESOLVED="${ODOO_WORKERS_RESOLVED:-0}"
fi
[[ "$ODOO_WORKERS_RESOLVED" =~ ^[0-9]+$ ]] || optivantage_die "workers must be a non-negative integer"
while [[ "$ODOO_WORKERS_RESOLVED" == 0?* ]]; do
  ODOO_WORKERS_RESOLVED="${ODOO_WORKERS_RESOLVED#0}"
done
if [[ "$ODOO_WORKERS_RESOLVED" != "0" ]]; then
  WEBSOCKET_PORT=8072
else
  WEBSOCKET_PORT=8069
fi

optivantage_log "bootstrap host root=${ERP_ROOT} domain=${DOMAIN} region=${REGION}"

if optivantage_dry_run; then
  optivantage_log "DRY_RUN: would fetch secret arn=${DB_SECRET_ARN}"
  optivantage_log "DRY_RUN: would write ${ERP_ROOT}/.env and ${ERP_ROOT}/odoo.conf (chmod 600, chown ${ERP_UID}:${ERP_GID})"
  optivantage_log "DRY_RUN: would chown filestore/addons/logs to ${ERP_UID}:${ERP_GID}"
  optivantage_log "DRY_RUN: would configure Caddy for domain=${DOMAIN}"
  if [[ -n "${DB_NAME_OVERRIDE}" ]]; then
    optivantage_log "DRY_RUN: would use --db-name=${DB_NAME_OVERRIDE}"
  fi
  if [[ -n "${INIT_MODULES}" ]]; then
    optivantage_log "DRY_RUN: would first-boot init modules=${INIT_MODULES}"
  fi
  if [[ -n "${IMAGE_URI}" ]]; then
    optivantage_log "DRY_RUN: would pull IMAGE_URI and compose up"
  else
    optivantage_log "DRY_RUN: would docker compose build && up (ODOO_VERSION=${ODOO_VERSION})"
  fi
  printf '{"status":"dry_run","domain":"%s","erp_root":"%s","image_uri_set":%s,"db_name_override":"%s","init_modules_set":%s}\n' \
    "$(optivantage_json_escape "${DOMAIN}")" \
    "$(optivantage_json_escape "${ERP_ROOT}")" \
    "$([[ -n "${IMAGE_URI}" ]] && echo true || echo false)" \
    "$(optivantage_json_escape "${DB_NAME_OVERRIDE}")" \
    "$([[ -n "${INIT_MODULES}" ]] && echo true || echo false)"
  exit 0
fi

mkdir -p \
  "${ERP_ROOT}/runtime" \
  "${ERP_ROOT}/addons" \
  "${ERP_ROOT}/filestore" \
  "${ERP_ROOT}/caddy" \
  "${LOG_DIR}"

fetch_secret_json() {
  local arn="$1"
  aws secretsmanager get-secret-value \
    --region "${REGION}" \
    --secret-id "${arn}" \
    --query SecretString \
    --output text
}

write_runtime_files() {
  local secret_json="$1"
  local db_host db_port db_user db_password db_name

  db_host="$(printf '%s' "${secret_json}" | jq -r '.host // empty')"
  db_port="$(printf '%s' "${secret_json}" | jq -r '.port // "5432"')"
  db_user="$(printf '%s' "${secret_json}" | jq -r '.username // "erp_admin"')"
  db_password="$(printf '%s' "${secret_json}" | jq -r '.password // empty')"
  db_name="$(printf '%s' "${secret_json}" | jq -r '.dbname // "erp"')"

  if [[ -n "${DB_NAME_OVERRIDE}" ]]; then
    db_name="${DB_NAME_OVERRIDE}"
  fi

  [[ -n "${db_host}" ]] || optivantage_die "secret missing host"
  [[ -n "${db_password}" ]] || optivantage_die "secret missing password"
  [[ -n "${db_name}" ]] || optivantage_die "database name is empty"

  DB_NAME="${db_name}"

  local admin_passwd="${ADMIN_PASSWD:-changeme-via-secrets-manager}"

  # Compose --env-file interpolates $VAR; escape every $ as $$ so Secrets Manager
  # passwords containing $foo / $1 / $$ survive into the container intact.
  # odoo.conf stays literal for the INI parser (escape % only for configparser).
  local env_domain env_odoo_version env_image_uri env_db_host env_db_port
  local env_db_user env_db_password env_db_name env_filestore env_log env_conf env_addons
  local ini_admin ini_db_host ini_db_port ini_db_user ini_db_password ini_db_name
  env_domain="$(optivantage_env_escape "${DOMAIN}")"
  env_odoo_version="$(optivantage_env_escape "${ODOO_VERSION}")"
  env_image_uri="$(optivantage_env_escape "${IMAGE_URI}")"
  env_db_host="$(optivantage_env_escape "${db_host}")"
  env_db_port="$(optivantage_env_escape "${db_port}")"
  env_db_user="$(optivantage_env_escape "${db_user}")"
  env_db_password="$(optivantage_env_escape "${db_password}")"
  env_db_name="$(optivantage_env_escape "${db_name}")"
  env_filestore="$(optivantage_env_escape "${ERP_ROOT}/filestore")"
  env_log="$(optivantage_env_escape "${LOG_DIR}")"
  env_conf="$(optivantage_env_escape "${ERP_ROOT}/odoo.conf")"
  env_addons="$(optivantage_env_escape "${ERP_ROOT}/addons")"
  ini_admin="$(optivantage_ini_escape "${admin_passwd}")"
  ini_db_host="$(optivantage_ini_escape "${db_host}")"
  ini_db_port="$(optivantage_ini_escape "${db_port}")"
  ini_db_user="$(optivantage_ini_escape "${db_user}")"
  ini_db_password="$(optivantage_ini_escape "${db_password}")"
  ini_db_name="$(optivantage_ini_escape "${db_name}")"

  # .env — chmod 600, never echoed. Kept root-owned (compose --env-file on host).
  umask 077
  cat > "${ERP_ROOT}/.env" <<EOF
# Generated by bootstrap-host.sh — do not commit.
DOMAIN=${env_domain}
ERP_DOMAIN=${env_domain}
ODOO_VERSION=${env_odoo_version}
ODOO_WORKERS=${ODOO_WORKERS_RESOLVED}
IMAGE_URI=${env_image_uri}
DB_HOST=${env_db_host}
DB_PORT=${env_db_port}
DB_USER=${env_db_user}
DB_PASSWORD=${env_db_password}
DB_NAME=${env_db_name}
FILESTORE_PATH=${env_filestore}
LOG_PATH=${env_log}
ODOO_CONF_PATH=${env_conf}
ADDONS_PATH_HOST=${env_addons}
EOF
  chmod 600 "${ERP_ROOT}/.env"

  cat > "${ERP_ROOT}/odoo.conf" <<EOF
; SPDX-License-Identifier: Apache-2.0
; Generated by bootstrap-host.sh — RDS-backed Community runtime.
[options]
admin_passwd = ${ini_admin}
db_host = ${ini_db_host}
db_port = ${ini_db_port}
db_user = ${ini_db_user}
db_password = ${ini_db_password}
db_name = ${ini_db_name}
db_sslmode = require
addons_path = /opt/erp/src/odoo/addons,/opt/erp/auto/addons,/opt/erp/custom/src/private,/mnt/extra-addons
data_dir = /var/lib/erp
logfile = /var/log/erp/odoo.log
http_port = 8069
http_interface = 0.0.0.0
gevent_port = 8072
workers = ${ODOO_WORKERS_RESOLVED}
proxy_mode = True
list_db = False
without_demo = all
EOF
  chmod 600 "${ERP_ROOT}/odoo.conf"

  # Sync compose + Dockerfile into the host runtime dir first (idempotent copy).
  if [[ "${RUNTIME_SRC}" != "${ERP_ROOT}/runtime" ]]; then
    cp -a "${RUNTIME_SRC}/." "${ERP_ROOT}/runtime/"
  fi

  # Caddyfile with forwarded headers for TLS-terminated reverse proxy.
  # Written after the runtime sync so the stock template is not overwritten.
  cat > "${ERP_ROOT}/runtime/Caddyfile" <<EOF
# SPDX-License-Identifier: Apache-2.0
# Generated by bootstrap-host.sh for ${DOMAIN}
{\$ERP_DOMAIN} {
	encode gzip zstd

	handle /websocket* {
		reverse_proxy erp:${WEBSOCKET_PORT} {
			header_up Host {host}
			header_up X-Forwarded-For {remote_host}
			header_up X-Forwarded-Proto {scheme}
			header_up X-Real-IP {remote_host}
			header_up X-Forwarded-Host {host}
		}
	}

	handle /longpolling* {
		reverse_proxy erp:${WEBSOCKET_PORT} {
			header_up Host {host}
			header_up X-Forwarded-For {remote_host}
			header_up X-Forwarded-Proto {scheme}
			header_up X-Real-IP {remote_host}
			header_up X-Forwarded-Host {host}
		}
	}

	handle {
		reverse_proxy erp:8069 {
			header_up Host {host}
			header_up X-Forwarded-For {remote_host}
			header_up X-Forwarded-Proto {scheme}
			header_up X-Real-IP {remote_host}
			header_up X-Forwarded-Host {host}
		}
	}

	header {
		Strict-Transport-Security "max-age=31536000; includeSubDomains"
		X-Content-Type-Options nosniff
		Referrer-Policy strict-origin-when-cross-origin
		-Server
	}

	log {
		output stdout
		format console
	}
}
EOF

  # Container runs as uid 1000 (erp); bind-mounted conf/filestore/logs/addons must match.
  chown "${ERP_UID}:${ERP_GID}" "${ERP_ROOT}/odoo.conf"
  chown -R "${ERP_UID}:${ERP_GID}" "${ERP_ROOT}/filestore" "${LOG_DIR}"
  if [[ -d "${ERP_ROOT}/addons" ]]; then
    chown -R "${ERP_UID}:${ERP_GID}" "${ERP_ROOT}/addons"
  fi
}

deploy_stack() {
  optivantage_require_cmd docker
  cd "${ERP_ROOT}/runtime"

  local compose=(docker compose --env-file "${ERP_ROOT}/.env" -f "${COMPOSE_FILE_NAME}")
  local db_name="${DB_NAME:-erp}"

  if [[ -n "${IMAGE_URI}" ]]; then
    optivantage_log "pulling IMAGE_URI (value redacted length=${#IMAGE_URI})"
    IMAGE_URI="${IMAGE_URI}" "${compose[@]}" pull erp || docker pull "${IMAGE_URI}"
  else
    optivantage_log "building local image ODOO_VERSION=${ODOO_VERSION} (no IMAGE_URI)"
    "${compose[@]}" build erp
  fi

  if [[ -n "${INIT_MODULES}" ]]; then
    optivantage_log "first-boot init modules=${INIT_MODULES} db=${db_name}"
    # Entrypoint already passes -c /etc/erp/odoo.conf (mounted from host).
    "${compose[@]}" run --rm erp odoo \
      -d "${db_name}" \
      -i "${INIT_MODULES}" \
      --stop-after-init \
      --without-demo=all
  fi

  "${compose[@]}" up -d

  if [[ -n "${ADDONS_UPDATE}" ]]; then
    optivantage_log "installing/updating addons modules=${ADDONS_UPDATE} db=${db_name}"
    "${compose[@]}" exec -T erp erp -i "${ADDONS_UPDATE}" -u "${ADDONS_UPDATE}" -d "${db_name}" --stop-after-init \
      || "${compose[@]}" exec -T erp odoo -i "${ADDONS_UPDATE}" -u "${ADDONS_UPDATE}" -d "${db_name}" --stop-after-init \
      || true
    "${compose[@]}" up -d erp
  fi
}

optivantage_require_cmd aws
optivantage_require_cmd jq
optivantage_require_cmd docker

SECRET_JSON="$(fetch_secret_json "${DB_SECRET_ARN}")"
write_runtime_files "${SECRET_JSON}"
# Scrub secret from shell memory as best-effort.
SECRET_JSON=""
unset SECRET_JSON

deploy_stack

printf '{"status":"ok","domain":"%s","erp_root":"%s","db_name":"%s","image_uri_set":%s,"init_modules_set":%s}\n' \
  "$(optivantage_json_escape "${DOMAIN}")" \
  "$(optivantage_json_escape "${ERP_ROOT}")" \
  "$(optivantage_json_escape "${DB_NAME}")" \
  "$([[ -n "${IMAGE_URI}" ]] && echo true || echo false)" \
  "$([[ -n "${INIT_MODULES}" ]] && echo true || echo false)"
