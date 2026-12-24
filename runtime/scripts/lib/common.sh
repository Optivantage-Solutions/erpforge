#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Shared helpers for ErpForge deploy scripts.
# shellcheck shell=bash

set -euo pipefail

optivantage_log() {
  printf '[optivantage] %s\n' "$*" >&2
}

optivantage_die() {
  optivantage_log "ERROR: $*"
  exit 1
}

optivantage_require_cmd() {
  local cmd="$1"
  command -v "${cmd}" >/dev/null 2>&1 || optivantage_die "required command not found: ${cmd}"
}

# Returns 0 when DRY_RUN is truthy (1/true/yes).
optivantage_dry_run() {
  case "${DRY_RUN:-0}" in
    1|true|TRUE|yes|YES) return 0 ;;
    *) return 1 ;;
  esac
}

optivantage_run() {
  if optivantage_dry_run; then
    optivantage_log "DRY_RUN: $*"
    return 0
  fi
  "$@"
}

optivantage_json_escape() {
  # Minimal JSON string escape for status summaries (no jq dependency).
  local s=${1-}
  s=${s//\\/\\\\}
  s=${s//\"/\\\"}
  s=${s//$'\n'/\\n}
  printf '%s' "${s}"
}

# Escape a value for Docker Compose --env-file / .env interpolation.
# Compose treats $VAR / ${VAR} as expansions; literal dollars must be written as $$.
optivantage_env_escape() {
  local s=${1-}
  s=${s//\$/\$\$}
  printf '%s' "${s}"
}

# Escape a value for Python configparser INI files (odoo.conf).
# configparser treats % as interpolation markers; literal percent must be %%.
# AWS RDS managed-password charsets typically omit %, but escape defensively.
optivantage_ini_escape() {
  local s=${1-}
  s=${s//%/%%}
  printf '%s' "${s}"
}

# Load KEY=VALUE pairs from an env file without printing values.
# Skips blank lines and # comments. Does not expand shell variables.
optivantage_load_env_file() {
  local env_file="$1"
  local line key value
  [[ -f "${env_file}" ]] || optivantage_die "env file not found: ${env_file}"
  while IFS= read -r line || [[ -n "${line}" ]]; do
    [[ -z "${line}" || "${line}" =~ ^[[:space:]]*# ]] && continue
    key="${line%%=*}"
    value="${line#*=}"
    key="${key%"${key##*[![:space:]]}"}"
    key="${key#"${key%%[![:space:]]*}"}"
    [[ -n "${key}" ]] || continue
    # Undo Compose-style $$ → $ so shell consumers see the literal secret.
    value="${value//\$\$/\$}"
    printf -v "${key}" '%s' "${value}"
    # Export the variable named by $key (not a variable literally named "key").
    export "${key?}"
  done < "${env_file}"
}
