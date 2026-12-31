#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Read-only host and public checks for one client Odoo against the client standard.
# Run on the host that serves the site (or anywhere for the public checks).
# It changes nothing. Prints CHECK|<id>|<PASS|FAIL|WARN|INFO>|<detail>.
#
#   host_audit.sh --domain app.example.com --database example_prod \
#       [--conf /path/odoo.conf] [--caddy /path/site.caddy] [--backup-name example-client]
set -uo pipefail

DOMAIN="" DATABASE="" CONF="" CADDY="" BACKUP_NAME=""
while [ $# -gt 0 ]; do
  case "$1" in
    --domain) DOMAIN="$2"; shift 2 ;;
    --database) DATABASE="$2"; shift 2 ;;
    --conf) CONF="$2"; shift 2 ;;
    --caddy) CADDY="$2"; shift 2 ;;
    --backup-name) BACKUP_NAME="$2"; shift 2 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
[ -n "$DOMAIN" ] || { echo "--domain is required" >&2; exit 2; }

report() { printf 'CHECK|%s|%s|%s\n' "$1" "$2" "$3"; }

conf_value() {
  awk -F'=' -v key="$2" '$1 ~ "^[[:space:]]*" key "[[:space:]]*$" { gsub(/^[[:space:]]+|[[:space:]]+$/, "", $2); print tolower($2); exit }' "$1"
}

if [ -n "$CONF" ] && [ -r "$CONF" ]; then
  db_name="$(conf_value "$CONF" db_name)"
  dbfilter="$(conf_value "$CONF" dbfilter)"
  list_db="$(conf_value "$CONF" list_db)"
  proxy_mode="$(conf_value "$CONF" proxy_mode)"
  if [ -n "$DATABASE" ] && [ "$db_name" = "$DATABASE" ]; then
    report conf.db_name PASS "db_name=$db_name"
  else
    report conf.db_name FAIL "db_name=${db_name:-unset}, expected ${DATABASE:-a database}"
  fi
  if [ -n "$DATABASE" ] && [ "$dbfilter" = "^${DATABASE}\$" ]; then
    report conf.dbfilter PASS "dbfilter=$dbfilter"
  elif [ -z "$dbfilter" ] && [ -n "$db_name" ]; then
    report conf.dbfilter WARN "dbfilter unset; only db_name=$db_name pins the database"
  else
    report conf.dbfilter FAIL "dbfilter=${dbfilter:-unset}"
  fi
  case "$list_db" in false|0) report conf.list_db PASS "list_db=$list_db" ;; *) report conf.list_db FAIL "list_db=${list_db:-unset}" ;; esac
  case "$proxy_mode" in true|1) report conf.proxy_mode PASS "proxy_mode=$proxy_mode" ;; *) report conf.proxy_mode FAIL "proxy_mode=${proxy_mode:-unset}" ;; esac
  smtp_port="$(conf_value "$CONF" smtp_port)"
  report conf.smtp INFO "smtp_port=${smtp_port:-default}"
else
  report conf.readable INFO "odoo.conf not given or not readable; config checks skipped"
fi

if [ -n "$CADDY" ] && [ -r "$CADDY" ]; then
  if grep -Eq 'handle[[:space:]]+@' "$CADDY" && grep -Eq '/web/database' "$CADDY"; then
    report caddy.dbmanager_block PASS "database manager path is blocked in a handle block"
  elif grep -Eq '/web/database' "$CADDY"; then
    report caddy.dbmanager_block WARN "database manager path mentioned but not in a handle block; check ordering"
  else
    report caddy.dbmanager_block FAIL "no /web/database block in $CADDY"
  fi
  if grep -Eq '^[[:space:]]*'"$DOMAIN"'[[:space:]]*\{' "$CADDY" || grep -q "$DOMAIN" "$CADDY"; then
    report caddy.site PASS "site for $DOMAIN"
  else
    report caddy.site WARN "$DOMAIN not named in $CADDY (may use a placeholder)"
  fi
else
  report caddy.readable INFO "Caddy site file not given or not readable; Caddy file checks skipped"
fi

if [ -n "$BACKUP_NAME" ]; then
  if grep -Rqs -- "$BACKUP_NAME" /etc/cron.d/ 2>/dev/null || systemctl list-timers --all --no-pager 2>/dev/null | grep -qi backup; then
    report backup.daily_job PASS "a scheduled backup mentions $BACKUP_NAME"
  else
    report backup.daily_job FAIL "no scheduled backup found for $BACKUP_NAME"
  fi
else
  report backup.daily_job INFO "no --backup-name; daily backup check skipped"
fi

code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 20 "https://$DOMAIN/web/login" || true)"
verify="$(curl -s -o /dev/null -w '%{ssl_verify_result}' --max-time 20 "https://$DOMAIN/web/login" || true)"
if [ "$code" = "200" ] && [ "$verify" = "0" ]; then
  report public.https PASS "https login $code, certificate valid"
else
  report public.https FAIL "https login status $code, certificate verify result $verify"
fi

redirect="$(curl -s -o /dev/null -w '%{http_code} %{redirect_url}' --max-time 20 "http://$DOMAIN/" || true)"
case "$redirect" in
  30*" https://$DOMAIN"*) report public.http_redirect PASS "http -> $redirect" ;;
  *) report public.http_redirect FAIL "http -> $redirect" ;;
esac

for path in /web/database /web/database/manager /web/database/selector; do
  dbcode="$(curl -s -o /dev/null -w '%{http_code}' --max-time 20 "https://$DOMAIN$path" || true)"
  case "$dbcode" in
    403|404) report "public.dbmanager$path" PASS "status $dbcode" ;;
    *) report "public.dbmanager$path" FAIL "status $dbcode (database manager reachable)" ;;
  esac
done

# Odoo requires an Origin header for websocket upgrades. Close the probe as soon
# as the response headers arrive, because a successful websocket stays open.
ws_headers="$(mktemp)"
ws_pid=""
cleanup_websocket() {
  if [ -n "$ws_pid" ]; then
    kill "$ws_pid" 2>/dev/null || true
    wait "$ws_pid" 2>/dev/null || true
    ws_pid=""
  fi
  rm -f "$ws_headers"
}
trap cleanup_websocket EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
curl -s --http1.1 --max-time 10 -D "$ws_headers" -o /dev/null \
  -H 'Connection: Upgrade' \
  -H 'Upgrade: websocket' \
  -H 'Sec-WebSocket-Version: 13' \
  -H 'Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==' \
  -H "Origin: https://$DOMAIN" \
  "https://$DOMAIN/websocket" >/dev/null 2>&1 &
ws_pid=$!
for ((ws_i=0; ws_i<110; ws_i++)); do
  if awk '/^\r?$/ { found=1 } END { exit !found }' "$ws_headers"; then break; fi
  kill -0 "$ws_pid" 2>/dev/null || break
  sleep 0.1
done
ws_code="$(awk 'toupper($1) ~ /^HTTP\// { code=$2 } END { print code }' "$ws_headers")"
cleanup_websocket
trap - EXIT INT TERM
if [ "$ws_code" = "101" ]; then
  report public.websocket PASS "websocket upgrade returned 101"
else
  [ -n "$ws_code" ] || ws_code="no response"
  report public.websocket FAIL "websocket upgrade returned $ws_code, expected 101; check /websocket* routing (workers > 0: gevent port, workers = 0: main HTTP port)"
fi

page="$(curl -s --max-time 20 "https://$DOMAIN/web/login" || true)"
if printf '%s' "$page" | tr '\n' ' ' | grep -Eiq "<a[[:space:]][^>]*href[[:space:]]*=[[:space:]]*[\"']([^\"']*)/auth_entra/login([?/#][^\"']*)?[\"']"; then
  report public.login_microsoft PASS "login page links to /auth_entra/login"
elif printf '%s' "$page" | grep -Eiq 'Sign in with Microsoft|Employee Sign In'; then
  report public.login_microsoft PASS "login page offers Microsoft sign-in (older page text)"
else
  report public.login_microsoft FAIL "login page has no Microsoft sign-in"
fi
if printf '%s' "$page" | grep -qi 'type="password"'; then
  report public.login_password_form FAIL "login page contains a password field"
else
  report public.login_password_form PASS "no password field on the login page"
fi
if printf '%s' "$page" | grep -qi 'Service account'; then
  report public.login_service_link WARN "login page shows a service account link"
else
  report public.login_service_link PASS "no service account link"
fi
