#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Restore a combined Postgres + filestore backup produced by backup.sh.
#
# Reads DB_* from /opt/erpforge/.env (Compose $$ escaping undone) or fetches
# credentials from Secrets Manager via --db-secret-arn. Never prints secrets.
#
# Usage:
#   restore.sh --bucket BUCKET --key backups/erpforge-backup-....tar.gz
#   restore.sh --bucket BUCKET --key KEY --db-secret-arn ARN [--kms-key-id KEY]
#   DRY_RUN=1 restore.sh --bucket demo-backups --key backups/demo.tar.gz
#
# Environment:
#   AWS_REGION / AWS_DEFAULT_REGION
#   ERP_ROOT                 Default /opt/erpforge
#   DRY_RUN=1                Validate args and exit 0 without AWS / pg_restore
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/common.sh disable=SC1091
source "${SCRIPT_DIR}/lib/common.sh"

ERP_ROOT="${ERP_ROOT:-/opt/erpforge}"
ENV_FILE="${ENV_FILE:-${ERP_ROOT}/.env}"
REGION="${AWS_REGION:-${AWS_DEFAULT_REGION:-us-east-1}}"
BUCKET=""
OBJECT_KEY=""
KMS_KEY_ID=""
DB_SECRET_ARN=""
FILESTORE_PATH="${FILESTORE_PATH:-}"
DB_HOST="${DB_HOST:-}"
DB_PORT="${DB_PORT:-5432}"
DB_USER="${DB_USER:-}"
DB_PASSWORD="${DB_PASSWORD:-}"
DB_NAME="${DB_NAME:-}"
DROP_EXISTING=0

usage() {
  cat <<'EOF'
Usage: restore.sh --bucket BUCKET --key OBJECT_KEY [options]

Options:
  --bucket NAME           Source S3 bucket (required)
  --key KEY               Object key produced by backup.sh (required)
  --kms-key-id ID|ARN     KMS key for SSE-KMS download (optional; usually inferred)
  --db-secret-arn ARN     Fetch DB credentials from Secrets Manager
  --env-file PATH         Env file with DB_* (default: $ERP_ROOT/.env)
  --filestore PATH        Filestore restore target (default: FILESTORE_PATH or $ERP_ROOT/filestore)
  --db-host HOST          Override DB host
  --db-port PORT          Override DB port (default 5432)
  --db-user USER          Override DB user
  --db-name NAME          Override DB name
  --drop-existing         Pass --clean --if-exists to pg_restore
  -h, --help              Show this help

Environment:
  DRY_RUN=1               Print planned actions; no download / restore
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --bucket) BUCKET="${2:-}"; shift 2 ;;
    --key) OBJECT_KEY="${2:-}"; shift 2 ;;
    --kms-key-id) KMS_KEY_ID="${2:-}"; shift 2 ;;
    --db-secret-arn) DB_SECRET_ARN="${2:-}"; shift 2 ;;
    --env-file) ENV_FILE="${2:-}"; shift 2 ;;
    --filestore) FILESTORE_PATH="${2:-}"; shift 2 ;;
    --db-host) DB_HOST="${2:-}"; shift 2 ;;
    --db-port) DB_PORT="${2:-}"; shift 2 ;;
    --db-user) DB_USER="${2:-}"; shift 2 ;;
    --db-name) DB_NAME="${2:-}"; shift 2 ;;
    --drop-existing) DROP_EXISTING=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) optivantage_die "unknown argument: $1" ;;
  esac
done

[[ -n "${BUCKET}" ]] || optivantage_die "--bucket is required"
[[ -n "${OBJECT_KEY}" ]] || optivantage_die "--key is required"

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

[[ -n "${cli_db_host}" ]] && DB_HOST="${cli_db_host}"
[[ -n "${cli_db_port}" ]] && DB_PORT="${cli_db_port}"
[[ -n "${cli_db_user}" ]] && DB_USER="${cli_db_user}"
[[ -n "${cli_db_password}" ]] && DB_PASSWORD="${cli_db_password}"
[[ -n "${cli_db_name}" ]] && DB_NAME="${cli_db_name}"
[[ -n "${cli_filestore}" ]] && FILESTORE_PATH="${cli_filestore}"
DB_PORT="${DB_PORT:-5432}"
FILESTORE_PATH="${FILESTORE_PATH:-${ERP_ROOT}/filestore}"

s3_uri="s3://${BUCKET}/${OBJECT_KEY}"
optivantage_log "restore bucket=${BUCKET} key=${OBJECT_KEY} region=${REGION}"
optivantage_log "filestore=${FILESTORE_PATH} drop_existing=${DROP_EXISTING} kms=$([[ -n "${KMS_KEY_ID}" ]] && echo yes || echo no)"

if optivantage_dry_run; then
  if [[ -n "${KMS_KEY_ID}" ]]; then
    optivantage_log "DRY_RUN: would aws s3 cp ${s3_uri} --sse aws:kms --sse-kms-key-id <redacted>"
  else
    optivantage_log "DRY_RUN: would aws s3 cp ${s3_uri}"
  fi
  optivantage_log "DRY_RUN: would pg_restore into DB_NAME (credentials redacted) and extract filestore"
  printf '{"status":"dry_run","bucket":"%s","key":"%s","filestore":"%s","kms":%s,"drop_existing":%s}\n' \
    "$(optivantage_json_escape "${BUCKET}")" \
    "$(optivantage_json_escape "${OBJECT_KEY}")" \
    "$(optivantage_json_escape "${FILESTORE_PATH}")" \
    "$([[ -n "${KMS_KEY_ID}" ]] && echo true || echo false)" \
    "$([[ "${DROP_EXISTING}" -eq 1 ]] && echo true || echo false)"
  exit 0
fi

[[ -n "${DB_HOST}" ]] || optivantage_die "DB_HOST missing; pass --db-secret-arn or --env-file with DB_*"
[[ -n "${DB_USER}" ]] || optivantage_die "DB_USER missing"
[[ -n "${DB_PASSWORD}" ]] || optivantage_die "DB_PASSWORD missing"
[[ -n "${DB_NAME}" ]] || optivantage_die "DB_NAME missing"

optivantage_require_cmd pg_restore
optivantage_require_cmd tar
optivantage_require_cmd aws

work_dir="$(mktemp -d "${TMPDIR:-/tmp}/erpforge-restore.XXXXXX")"
cleanup() {
  rm -rf "${work_dir}"
  unset PGPASSWORD DB_PASSWORD
}
trap cleanup EXIT

s3_args=(s3 cp "${s3_uri}" "${work_dir}/backup.tar.gz" --region "${REGION}")
if [[ -n "${KMS_KEY_ID}" ]]; then
  s3_args+=(--sse aws:kms --sse-kms-key-id "${KMS_KEY_ID}")
fi
optivantage_log "downloading ${s3_uri}"
aws "${s3_args[@]}"

mkdir -p "${work_dir}/bundle"
tar -C "${work_dir}/bundle" -xzf "${work_dir}/backup.tar.gz"
[[ -f "${work_dir}/bundle/database.dump" ]] || optivantage_die "backup missing database.dump"
[[ -f "${work_dir}/bundle/filestore.tar.gz" ]] || optivantage_die "backup missing filestore.tar.gz"

export PGPASSWORD="${DB_PASSWORD}"
restore_args=(
  --host="${DB_HOST}"
  --port="${DB_PORT}"
  --username="${DB_USER}"
  --dbname="${DB_NAME}"
  --no-owner
  --no-acl
)
if [[ "${DROP_EXISTING}" -eq 1 ]]; then
  restore_args+=(--clean --if-exists)
fi
optivantage_log "restoring database name=${DB_NAME} (password redacted)"
pg_restore "${restore_args[@]}" "${work_dir}/bundle/database.dump"

mkdir -p "${FILESTORE_PATH}"
optivantage_log "extracting filestore to ${FILESTORE_PATH}"
tar -C "${FILESTORE_PATH}" -xzf "${work_dir}/bundle/filestore.tar.gz"

printf '{"status":"ok","bucket":"%s","key":"%s","filestore":"%s","kms":%s,"drop_existing":%s}\n' \
  "$(optivantage_json_escape "${BUCKET}")" \
  "$(optivantage_json_escape "${OBJECT_KEY}")" \
  "$(optivantage_json_escape "${FILESTORE_PATH}")" \
  "$([[ -n "${KMS_KEY_ID}" ]] && echo true || echo false)" \
  "$([[ "${DROP_EXISTING}" -eq 1 ]] && echo true || echo false)"
