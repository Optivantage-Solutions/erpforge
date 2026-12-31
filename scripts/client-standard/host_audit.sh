#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Read-only host and public checks for one client Odoo against the client standard.
# Run on the host that serves the site (or anywhere for the public checks).
# It changes nothing. Prints CHECK|<id>|<PASS|FAIL|WARN|INFO>|<detail>.
#
#   host_audit.sh --domain app.example.com --database example_prod \
#       [--conf /path/odoo.conf] [--caddy /path/site.caddy] [--backup-name example-client]
#       [--container <Odoo container>] [--compose /path/docker-compose.yml]
#       [--caddy-container <Caddy container>]
set -uo pipefail

DOMAIN="" DATABASE="" CONF="" CADDY="" BACKUP_NAME="" CONTAINER="" COMPOSE="" CADDY_CONTAINER=""
while [ $# -gt 0 ]; do
  case "$1" in
    --domain) DOMAIN="$2"; shift 2 ;;
    --database) DATABASE="$2"; shift 2 ;;
    --conf) CONF="$2"; shift 2 ;;
    --caddy) CADDY="$2"; shift 2 ;;
    --container) CONTAINER="$2"; shift 2 ;;
    --compose) COMPOSE="$2"; shift 2 ;;
    --caddy-container) CADDY_CONTAINER="$2"; shift 2 ;;
    --backup-name) BACKUP_NAME="$2"; shift 2 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
[ -n "$DOMAIN" ] || { echo "--domain is required" >&2; exit 2; }

# If no host configuration is supplied, copy only non-secret settings from the
# Odoo container so the audit can check shared and single-host deployments.
extracted_conf=""
if [ -z "$CONF" ] && [ -n "$CONTAINER" ]; then
  extracted_conf="$(mktemp)"
  trap 'rm -f "$extracted_conf"; [ -z "${ws_pid:-}" ] || kill "$ws_pid" 2>/dev/null || true; [ -z "${ws_headers:-}" ] || rm -f "$ws_headers"' EXIT
  if docker exec "$CONTAINER" sh -c '
      file=/etc/erp/odoo.conf
      [ -r "$file" ] || file=/etc/odoo/odoo.conf
      [ -r "$file" ] || exit 1
      awk "/^[[:space:]]*(db_name|dbfilter|list_db|proxy_mode|smtp_port|workers|http_port|gevent_port)[[:space:]]*=/ { print }" "$file"
    ' > "$extracted_conf" 2>/dev/null; then
    CONF="$extracted_conf"
  else
    printf 'CHECK|conf.readable|FAIL|cannot read Odoo configuration from container %s\n' "$CONTAINER"
  fi
fi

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

# Read worker overrides without printing container environments.
runtime_overrides=""
runtime_error=""

normalize_workers() {
  local value="$1"
  [[ "$value" =~ ^[0-9]+$ ]] || return 1
  while [[ "$value" == 0?* ]]; do value="${value#0}"; done
  printf '%s\n' "$value"
}

add_runtime_worker() {
  local source="$1" raw="$2" line value
  [ -n "$raw" ] || return 0
  while IFS= read -r line; do
    if value="$(normalize_workers "$line")"; then
      runtime_overrides="$runtime_overrides$source=$value
"
    else
      runtime_error="$runtime_error $source has an invalid or unresolved workers value;"
    fi
  done <<< "$raw"
}

if [ -n "$CONTAINER" ]; then
  if container_cmd="$(docker container inspect --format '{{range .Config.Entrypoint}}{{println .}}{{end}}{{range .Config.Cmd}}{{println .}}{{end}}' "$CONTAINER" 2>/dev/null)"; then
    container_workers="$(printf '%s\n' "$container_cmd" | awk '
      waiting { print; waiting=0; next }
      /^--workers=/ { sub(/^--workers=/, ""); if ($0 == "") print "invalid"; else print; next }
      $0 == "--workers" { waiting=1; next }
      END { if (waiting) print "invalid" }')"
    add_runtime_worker container.command "$container_workers"
    container_env="$(docker container inspect --format '{{range .Config.Env}}{{if ge (len .) 13}}{{if eq (slice . 0 13) "ODOO_WORKERS="}}{{println (slice . 13)}}{{end}}{{end}}{{end}}' "$CONTAINER" 2>/dev/null)" || runtime_error="$runtime_error cannot inspect container environment;"
    add_runtime_worker container.ODOO_WORKERS "$container_env"
  else
    runtime_error="$runtime_error cannot inspect container $CONTAINER;"
  fi
fi

if [ -n "$COMPOSE" ]; then
  if [ -r "$COMPOSE" ] && command -v python3 >/dev/null 2>&1; then
    if compose_workers="$(python3 - "$COMPOSE" 2>/dev/null <<'PY'
import shlex
import sys
import yaml

with open(sys.argv[1], encoding="utf-8") as f:
    data = yaml.safe_load(f)
services = data.get("services", {})
selected = [value for name, value in services.items()
            if name == "erp" or name.startswith("erp-")]
if len(selected) != 1:
    sys.exit(1)
service = selected[0] or {}
for key in ("entrypoint", "command"):
    args = service.get(key) or []
    if isinstance(args, str):
        args = shlex.split(args)
    for i, arg in enumerate(args):
        arg = str(arg)
        if arg.startswith("--workers="):
            print(arg.split("=", 1)[1] or "invalid")
        elif arg == "--workers":
            print(args[i + 1] if i + 1 < len(args) else "invalid")
env = service.get("environment") or {}
if isinstance(env, list):
    env = dict((str(x).split("=", 1) + [""])[:2] for x in env)
if env.get("ODOO_WORKERS") not in (None, ""):
    print(env["ODOO_WORKERS"])
PY
    )"; then
      add_runtime_worker compose "$compose_workers"
    else
      runtime_error="$runtime_error cannot read one Odoo service from Compose file;"
    fi
  else
    runtime_error="$runtime_error Compose file is unreadable or python3 is unavailable;"
  fi
fi

routing_hint=""
if [ -n "$CONF" ] && [ -r "$CONF" ]; then
  conf_workers="$(conf_value "$CONF" workers | tr -d '\r')"
  ws_workers="$conf_workers"
  ws_described="workers=$ws_workers"
  runtime_value=""
  runtime_conflict=0
  while IFS='=' read -r runtime_source runtime_count; do
    [ -n "$runtime_source" ] || continue
    if [ -z "$runtime_value" ]; then runtime_value="$runtime_count"
    elif [ "$runtime_value" != "$runtime_count" ]; then runtime_conflict=1
    fi
  done <<< "$runtime_overrides"

  if [ -n "$runtime_value" ]; then
    ws_workers="$runtime_value"
    ws_described="effective workers=$runtime_value"
  elif [ -z "$ws_workers" ]; then
    ws_workers=0
    ws_described="workers unset (default 0)"
  fi

  conf_normalized="$conf_workers"
  if [ -n "$conf_workers" ]; then
    conf_normalized="$(normalize_workers "$conf_workers" || printf 'invalid')"
  fi
  runtime_details="$(printf '%s' "$runtime_overrides" | tr '\n' ' ')"
  conf_display="$conf_workers"
  [ -n "$conf_display" ] || conf_display="unset"

  if [ -n "$runtime_error" ]; then
    report runtime.workers FAIL "cannot determine runtime workers:$runtime_error inspect the Odoo container and resolve any Compose substitution"
  elif [ "$runtime_conflict" -ne 0 ] || { [ -n "$runtime_value" ] && [ -n "$conf_workers" ] && [ "$conf_normalized" != "$runtime_value" ]; }; then
    report runtime.workers FAIL "workers disagreement: odoo.conf=$conf_display; $runtime_details; make odoo.conf and the container use the same worker count, recreate the containers, and recheck Caddy"
  elif [ -n "$CONTAINER$COMPOSE" ]; then
    report runtime.workers PASS "workers=$ws_workers; ${runtime_details:-no container override}"
  else
    report runtime.workers WARN "only odoo.conf checked; pass --container <Odoo container> or --compose <docker-compose.yml> to verify command-line workers"
  fi

  if [ -n "$CADDY_CONTAINER" ]; then
    caddy_workers=""
    # Single-host Caddy sets ODOO_WORKERS in its own process at startup.
    if caddy_workers="$(docker exec "$CADDY_CONTAINER" cat /proc/1/environ 2>/dev/null | tr '\000' '\n' | awk -F= '$1 == "ODOO_WORKERS" { print $2; found=1 } END { if (!found) print "__unset__" }')" &&
       docker container inspect --format '{{.Id}}' "$CADDY_CONTAINER" >/dev/null 2>&1; then
      :
    else
      caddy_workers=""
    fi
    if [ "$caddy_workers" = "__unset__" ] && [ -n "$CADDY" ] && [ -r "$CADDY" ] && grep -q 'ODOO_WORKERS' "$CADDY"; then
      caddy_workers=0
    fi
    if [ -z "$caddy_workers" ]; then
      report runtime.caddy_workers FAIL "cannot read Caddy worker setting from container $CADDY_CONTAINER"
    elif [ "$caddy_workers" != "__unset__" ]; then
      caddy_normalized="$(normalize_workers "$caddy_workers" || printf 'invalid')"
      effective_normalized="$(normalize_workers "$ws_workers" || printf 'invalid')"
      if [ "$caddy_normalized" != "$effective_normalized" ]; then
        report runtime.caddy_workers FAIL "Caddy workers=$caddy_normalized, Odoo workers=$ws_workers; recreate Caddy so it uses Odoo's effective worker count"
      else
        report runtime.caddy_workers PASS "Caddy workers=$caddy_normalized matches Odoo"
      fi
    fi
  fi

  runtime_skip=0
  if [ -n "$runtime_error" ]; then
    report caddy.websocket_routing FAIL "runtime workers could not be determined; check runtime.workers"
    runtime_skip=1
  fi
  if [ "$runtime_skip" -eq 0 ] && [[ "$ws_workers" =~ ^[0-9]+$ ]]; then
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
  elif [ "$runtime_skip" -eq 0 ]; then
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
  if [ -n "$extracted_conf" ]; then rm -f "$extracted_conf"; fi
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
