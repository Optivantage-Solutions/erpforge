#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Operator wrapper for shared-host tenant render/add/remove.
# shellcheck shell=bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUNTIME_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
# shellcheck source=lib/common.sh disable=SC1091
source "${SCRIPT_DIR}/lib/common.sh"

PYTHON_ROOT="${RUNTIME_ROOT}/shared_tenant"
export PYTHONPATH="${PYTHON_ROOT}${PYTHONPATH:+:${PYTHONPATH}}"

usage() {
  cat <<'EOF'
Usage: shared-tenant.sh [--dry-run] --manifest PATH <render|add|remove> [args]

Commands:
  render [--tenant NAME]   Render Compose + Caddy + SQL for all (or one) tenants
  add --tenant NAME        Render one tenant already listed in the manifest
  remove --tenant NAME     Remove rendered artifacts for a tenant

Environment:
  SHARED_HOST_ROOT   Override path to runtime/docker/shared-host
  DRY_RUN=1          Same as --dry-run
EOF
}

DRY_ARGS=()
MANIFEST=""
ROOT_ARGS=()
POSITIONAL=()

while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help)
      usage
      exit 0
      ;;
    --dry-run)
      DRY_ARGS+=(--dry-run)
      shift
      ;;
    --manifest)
      MANIFEST="${2:-}"
      shift 2
      ;;
    --root)
      ROOT_ARGS+=(--root "${2:-}")
      shift 2
      ;;
    --)
      shift
      POSITIONAL+=("$@")
      break
      ;;
    *)
      POSITIONAL+=("$1")
      shift
      ;;
  esac
done

if optivantage_dry_run; then
  DRY_ARGS+=(--dry-run)
fi

if [[ -z "${MANIFEST}" ]]; then
  optivantage_die "--manifest PATH is required"
fi

if [[ ${#POSITIONAL[@]} -lt 1 ]]; then
  usage >&2
  optivantage_die "command required (render|add|remove)"
fi

if [[ -n "${SHARED_HOST_ROOT:-}" ]]; then
  ROOT_ARGS=(--root "${SHARED_HOST_ROOT}")
fi

optivantage_require_cmd python3

if [[ ! -d "${PYTHON_ROOT}/shared_tenant" ]]; then
  optivantage_die "shared_tenant package not found at ${PYTHON_ROOT}/shared_tenant"
fi

optivantage_log "shared-tenant ${POSITIONAL[*]} (manifest=${MANIFEST})"
exec python3 -m shared_tenant \
  --manifest "${MANIFEST}" \
  "${ROOT_ARGS[@]}" \
  "${DRY_ARGS[@]}" \
  --json \
  "${POSITIONAL[@]}"
