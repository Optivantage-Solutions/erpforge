#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Combined Postgres dump + filestore tarball upload for dedicated AWS hosts.
#
# Reads DB_* from /opt/erpforge/.env (Compose $$ escaping undone) or fetches
# credentials from Secrets Manager via --db-secret-arn. Never prints secrets.
#
# Usage:
#   backup.sh --bucket BUCKET [--prefix backups/] [--kms-key-id KEY_ID|ARN]
#   backup.sh --bucket BUCKET --db-secret-arn ARN [--filestore PATH]
#   DRY_RUN=1 backup.sh --bucket demo-backups --kms-key-id alias/demo
#
# Environment:
#   AWS_REGION / AWS_DEFAULT_REGION
#   ERP_ROOT                 Default /opt/erpforge
#   DRY_RUN=1                Validate args and exit 0 without AWS / pg_dump
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/common.sh disable=SC1091
source "${SCRIPT_DIR}/lib/common.sh"

ERP_ROOT="${ERP_ROOT:-/opt/erpforge}"
ENV_FILE="${ENV_FILE:-${ERP_ROOT}/.env}"
REGION="${AWS_REGION:-${AWS_DEFAULT_REGION:-us-east-1}}"
BUCKET=""
PREFIX="backups/"
KMS_KEY_ID=""
DB_SECRET_ARN=""
FILESTORE_PATH="${FILESTORE_PATH:-}"
DB_HOST="${DB_HOST:-}"
DB_PORT="${DB_PORT:-5432}"
DB_USER="${DB_USER:-}"
DB_PASSWORD="${DB_PASSWORD:-}"
DB_NAME="${DB_NAME:-}"
LABEL=""

usage() {
  cat <<'EOF'
Usage: backup.sh --bucket BUCKET [options]

Options:
  --bucket NAME           Destination S3 bucket (required)
  --prefix PREFIX         Object key prefix (default: backups/)
  --kms-key-id ID|ARN     Use SSE-KMS with this key (adds --sse aws:kms)
  --db-secret-arn ARN     Fetch DB credentials from Secrets Manager
  --env-file PATH         Env file with DB_* (default: $ERP_ROOT/.env)
  --filestore PATH        Filestore root (default: FILESTORE_PATH or $ERP_ROOT/filestore)
  --db-host HOST          Override DB host
  --db-port PORT          Override DB port (default 5432)
  --db-user USER          Override DB user
  --db-name NAME          Override DB name
  --label NAME            Optional label baked into the object key
  -h, --help              Show this help

Environment:
  DRY_RUN=1               Print planned actions; no dump / upload
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --bucket) BUCKET="${2:-}"; shift 2 ;;
    --prefix) PREFIX="${2:-}"; shift 2 ;;
    --kms-key-id) KMS_KEY_ID="${2:-}"; shift 2 ;;
    --db-secret-arn) DB_SECRET_ARN="${2:-}"; shift 2 ;;
    --env-file) ENV_FILE="${2:-}"; shift 2 ;;
    --filestore) FILESTORE_PATH="${2:-}"; shift 2 ;;
    --db-host) DB_HOST="${2:-}"; shift 2 ;;
    --db-port) DB_PORT="${2:-}"; shift 2 ;;
    --db-user) DB_USER="${2:-}"; shift 2 ;;
    --db-name) DB_NAME="${2:-}"; shift 2 ;;
    --label) LABEL="${2:-}"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) optivantage_die "unknown argument: $1" ;;
  esac
done

[[ -n "${BUCKET}" ]] || optivantage_die "--bucket is required"

# Normalize prefix to end with / when non-empty.
if [[ -n "${PREFIX}" && "${PREFIX}" != */ ]]; then
  PREFIX="${PREFIX}/"
fi

timestamp="$(date -u +%Y%m%dT%H%M%SZ)"
label_part=""
if [[ -n "${LABEL}" ]]; then
  label_part="-$(printf '%s' "${LABEL}" | tr -c 'A-Za-z0-9._-' '-')"
fi
OBJECT_KEY="${PREFIX}erpforge-backup${label_part}-${timestamp}.tar.gz"

# Preserve explicit CLI overrides before loading the env file.
cli_db_host="${DB_HOST}"
cli_db_port="${DB_PORT}"
cli_db_user="${DB_USER}"
cli_db_password="${DB_PASSWORD}"
cli_db_name="${DB_NAME}"
cli_filestore="${FILESTORE_PATH}"

load_db_from_secret() {
  local arn="$1"
  local secret_json
  optivantage_require_cmd aws
  optivantage_require_cmd jq
  secret_json="$(
    aws secretsmanager get-secret-value \
      --region "${REGION}" \
      --secret-id "${arn}" \
      --query SecretString \
      --output text
  )"
  DB_HOST="$(printf '%s' "${secret_json}" | jq -r '.host // empty')"
  DB_PORT="$(printf '%s' "${secret_json}" | jq -r '.port // "5432"')"
  DB_USER="$(printf '%s' "${secret_json}" | jq -r '.username // "erp_admin"')"
  DB_PASSWORD="$(printf '%s' "${secret_json}" | jq -r '.password // empty')"
  if [[ -z "${cli_db_name}" ]]; then
    DB_NAME="$(printf '%s' "${secret_json}" | jq -r '.dbname // "erp"')"
  fi
  secret_json=""
  unset secret_json
}

if [[ -n "${DB_SECRET_ARN}" ]]; then
  if ! optivantage_dry_run; then
    load_db_from_secret "${DB_SECRET_ARN}"
  fi
elif [[ -f "${ENV_FILE}" ]]; then
  optivantage_load_env_file "${ENV_FILE}"
fi

# Re-apply CLI flags so they win over the env file / secret defaults.
[[ -n "${cli_db_host}" ]] && DB_HOST="${cli_db_host}"
[[ -n "${cli_db_port}" ]] && DB_PORT="${cli_db_port}"
[[ -n "${cli_db_user}" ]] && DB_USER="${cli_db_user}"
[[ -n "${cli_db_password}" ]] && DB_PASSWORD="${cli_db_password}"
[[ -n "${cli_db_name}" ]] && DB_NAME="${cli_db_name}"
[[ -n "${cli_filestore}" ]] && FILESTORE_PATH="${cli_filestore}"
DB_PORT="${DB_PORT:-5432}"
FILESTORE_PATH="${FILESTORE_PATH:-${ERP_ROOT}/filestore}"

optivantage_log "backup bucket=${BUCKET} key=${OBJECT_KEY} region=${REGION}"
optivantage_log "filestore=${FILESTORE_PATH} db_host_set=$([[ -n "${DB_HOST}" ]] && echo yes || echo no) kms=$([[ -n "${KMS_KEY_ID}" ]] && echo yes || echo no)"

if optivantage_dry_run; then
  optivantage_log "DRY_RUN: would pg_dump (credentials redacted) and tar filestore"
  if [[ -n "${KMS_KEY_ID}" ]]; then
    optivantage_log "DRY_RUN: would aws s3 cp --sse aws:kms --sse-kms-key-id <redacted> s3://${BUCKET}/${OBJECT_KEY}"
  else
    optivantage_log "DRY_RUN: would aws s3 cp s3://${BUCKET}/${OBJECT_KEY}"
  fi
  printf '{"status":"dry_run","bucket":"%s","key":"%s","filestore":"%s","kms":%s}\n' \
    "$(optivantage_json_escape "${BUCKET}")" \
    "$(optivantage_json_escape "${OBJECT_KEY}")" \
    "$(optivantage_json_escape "${FILESTORE_PATH}")" \
    "$([[ -n "${KMS_KEY_ID}" ]] && echo true || echo false)"
  exit 0
fi

[[ -n "${DB_HOST}" ]] || optivantage_die "DB_HOST missing; pass --db-secret-arn or --env-file with DB_*"
[[ -n "${DB_USER}" ]] || optivantage_die "DB_USER missing"
[[ -n "${DB_PASSWORD}" ]] || optivantage_die "DB_PASSWORD missing"
[[ -n "${DB_NAME}" ]] || optivantage_die "DB_NAME missing"
[[ -d "${FILESTORE_PATH}" ]] || optivantage_die "filestore directory not found: ${FILESTORE_PATH}"

optivantage_require_cmd pg_dump
optivantage_require_cmd tar
optivantage_require_cmd aws

work_dir="$(mktemp -d "${TMPDIR:-/tmp}/erpforge-backup.XXXXXX")"
cleanup() {
  rm -rf "${work_dir}"
  unset PGPASSWORD DB_PASSWORD
}
trap cleanup EXIT

mkdir -p "${work_dir}/bundle/filestore"
export PGPASSWORD="${DB_PASSWORD}"
optivantage_log "dumping database name=${DB_NAME} (password redacted)"
pg_dump \
  --host="${DB_HOST}" \
  --port="${DB_PORT}" \
  --username="${DB_USER}" \
  --dbname="${DB_NAME}" \
  --format=custom \
  --file="${work_dir}/bundle/database.dump"

optivantage_log "archiving filestore"
tar -C "${FILESTORE_PATH}" -czf "${work_dir}/bundle/filestore.tar.gz" .

tar -C "${work_dir}/bundle" -czf "${work_dir}/backup.tar.gz" database.dump filestore.tar.gz

s3_uri="s3://${BUCKET}/${OBJECT_KEY}"
s3_args=(s3 cp "${work_dir}/backup.tar.gz" "${s3_uri}" --region "${REGION}")
if [[ -n "${KMS_KEY_ID}" ]]; then
  s3_args+=(--sse aws:kms --sse-kms-key-id "${KMS_KEY_ID}")
fi
optivantage_log "uploading to ${s3_uri} (sse=$([[ -n "${KMS_KEY_ID}" ]] && echo aws:kms || echo bucket-default))"
aws "${s3_args[@]}"

printf '{"status":"ok","bucket":"%s","key":"%s","filestore":"%s","kms":%s}\n' \
  "$(optivantage_json_escape "${BUCKET}")" \
  "$(optivantage_json_escape "${OBJECT_KEY}")" \
  "$(optivantage_json_escape "${FILESTORE_PATH}")" \
  "$([[ -n "${KMS_KEY_ID}" ]] && echo true || echo false)"
