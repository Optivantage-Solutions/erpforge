#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
set -euo pipefail

ODOO_BIN="${ODOO_BIN:-/opt/erp/venv/bin/python}"
ODOO_SRC="${ODOO_SRC:-/opt/erp/src/odoo/odoo-bin}"
ODOO_RC="${ODOO_RC:-/etc/erp/odoo.conf}"
ADDONS_PATH="${ADDONS_PATH:-/opt/erp/src/odoo/addons,/opt/erp/auto/addons,/opt/erp/custom/src/private,/mnt/extra-addons}"

mkdir -p /var/lib/erp/filestore /var/log/erp /mnt/extra-addons

# Apply DB connection overrides from environment (local compose + AWS RDS).
# HOST/USER/PASSWORD/PORT mirror the upstream Community container convention.
apply_db_env() {
  local conf="${ODOO_RC}"
  [[ -f "${conf}" ]] || return 0

  if [[ -n "${HOST:-}" ]]; then
    if grep -qE '^db_host[[:space:]]*=' "${conf}"; then
      sed -i "s|^db_host[[:space:]]*=.*|db_host = ${HOST}|" "${conf}"
    else
      printf '\ndb_host = %s\n' "${HOST}" >> "${conf}"
    fi
  fi
  if [[ -n "${PORT:-}" ]]; then
    if grep -qE '^db_port[[:space:]]*=' "${conf}"; then
      sed -i "s|^db_port[[:space:]]*=.*|db_port = ${PORT}|" "${conf}"
    else
      printf '\ndb_port = %s\n' "${PORT}" >> "${conf}"
    fi
  fi
  if [[ -n "${USER:-}" ]]; then
    if grep -qE '^db_user[[:space:]]*=' "${conf}"; then
      sed -i "s|^db_user[[:space:]]*=.*|db_user = ${USER}|" "${conf}"
    else
      printf '\ndb_user = %s\n' "${USER}" >> "${conf}"
    fi
  fi
  if [[ -n "${PASSWORD:-}" ]]; then
    if grep -qE '^db_password[[:space:]]*=' "${conf}"; then
      sed -i "s|^db_password[[:space:]]*=.*|db_password = ${PASSWORD}|" "${conf}"
    else
      printf '\ndb_password = %s\n' "${PASSWORD}" >> "${conf}"
    fi
  fi
  if [[ -n "${POSTGRES_DB:-}" ]]; then
    if grep -qE '^db_name[[:space:]]*=' "${conf}"; then
      sed -i "s|^db_name[[:space:]]*=.*|db_name = ${POSTGRES_DB}|" "${conf}"
    else
      printf '\ndb_name = %s\n' "${POSTGRES_DB}" >> "${conf}"
    fi
  fi
}

# odoo.conf may be mounted read-only (AWS). Only mutate when writable.
if [[ -w "${ODOO_RC}" ]]; then
  apply_db_env
fi

# Single-host and shared-host modes persist and/or publish the effective worker
# count. Dedicated AWS hosts keep their existing read-only configuration.
sync_workers() {
  local conf="$ODOO_RC" arg configured="" selected="" command_workers=""
  local previous=""
  for arg in "$@"; do
    case "$previous" in
      --workers) command_workers="$arg" ;;
      -c|--config)
        if [[ "$arg" != "$conf" ]]; then
          echo "Custom Odoo configuration cannot be synchronized: $arg" >&2
          exit 1
        fi ;;
    esac
    case "$arg" in
      --workers=*) command_workers="${arg#--workers=}" ;;
      --config=*)
        if [[ "${arg#--config=}" != "$conf" ]]; then
          echo "Custom Odoo configuration cannot be synchronized" >&2
          exit 1
        fi ;;
    esac
    previous="$arg"
  done

  if [[ -n "$command_workers" && -n "${ODOO_WORKERS:-}" && "$command_workers" != "$ODOO_WORKERS" ]]; then
    echo "Conflicting --workers and ODOO_WORKERS values" >&2
    exit 1
  fi

  if [[ ! -r "$conf" ]]; then
    echo "Cannot read Odoo configuration to determine workers" >&2
    exit 1
  fi
  configured="$(awk '
    /^[[:space:]]*\[/ { in_options = ($0 ~ /^[[:space:]]*\[options\][[:space:]]*$/); next }
    in_options && /^[[:space:]]*workers[[:space:]]*[=:]/ {
      sub(/^[^=:]*/, ""); sub(/^[=:]/, ""); gsub(/[[:space:]]/, ""); print; exit
    }' "$conf")"

  if [[ -n "$command_workers" ]]; then
    selected="$command_workers"
  elif [[ -n "${ODOO_WORKERS:-}" ]]; then
    selected="$ODOO_WORKERS"
  elif [[ -n "$configured" ]]; then
    selected="$configured"
  else
    selected=0
  fi

  if [[ ! "$selected" =~ ^[0-9]+$ ]]; then
    echo "workers must be a non-negative integer" >&2
    exit 1
  fi
  while [[ "$selected" == 0?* ]]; do selected="${selected#0}"; done

  if [[ "$configured" != "$selected" ]]; then
    if [[ ! -w "$conf" ]]; then
      echo "Cannot write effective workers to read-only Odoo configuration" >&2
      exit 1
    fi
    # Preserve the inode because the configuration may be a mounted file.
    local tmp
    tmp="$(mktemp)"
    awk -v workers="$selected" '
      BEGIN { in_options=0; written=0; saw=0 }
      /^[[:space:]]*\[/ {
        if (in_options && !written) { print "workers = " workers; written=1 }
        in_options = ($0 ~ /^[[:space:]]*\[options\][[:space:]]*$/)
        if (in_options) saw=1
        print
        next
      }
      in_options && /^[[:space:]]*workers[[:space:]]*[=:]/ {
        if (!written) { print "workers = " workers; written=1 }
        next
      }
      { print }
      END {
        if (!written) {
          if (!saw) print "[options]"
          print "workers = " workers
        }
      }' "$conf" > "$tmp"
    cat "$tmp" > "$conf"
    rm -f "$tmp"
  fi

  if [[ -n "${ERP_ROUTING_FILE:-}" ]]; then
    local routing_tmp="$ERP_ROUTING_FILE.tmp.$$"
    printf '%s\n' "$selected" > "$routing_tmp"
    chmod 644 "$routing_tmp"
    mv -f "$routing_tmp" "$ERP_ROUTING_FILE"
  fi
  effective_workers="$selected"
}
if [[ "${1:-}" == "odoo" ]] || [[ "${1:-}" == "erp" ]]; then
  shift || true
  if [[ -n "${ERP_ROUTING_FILE:-}" || "${ERP_SYNC_WORKERS:-}" == "1" ]]; then
    effective_workers=""
    sync_workers "$@"
    set -- "$@" "--workers=$effective_workers"
  fi
  exec "${ODOO_BIN}" "${ODOO_SRC}" -c "${ODOO_RC}" --addons-path="${ADDONS_PATH}" "$@"
fi

if [[ "${1:-}" == "shell" ]]; then
  shift || true
  exec "${ODOO_BIN}" "${ODOO_SRC}" shell -c "${ODOO_RC}" --addons-path="${ADDONS_PATH}" "$@"
fi

exec "$@"
