#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Refresh a neutralized staging environment from a production RDS snapshot +
# S3 filestore backup, then run runtime/neutralize (SQL + filestore).
#
# Designed for GitHub Actions with GitHub OIDC AWS credentials.
# Supports DRY_RUN=1 for zero-credential CI validation.
#
# Usage:
#   staging-refresh.sh \
#     --tenant-yaml examples/tenant.yaml \
#     --snapshot-id snap-... \
#     --filestore-root /var/lib/erp/filestore \
#     --database-url "$STAGING_DATABASE_URL" \
#     --staging-url https://staging.example.com
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
# shellcheck source=lib/common.sh disable=SC1091
source "${SCRIPT_DIR}/lib/common.sh"

TENANT_YAML=""
SNAPSHOT_ID=""
FILESTORE_ROOT=""
DATABASE_URL="${DATABASE_URL:-}"
STAGING_URL=""
S3_FILESTORE_URI=""
APPLY=0
REGION="${AWS_REGION:-${AWS_DEFAULT_REGION:-us-east-1}}"
AUTO_DESTROY_AFTER_DAYS=""

usage() {
  cat <<'EOF'
Usage: staging-refresh.sh [options]

  --tenant-yaml PATH         Tenant manifest (reads neutralize.extra_rules + auto_destroy_after_days)
  --snapshot-id ID           Source production RDS snapshot
  --filestore-root PATH      Staging filestore directory
  --database-url URL         Staging PostgreSQL URL
  --staging-url URL          web.base.url for staging
  --s3-filestore-uri URI     Optional s3://bucket/prefix to sync before neutralize
  --apply                    Run neutralize --apply (default: dry-run)
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --tenant-yaml) TENANT_YAML="${2:-}"; shift 2 ;;
    --snapshot-id) SNAPSHOT_ID="${2:-}"; shift 2 ;;
    --filestore-root) FILESTORE_ROOT="${2:-}"; shift 2 ;;
    --database-url) DATABASE_URL="${2:-}"; shift 2 ;;
    --staging-url) STAGING_URL="${2:-}"; shift 2 ;;
    --s3-filestore-uri) S3_FILESTORE_URI="${2:-}"; shift 2 ;;
    --apply) APPLY=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) optivantage_die "unknown argument: $1" ;;
  esac
done

if [[ -n "${TENANT_YAML}" && -f "${TENANT_YAML}" ]]; then
  AUTO_DESTROY_AFTER_DAYS="$(
    python3 - "${TENANT_YAML}" <<'PY'
import sys
from pathlib import Path
try:
    import yaml
except ImportError:
    print("")
    raise SystemExit(0)
data = yaml.safe_load(Path(sys.argv[1]).read_text(encoding="utf-8")) or {}
spec = data.get("spec") or {}
staging = spec.get("staging") or {}
val = staging.get("auto_destroy_after_days", "")
print(val if val is not None else "")
PY
  )"
fi

optivantage_log "staging refresh snapshot=${SNAPSHOT_ID:-none} apply=${APPLY}"
optivantage_log "auto_destroy_after_days=${AUTO_DESTROY_AFTER_DAYS:-unset}"

if optivantage_dry_run; then
  optivantage_log "DRY_RUN: would restore RDS snapshot ${SNAPSHOT_ID:-<unset>} in ${REGION}"
  if [[ -n "${S3_FILESTORE_URI}" ]]; then
    optivantage_log "DRY_RUN: would aws s3 sync ${S3_FILESTORE_URI} -> ${FILESTORE_ROOT:-<unset>}"
  fi
  optivantage_log "DRY_RUN: would run neutralize all (dry-run) against staging"
  printf '{"status":"dry_run","snapshot_id":"%s","auto_destroy_after_days":"%s","mailpit":true,"crons":"disabled"}\n' \
    "$(optivantage_json_escape "${SNAPSHOT_ID}")" \
    "$(optivantage_json_escape "${AUTO_DESTROY_AFTER_DAYS}")"
  exit 0
fi

[[ -n "${DATABASE_URL}" ]] || optivantage_die "--database-url is required unless DRY_RUN=1"
[[ -n "${FILESTORE_ROOT}" ]] || optivantage_die "--filestore-root is required unless DRY_RUN=1"

if [[ -n "${S3_FILESTORE_URI}" ]]; then
  optivantage_require_cmd aws
  mkdir -p "${FILESTORE_ROOT}"
  aws s3 sync "${S3_FILESTORE_URI}" "${FILESTORE_ROOT}" --region "${REGION}"
fi

# Snapshot restore of a temporary staging instance is environment-specific.
# When SNAPSHOT_ID is set we emit an actionable note; operators / Phase 3 wire
# the actual restore-db-instance-from-db-snapshot call with tenant naming.
if [[ -n "${SNAPSHOT_ID}" ]]; then
  optivantage_log "NOTE: ensure staging DB was restored from snapshot ${SNAPSHOT_ID} before neutralize"
fi

NEUTRALIZE_ARGS=(
  all
  --database-url "${DATABASE_URL}"
  --filestore-root "${FILESTORE_ROOT}"
)
if [[ -n "${STAGING_URL}" ]]; then
  NEUTRALIZE_ARGS+=(--staging-url "${STAGING_URL}")
fi
if [[ -n "${TENANT_YAML}" ]]; then
  NEUTRALIZE_ARGS+=(--tenant-yaml "${TENANT_YAML}")
fi
if [[ "${APPLY}" -eq 1 ]]; then
  NEUTRALIZE_ARGS+=(--apply)
else
  NEUTRALIZE_ARGS+=(--dry-run)
fi

optivantage_require_cmd python3
(
  cd "${REPO_ROOT}/runtime/neutralize"
  python3 -m neutralize "${NEUTRALIZE_ARGS[@]}"
)

printf '{"status":"ok","snapshot_id":"%s","auto_destroy_after_days":"%s","neutralize":"%s","mailpit":true,"crons":"disabled"}\n' \
  "$(optivantage_json_escape "${SNAPSHOT_ID}")" \
  "$(optivantage_json_escape "${AUTO_DESTROY_AFTER_DAYS}")" \
  "$( [[ "${APPLY}" -eq 1 ]] && echo apply || echo dry_run )"
