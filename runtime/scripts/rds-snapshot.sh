#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Create or describe a pre-deploy RDS snapshot tagged with commit SHA + timestamp.
#
# Usage:
#   rds-snapshot.sh create --db-instance ID --commit SHA
#   rds-snapshot.sh wait --snapshot-id snap-...
#   rds-snapshot.sh latest --db-instance ID
#   DRY_RUN=1 rds-snapshot.sh create --db-instance demo --commit abcdef
#
# Environment:
#   AWS_REGION / AWS_DEFAULT_REGION
#   DRY_RUN=1
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/common.sh disable=SC1091
source "${SCRIPT_DIR}/lib/common.sh"

ACTION="${1:-}"
shift || true

DB_INSTANCE=""
SNAPSHOT_ID=""
COMMIT_SHA="${GITHUB_SHA:-unknown}"
REGION="${AWS_REGION:-${AWS_DEFAULT_REGION:-us-east-1}}"

usage() {
  cat <<'EOF'
Usage:
  rds-snapshot.sh create --db-instance ID [--commit SHA]
  rds-snapshot.sh wait --snapshot-id ID
  rds-snapshot.sh latest --db-instance ID
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --db-instance) DB_INSTANCE="${2:-}"; shift 2 ;;
    --snapshot-id) SNAPSHOT_ID="${2:-}"; shift 2 ;;
    --commit) COMMIT_SHA="${2:-}"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) optivantage_die "unknown argument: $1" ;;
  esac
done

[[ -n "${ACTION}" ]] || { usage; optivantage_die "action required"; }

timestamp="$(date -u +%Y%m%dT%H%M%SZ)"
short_sha="$(printf '%s' "${COMMIT_SHA}" | cut -c1-12)"

case "${ACTION}" in
  create)
    [[ -n "${DB_INSTANCE}" ]] || optivantage_die "--db-instance is required"
    SNAPSHOT_ID="${SNAPSHOT_ID:-optivantage-${DB_INSTANCE}-${short_sha}-${timestamp}}"
    optivantage_log "create snapshot ${SNAPSHOT_ID} for ${DB_INSTANCE}"
    if optivantage_dry_run; then
      printf '{"status":"dry_run","action":"create","snapshot_id":"%s","db_instance":"%s","commit":"%s","timestamp":"%s"}\n' \
        "$(optivantage_json_escape "${SNAPSHOT_ID}")" \
        "$(optivantage_json_escape "${DB_INSTANCE}")" \
        "$(optivantage_json_escape "${COMMIT_SHA}")" \
        "$(optivantage_json_escape "${timestamp}")"
      exit 0
    fi
    optivantage_require_cmd aws
    aws rds create-db-snapshot \
      --region "${REGION}" \
      --db-instance-identifier "${DB_INSTANCE}" \
      --db-snapshot-identifier "${SNAPSHOT_ID}" \
      --tags \
        "Key=optivantage:commit,Value=${COMMIT_SHA}" \
        "Key=optivantage:timestamp,Value=${timestamp}" \
        "Key=optivantage:purpose,Value=pre-deploy" \
      >/dev/null
    printf '{"status":"ok","action":"create","snapshot_id":"%s","db_instance":"%s","commit":"%s","timestamp":"%s"}\n' \
      "$(optivantage_json_escape "${SNAPSHOT_ID}")" \
      "$(optivantage_json_escape "${DB_INSTANCE}")" \
      "$(optivantage_json_escape "${COMMIT_SHA}")" \
      "$(optivantage_json_escape "${timestamp}")"
    ;;
  wait)
    [[ -n "${SNAPSHOT_ID}" ]] || optivantage_die "--snapshot-id is required"
    if optivantage_dry_run; then
      printf '{"status":"dry_run","action":"wait","snapshot_id":"%s"}\n' \
        "$(optivantage_json_escape "${SNAPSHOT_ID}")"
      exit 0
    fi
    optivantage_require_cmd aws
    aws rds wait db-snapshot-available \
      --region "${REGION}" \
      --db-snapshot-identifier "${SNAPSHOT_ID}"
    printf '{"status":"ok","action":"wait","snapshot_id":"%s"}\n' \
      "$(optivantage_json_escape "${SNAPSHOT_ID}")"
    ;;
  latest)
    [[ -n "${DB_INSTANCE}" ]] || optivantage_die "--db-instance is required"
    if optivantage_dry_run; then
      printf '{"status":"dry_run","action":"latest","db_instance":"%s","snapshot_id":"dry-run-latest"}\n' \
        "$(optivantage_json_escape "${DB_INSTANCE}")"
      exit 0
    fi
    optivantage_require_cmd aws
    SNAPSHOT_ID="$(
      aws rds describe-db-snapshots \
        --region "${REGION}" \
        --db-instance-identifier "${DB_INSTANCE}" \
        --snapshot-type automated \
        --query 'reverse(sort_by(DBSnapshots,&SnapshotCreateTime))[0].DBSnapshotIdentifier' \
        --output text
    )"
    if [[ -z "${SNAPSHOT_ID}" || "${SNAPSHOT_ID}" == "None" ]]; then
      SNAPSHOT_ID="$(
        aws rds describe-db-snapshots \
          --region "${REGION}" \
          --db-instance-identifier "${DB_INSTANCE}" \
          --snapshot-type manual \
          --query 'reverse(sort_by(DBSnapshots,&SnapshotCreateTime))[0].DBSnapshotIdentifier' \
          --output text
      )"
    fi
    [[ -n "${SNAPSHOT_ID}" && "${SNAPSHOT_ID}" != "None" ]] || optivantage_die "no snapshots found"
    printf '{"status":"ok","action":"latest","db_instance":"%s","snapshot_id":"%s"}\n' \
      "$(optivantage_json_escape "${DB_INSTANCE}")" \
      "$(optivantage_json_escape "${SNAPSHOT_ID}")"
    ;;
  *)
    usage
    optivantage_die "unknown action: ${ACTION}"
    ;;
esac
