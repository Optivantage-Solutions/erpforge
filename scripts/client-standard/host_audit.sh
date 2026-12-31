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

routing_hint=""
if [ -n "$CONF" ] && [ -r "$CONF" ]; then
  ws_workers="$(conf_value "$CONF" workers | tr -d '\r')"
  ws_described="workers=$ws_workers"
  if [ -z "$ws_workers" ]; then
    ws_workers=0
    ws_described="workers unset (default 0)"
  fi
  if [[ "$ws_workers" =~ ^[0-9]+$ ]]; then
    while [[ "$ws_workers" == 0?* ]]; do ws_workers="${ws_workers#0}"; done
    if [ "$ws_workers" != "0" ]; then
      ws_multi=1
      ws_expected="$(conf_value "$CONF" gevent_port | tr -d '\r')"
      ws_expected="${ws_expected:-8072}"
    else
      ws_multi=0
      ws_expected="$(conf_value "$CONF" http_port | tr -d '\r')"
      ws_expected="${ws_expected:-8069}"
    fi
    routing_hint="with $ws_described, /websocket* and /longpolling* must go to port $ws_expected; use gevent_port (default 8072) when workers > 0 and http_port (default 8069) when workers = 0 or unset"
    if [ -n "$CADDY" ] && [ -r "$CADDY" ]; then
      ws_routes="$(awk -v domain="$DOMAIN" -v multi="$ws_multi" 'function category(m) {
  if (m == "/websocket*" || m == "/websocket" || m == "/websocket/*") return "websocket"
  if (m == "/longpolling*" || m == "/longpolling" || m == "/longpolling/*") return "longpolling"
  return ""
}
function resolve(m, c, k) {
  if (m == "") return "fallback"
  c = category(m)
  if (c != "") return c
  if (substr(m, 1, 1) == "@") {
    k = site SUBSEP substr(m, 2)
    c = category(named_path[k])
    if (c == "") return "ignore"
    if (named_cond[k] == "gevent") return (multi == 1 ? c "_gevent" : "ignore")
    if (named_cond[k] == "unknown") return c "_unknown"
    return c
  }
  return "ignore"
}
function proxy(r,    j, u, port) {
  j = 2
  if (tok[2] ~ /^\// || tok[2] ~ /^@/) {
    if (r == "fallback" || r == "") r = resolve(tok[2])
    j = 3
  }
  if (r == "ignore" || r == "") return
  seen[r] = 1
  for (; j <= n; j++) {
    u = tok[j]
    if (u == "{") break
    if (match(u, /:[0-9]+$/)) port = substr(u, RSTART + 1)
    else port = "unrecognized"
    proxies[r] = proxies[r] (proxies[r] == "" ? "" : ",") port
  }
}
function effective(c) {
  if (seen[c "_gevent"]) return c "_gevent"
  if (seen[c "_unknown"]) return c "_unknown"
  if (seen[c]) return c
  return "fallback"
}
BEGIN { pass = 0 }
FNR == 1 { pass++; depth = 0; site = 0 }
{
  line = $0
  gsub(/\r/, "", line)
  sub(/^[ \t]+/, "", line)
  sub(/[ \t]+$/, "", line)
  if (line == "" || line ~ /^#/) next
  sub(/[ \t]+#.*$/, "", line)
  if (line == "}") {
    if (depth > 0) depth--
    next
  }
  n = split(line, tok, /[ \t]+/)
  opens = (tok[n] == "{")

  if (pass == 1) {
    if (opens) {
      depth++
      if (depth == 1) {
        site++
        for (i = 1; i < n; i++) {
          h = tok[i]; gsub(/,/, "", h); sub(/^https?:\/\//, "", h)
          if (h == domain) matched = 1
        }
      }
      first_kind[depth] = tok[1]
      if (depth == 2 && tok[1] ~ /^@/) matcher_name = substr(tok[1], 2)
    } else if (depth == 2 && first_kind[2] ~ /^@/) {
      k = site SUBSEP matcher_name
      if (tok[1] == "path") named_path[k] = tok[2]
      else if (tok[1] == "expression" && index(line, "ODOO_WORKERS") && line ~ />[ ]*0$/) named_cond[k] = "gevent"
      else named_cond[k] = "unknown"
    }
    next
  }

  current = depth > 0 ? routes[depth] : "fallback"
  if (opens) {
    depth++
    next_route = current
    if (depth == 1) {
      site++
      active = !matched
      for (i = 1; i < n; i++) {
        h = tok[i]; gsub(/,/, "", h); sub(/^https?:\/\//, "", h)
        if (h == domain) active = 1
      }
      if (tok[1] == "{" || tok[1] ~ /^\(/) active = 0
      next_route = active ? "fallback" : "ignore"
    } else if (current != "ignore") {
      if ((tok[1] == "handle" || tok[1] == "handle_path" || tok[1] == "route") && n >= 3)
        next_route = resolve(tok[2])
      if (tok[1] == "reverse_proxy") proxy(current)
    }
    routes[depth] = next_route
    if (depth > 1 && next_route != "ignore" && next_route != "fallback") seen[next_route] = 1
    next
  }
  if (tok[1] == "reverse_proxy") proxy(current)
}
END {
  split("websocket longpolling", names, " ")
  for (i = 1; i <= 2; i++) {
    r = effective(names[i])
    value = proxies[r]
    if (r ~ /_unknown$/) value = "unrecognized"
    print "/" names[i] " " (value == "" ? "none" : value)
  }
}
' "$CADDY" "$CADDY")"
      ws_bad=""
      while read -r ws_path ws_ports; do
        [ -n "$ws_path" ] || continue
        if [ "$ws_ports" != "$ws_expected" ]; then
          # Every listed upstream must use the expected port.
          ws_rest="$ws_ports,"
          while [ -n "$ws_rest" ]; do
            ws_one="${ws_rest%%,*}"
            ws_rest="${ws_rest#*,}"
            if [ "$ws_one" != "$ws_expected" ]; then
              ws_bad="$ws_bad $ws_path* -> $ws_ports;"
              break
            fi
          done
        fi
      done <<< "$ws_routes"
      if [ -n "$ws_bad" ]; then
        report caddy.websocket_routing FAIL "websocket routing mismatch:$ws_bad $routing_hint. Fix the Caddy route or the workers setting, validate Caddy, and reload it"
      else
        report caddy.websocket_routing PASS "with $ws_described, /websocket* and /longpolling* go to port $ws_expected"
      fi
    else
      report caddy.websocket_routing INFO "Caddy site file not given or not readable; websocket routing check skipped"
    fi
  else
    report caddy.websocket_routing FAIL "invalid workers value in odoo.conf; set workers to a non-negative integer"
  fi
else
  report caddy.websocket_routing INFO "odoo.conf not given or not readable; websocket routing check skipped"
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
  [ -n "$routing_hint" ] || routing_hint="check /websocket* routing (workers > 0: gevent port 8072, workers = 0 or unset: main HTTP port 8069)"
  report public.websocket FAIL "websocket upgrade returned $ws_code, expected 101; $routing_hint"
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
