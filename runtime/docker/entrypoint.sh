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

if [[ "${1:-}" == "odoo" ]] || [[ "${1:-}" == "erp" ]]; then
  shift || true
  exec "${ODOO_BIN}" "${ODOO_SRC}" -c "${ODOO_RC}" --addons-path="${ADDONS_PATH}" "$@"
fi

if [[ "${1:-}" == "shell" ]]; then
  shift || true
  exec "${ODOO_BIN}" "${ODOO_SRC}" shell -c "${ODOO_RC}" --addons-path="${ADDONS_PATH}" "$@"
fi

exec "$@"
