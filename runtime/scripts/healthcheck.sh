#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# HTTP /web/health (+ optional DB) post-deploy healthcheck.
#
# Usage:
#   healthcheck.sh --url https://erp.example.com
#   healthcheck.sh --url https://erp.example.com --database-url "$DATABASE_URL"
#   DRY_RUN=1 healthcheck.sh --url https://example.invalid
#
# Environment:
#   HEALTHCHECK_RETRIES   Default 30
#   HEALTHCHECK_SLEEP     Seconds between retries (default 5)
#   DRY_RUN=1             Validate args and exit 0 without probing
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=lib/common.sh disable=SC1091
source "${SCRIPT_DIR}/lib/common.sh"

URL=""
DATABASE_URL="${DATABASE_URL:-}"
RETRIES="${HEALTHCHECK_RETRIES:-30}"
SLEEP_SECS="${HEALTHCHECK_SLEEP:-5}"

usage() {
  cat <<'EOF'
Usage: healthcheck.sh --url URL [--database-url URL] [--retries N] [--sleep SECONDS]
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --url) URL="${2:-}"; shift 2 ;;
    --database-url) DATABASE_URL="${2:-}"; shift 2 ;;
    --retries) RETRIES="${2:-}"; shift 2 ;;
    --sleep) SLEEP_SECS="${2:-}"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) optivantage_die "unknown argument: $1" ;;
  esac
done

[[ -n "${URL}" ]] || optivantage_die "--url is required"

# Prefer /web/health; fall back to /web/login for older Community builds.
HEALTH_URL="${URL%/}/web/health"
LOGIN_URL="${URL%/}/web/login"

optivantage_log "healthcheck url=${HEALTH_URL} retries=${RETRIES}"

if optivantage_dry_run; then
  optivantage_log "DRY_RUN: would probe ${HEALTH_URL} then ${LOGIN_URL}"
  if [[ -n "${DATABASE_URL}" ]]; then
    optivantage_log "DRY_RUN: would SELECT 1 against redacted database URL"
  fi
  printf '{"status":"dry_run","url":"%s"}\n' "$(optivantage_json_escape "${URL}")"
  exit 0
fi

optivantage_require_cmd curl

http_ok=0
for ((i = 1; i <= RETRIES; i++)); do
  code="$(curl -k -sS -o /tmp/optivantage-health.body -w '%{http_code}' "${HEALTH_URL}" || true)"
  if [[ "${code}" == "200" ]]; then
    http_ok=1
    break
  fi
  # Fall back to /web/login (2xx/3xx) when /web/health is absent on older builds.
  code="$(curl -k -sS -o /tmp/optivantage-health.body -w '%{http_code}' "${LOGIN_URL}" || true)"
  if [[ "${code}" =~ ^[23][0-9][0-9]$ ]]; then
    http_ok=1
    break
  fi
  optivantage_log "attempt ${i}/${RETRIES} http=${code}; sleeping ${SLEEP_SECS}s"
  sleep "${SLEEP_SECS}"
done

[[ "${http_ok}" -eq 1 ]] || optivantage_die "HTTP healthcheck failed for ${URL}"

if [[ -n "${DATABASE_URL}" ]]; then
  optivantage_require_cmd python3
  python3 - "${DATABASE_URL}" <<'PY'
import sys
url = sys.argv[1]
try:
    import psycopg
except ImportError as exc:
    raise SystemExit(f"psycopg required for DB healthcheck: {exc}") from exc
with psycopg.connect(url, connect_timeout=10) as conn:
    with conn.cursor() as cur:
        cur.execute("SELECT 1")
        cur.fetchone()
print("db_ok", flush=True)
PY
fi

printf '{"status":"ok","url":"%s","http":"healthy"}\n' "$(optivantage_json_escape "${URL}")"
