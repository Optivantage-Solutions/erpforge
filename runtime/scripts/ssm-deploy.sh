#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Deploy / upgrade the ERP Community container on a tenant host via AWS SSM SendCommand.
# Zero SSH. Authenticates with whatever AWS credentials the caller already has
# (typically GitHub OIDC short-lived credentials).
#
# Usage:
#   ssm-deploy.sh --instance-id i-... --image ghcr.io/org/erp:sha --modules base,web
#   DRY_RUN=1 ssm-deploy.sh --instance-id i-deadbeef --image example.com/erp:test
#
# Environment:
#   AWS_REGION / AWS_DEFAULT_REGION  Region for SSM (default: us-east-1)
#   DRY_RUN=1                       Print planned actions; do not call AWS
#   SSM_TIMEOUT_SECONDS             Wait timeout (default: 900)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/common.sh disable=SC1091
source "${SCRIPT_DIR}/lib/common.sh"

INSTANCE_ID=""
IMAGE=""
MODULES=""
COMPOSE_DIR="${COMPOSE_DIR:-/opt/erpforge/runtime}"
DOCUMENT_NAME="${SSM_DOCUMENT_NAME:-AWS-RunShellScript}"
REGION="${AWS_REGION:-${AWS_DEFAULT_REGION:-us-east-1}}"
TIMEOUT="${SSM_TIMEOUT_SECONDS:-900}"

usage() {
  cat <<'EOF'
Usage: ssm-deploy.sh --instance-id ID --image REF [--modules csv] [--compose-dir PATH]

Deploys a container image to the tenant EC2 host using AWS SSM SendCommand.
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --instance-id) INSTANCE_ID="${2:-}"; shift 2 ;;
    --image) IMAGE="${2:-}"; shift 2 ;;
    --modules) MODULES="${2:-}"; shift 2 ;;
    --compose-dir) COMPOSE_DIR="${2:-}"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) optivantage_die "unknown argument: $1" ;;
  esac
done

[[ -n "${INSTANCE_ID}" ]] || optivantage_die "--instance-id is required"
[[ -n "${IMAGE}" ]] || optivantage_die "--image is required"

REMOTE_SCRIPT=$(cat <<EOF
set -euo pipefail
cd '${COMPOSE_DIR}'
export IMAGE_URI='${IMAGE}'
export ERP_IMAGE='${IMAGE}'
if ! command -v docker >/dev/null 2>&1; then
  echo 'docker not installed on host' >&2
  exit 1
fi
COMPOSE_FILE=docker-compose.yml
if [[ -f docker-compose.aws.yml ]]; then
  COMPOSE_FILE=docker-compose.aws.yml
fi
ENV_ARGS=()
if [[ -f /opt/erpforge/.env ]]; then
  ENV_ARGS=(--env-file /opt/erpforge/.env)
fi
docker compose "\${ENV_ARGS[@]}" -f "\${COMPOSE_FILE}" pull erp || docker pull '${IMAGE}'
docker compose "\${ENV_ARGS[@]}" -f "\${COMPOSE_FILE}" up -d erp
EOF
)

if [[ -n "${MODULES}" ]]; then
  REMOTE_SCRIPT+=$'\n'"docker compose exec -T erp erp -u '${MODULES}' -d erp --stop-after-init || true"
fi

optivantage_log "SSM deploy instance=${INSTANCE_ID} image=${IMAGE} region=${REGION}"

if optivantage_dry_run; then
  optivantage_log "DRY_RUN: would SendCommand document=${DOCUMENT_NAME}"
  optivantage_log "DRY_RUN remote script:"
  printf '%s\n' "${REMOTE_SCRIPT}" >&2
  printf '{"status":"dry_run","instance_id":"%s","image":"%s"}\n' \
    "$(optivantage_json_escape "${INSTANCE_ID}")" \
    "$(optivantage_json_escape "${IMAGE}")"
  exit 0
fi

optivantage_require_cmd aws
optivantage_require_cmd python3

# Build parameters JSON without requiring jq.
PARAMS_FILE="$(mktemp)"
trap 'rm -f "${PARAMS_FILE}"' EXIT
python3 - "${REMOTE_SCRIPT}" <<'PY' >"${PARAMS_FILE}"
import json, sys
script = sys.argv[1]
print(json.dumps({"commands": [script]}))
PY

COMMAND_ID="$(
  aws ssm send-command \
    --region "${REGION}" \
    --instance-ids "${INSTANCE_ID}" \
    --document-name "${DOCUMENT_NAME}" \
    --comment "ErpForge deploy ${IMAGE}" \
    --parameters "file://${PARAMS_FILE}" \
    --timeout-seconds "${TIMEOUT}" \
    --query 'Command.CommandId' \
    --output text
)"

optivantage_log "SSM command id=${COMMAND_ID}; waiting..."
aws ssm wait command-executed \
  --region "${REGION}" \
  --command-id "${COMMAND_ID}" \
  --instance-id "${INSTANCE_ID}" \
  || {
    optivantage_log "SSM command failed; fetching stderr"
    aws ssm get-command-invocation \
      --region "${REGION}" \
      --command-id "${COMMAND_ID}" \
      --instance-id "${INSTANCE_ID}" \
      --query '{Status:Status,StdErr:StandardErrorContent}' \
      --output json >&2 || true
    exit 1
  }

printf '{"status":"ok","command_id":"%s","instance_id":"%s","image":"%s"}\n' \
  "$(optivantage_json_escape "${COMMAND_ID}")" \
  "$(optivantage_json_escape "${INSTANCE_ID}")" \
  "$(optivantage_json_escape "${IMAGE}")"
