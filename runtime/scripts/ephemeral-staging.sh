#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# On-demand ephemeral staging manager (up | down | status) for ErpForge hosts.
# Creates a fresh HIPAA-neutralized copy behind a permanent staging URL and
# tears it down completely (DB + filestore + container) when review finishes.
set -euo pipefail
umask 077

ACTION="${1:-}"
CONFIG_FILE="${ERPFORGE_STAGING_CONF:-/opt/erpforge/staging.env}"
if [[ ! -f "$CONFIG_FILE" ]]; then
  echo "ERROR: missing config file $CONFIG_FILE" >&2
  exit 1
fi
# shellcheck disable=SC1090
source "$CONFIG_FILE"

: "${PROD_DIR:=/opt/erpforge}"
: "${PROD_CONTAINER:=erpforge-erp-1}"
: "${PROD_DB:?PROD_DB is required}"
: "${STAGING_DOMAIN:?STAGING_DOMAIN is required}"
: "${STAGING_DB:?STAGING_DB is required}"
: "${STAGING_CONTAINER:=erpforge-staging-ephemeral}"
: "${STAGING_NET:=erpforge_frontend}"
: "${STAGING_ALIAS:=staging-erp}"
: "${STAGING_LOCAL_PORT:=8179}"
: "${STAGING_WORK_DIR:=/opt/erpforge-staging/ephemeral}"
: "${STAGING_FILESTORE_ROOT:=/opt/erpforge/filestore}"
: "${STAGING_IMAGE:=erpforge-community:20.0}"
: "${STAGING_MEM_LIMIT:=1024m}"
: "${STAGING_WORKERS:=2}"
: "${STAGING_OVERLAY_ADDONS_DIR:=}"
: "${STAGING_S3_ATTACH_BUCKET:=}"
: "${STAGING_S3_ATTACH_PREFIX:=attachments/}"
: "${STAGING_S3_REGION:=us-east-1}"

# Hard safety guards: never touch production DB or container.
if [[ "$STAGING_DB" == "$PROD_DB" ]]; then
  echo "STOP: STAGING_DB must not equal PROD_DB" >&2
  exit 2
fi
if [[ "$STAGING_CONTAINER" == "$PROD_CONTAINER" ]]; then
  echo "STOP: STAGING_CONTAINER must not equal PROD_CONTAINER" >&2
  exit 2
fi

exec 9>/tmp/erpforge-ephemeral-staging.lock
flock -n 9 || { echo "STOP: another staging operation is running" >&2; exit 2; }

log() { printf '[%s] %s
' "$(TZ=America/New_York date '+%H:%M:%S ET')" "$*"; }

pg_admin() {
  docker exec -i "$PROD_CONTAINER" sh -c 'PGPASSWORD="$PASSWORD" exec psql -h "$HOST" -U "$USER" -d postgres -At -v ON_ERROR_STOP=1' "$@"
}

pg_staging() {
  docker exec -i "$PROD_CONTAINER" sh -c 'PGPASSWORD="$PASSWORD" exec psql -h "$HOST" -U "$USER" -d "$1" -At -v ON_ERROR_STOP=1' _ "$STAGING_DB"
}

pg_prod_ro() {
  docker exec -i -e PGOPTIONS='-c default_transaction_read_only=on' "$PROD_CONTAINER" sh -c 'PGPASSWORD="$PASSWORD" exec psql -h "$HOST" -U "$USER" -d "$1" -At -v ON_ERROR_STOP=1' _ "$PROD_DB"
}

do_down() {
  local t0
  t0=$(date +%s.%N)
  log "Stopping and removing staging container $STAGING_CONTAINER (if present)"
  docker rm -f "$STAGING_CONTAINER" >/dev/null 2>&1 || true

  log "Dropping staging database $STAGING_DB (if present)"
  echo "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '$STAGING_DB' AND pid <> pg_backend_pid();" | pg_admin >/dev/null
  echo "DROP DATABASE IF EXISTS "$STAGING_DB";" | pg_admin >/dev/null

  log "Removing staging filestore and work directory"
  if [[ -n "$STAGING_DB" && "$STAGING_DB" != "$PROD_DB" ]]; then
    rm -rf "$STAGING_FILESTORE_ROOT/$STAGING_DB"
  fi
  rm -rf "$STAGING_WORK_DIR"

  local db_left
  db_left=$(echo "SELECT count(*) FROM pg_database WHERE datname = '$STAGING_DB';" | pg_admin)
  local elapsed
  elapsed=$(python3 -c "print(round($(date +%s.%N)-$t0, 1))")
  log "Teardown complete in ${elapsed}s (db_exists=$db_left, container_running=$({ docker inspect -f '{{.State.Running}}' "$STAGING_CONTAINER" 2>/dev/null || echo false; } | tail -n 1 | tr -d "\n"))"
}

do_status() {
  local running health db_exists fs_exists
  running=$({ docker inspect -f '{{.State.Running}}' "$STAGING_CONTAINER" 2>/dev/null || echo false; } | tail -n 1)
  health=$({ docker inspect -f '{{.State.Health.Status}}' "$STAGING_CONTAINER" 2>/dev/null || echo none; } | tail -n 1)
  db_exists=$(echo "SELECT count(*) FROM pg_database WHERE datname = '$STAGING_DB';" | pg_admin)
  fs_exists=no
  [[ -d "$STAGING_FILESTORE_ROOT/$STAGING_DB" ]] && fs_exists=yes
  echo "domain=$STAGING_DOMAIN"
  echo "container=$STAGING_CONTAINER running=$running health=$health"
  echo "database=$STAGING_DB exists=$db_exists"
  echo "filestore=$STAGING_FILESTORE_ROOT/$STAGING_DB exists=$fs_exists"
}

do_up() {
  local t0
  t0=$(date +%s.%N)
  log "Creating fresh neutralized staging copy for https://$STAGING_DOMAIN"

  # Ensure a clean slate if an earlier ephemeral copy exists
  if docker inspect "$STAGING_CONTAINER" >/dev/null 2>&1 || [[ "$(echo "SELECT count(*) FROM pg_database WHERE datname = '$STAGING_DB';" | pg_admin)" != "0" ]]; then
    log "Existing ephemeral staging copy detected; tearing it down first"
    do_down
  fi

  mkdir -p -m 700 "$STAGING_WORK_DIR" "$STAGING_WORK_DIR/config" "$STAGING_WORK_DIR/addons" "$STAGING_WORK_DIR/log"
  mkdir -p -m 700 "$STAGING_FILESTORE_ROOT/$STAGING_DB"

  # 1. Read-only dump of live DB
  local dump="$STAGING_WORK_DIR/prod.dump"
  log "Taking read-only pg_dump of $PROD_DB"
  docker exec -e PGOPTIONS='-c default_transaction_read_only=on' "$PROD_CONTAINER"     sh -c 'umask 077; PGPASSWORD="$PASSWORD" exec nice -n 15 pg_dump -h "$HOST" -U "$USER" -d "$1" --no-owner --no-privileges -Fc' _ "$PROD_DB" > "$dump"
  chmod 600 "$dump"
  log "Dump size: $(du -h "$dump" | cut -f1)"

  # 2. Restore into fresh staging DB
  log "Creating and restoring $STAGING_DB"
  echo "CREATE DATABASE "$STAGING_DB" OWNER erp_admin TEMPLATE template0;" | pg_admin >/dev/null
  docker exec -i "$PROD_CONTAINER"     sh -c 'PGPASSWORD="$PASSWORD" exec nice -n 15 pg_restore -h "$HOST" -U "$USER" -d "$1" --no-owner --no-privileges --role=erp_admin --single-transaction --exit-on-error' _ "$STAGING_DB" < "$dump"
  rm -f "$dump"

  # 3. Copy filestore on the encrypted filestore volume + sync S3 attachments read-only
  log "Copying filestore to encrypted volume ($STAGING_FILESTORE_ROOT/$STAGING_DB)"
  if [[ -d "$STAGING_FILESTORE_ROOT/$PROD_DB" ]]; then
    cp -a "$STAGING_FILESTORE_ROOT/$PROD_DB/." "$STAGING_FILESTORE_ROOT/$STAGING_DB/"
  fi
  if [[ -n "$STAGING_S3_ATTACH_BUCKET" ]]; then
    aws s3 sync "s3://$STAGING_S3_ATTACH_BUCKET/$STAGING_S3_ATTACH_PREFIX" "$STAGING_FILESTORE_ROOT/$STAGING_DB/" --only-show-errors --region "$STAGING_S3_REGION"
  fi
  chown -R 1000:1000 "$STAGING_FILESTORE_ROOT/$STAGING_DB" "$STAGING_WORK_DIR/log"

  # 4. Copy live addons + optional staging overlay addons
  cp -a "$PROD_DIR/addons/." "$STAGING_WORK_DIR/addons/"
  if [[ -n "$STAGING_OVERLAY_ADDONS_DIR" && -d "$STAGING_OVERLAY_ADDONS_DIR" ]]; then
    for d in "$STAGING_OVERLAY_ADDONS_DIR"/*; do
      [[ -d "$d" ]] || continue
      local mod
      mod=$(basename "$d")
      rm -rf "$STAGING_WORK_DIR/addons/$mod"
      cp -a "$d" "$STAGING_WORK_DIR/addons/$mod"
      log "Overlayed addon: $mod"
    done
  fi
  find "$STAGING_WORK_DIR/addons" -type d -name __pycache__ -exec rm -rf {} + 2>/dev/null || true
  chmod -R a+rX "$STAGING_WORK_DIR/addons"

  # 5. Neutralize BEFORE Odoo ever opens the database
  log "Applying HIPAA and outbound-integration neutralization to $STAGING_DB"
  pg_staging <<SQL
BEGIN;
DO \$\$ BEGIN
  IF current_database() <> '$STAGING_DB' THEN
    RAISE EXCEPTION 'Refusing to neutralize %', current_database();
  END IF;
END \$\$;

-- Mail: cancel queued/failed mail, remove ALL mail servers, disable fetchmail
UPDATE mail_mail SET state='cancel', failure_reason='Cancelled: staging neutralization'
  WHERE state IN ('outgoing','exception');
DELETE FROM ir_mail_server;
UPDATE fetchmail_server SET active=false;

-- Crons: disable all scheduled jobs and clear triggers
UPDATE ir_cron SET active=false;
DELETE FROM ir_cron_trigger;

-- SMS / Twilio / IAP / Webhooks / Push notifications
UPDATE sms_sms SET state='canceled' WHERE state NOT IN ('sent','canceled');
UPDATE ir_act_server SET webhook_url='neutralization - disable webhook' WHERE state='webhook';
DELETE FROM mail_push;
DELETE FROM mail_push_device;
UPDATE iap_account SET account_token='dummy_value+disabled';

-- Clear outbound integration parameters (Smartsheet, Twilio, Bedrock, xAI/Grok, Graph, Push, paid routing)
DELETE FROM ir_config_parameter WHERE key IN (
  'mail.web_push_vapid_private_key',
  'mail.web_push_vapid_public_key',
  'mail.sfu_server_key',
  'homecare_matching.live_paid_calls_token',
  'homecare_matching.live_paid_calls_dboid'
);
UPDATE ir_config_parameter SET value=''
  WHERE key ILIKE '%smartsheet%'
     OR key ILIKE '%twilio%'
     OR key ILIKE '%bedrock%'
     OR key ILIKE '%xai%'
     OR key ILIKE '%grok%'
     OR key ILIKE '%graph%'
     OR key ILIKE '%sms_api%';

-- Staging identity, URL, ribbon, mail block, and disabled paid location/routing
INSERT INTO ir_config_parameter(key, value, create_date, write_date)
SELECT k, v, now(), now() FROM (VALUES
  ('database.is_neutralized', 'True'),
  ('web.base.url', 'https://$STAGING_DOMAIN'),
  ('web.base.url.freeze', 'True'),
  ('erpforge_entra_sso.environment_label', 'Staging'),
  ('erpforge_entra_sso.block_outgoing_mail', 'true'),
  ('homecare_matching.routing_disabled', 'True'),
  ('homecare_matching.routing_provider', 'fake'),
  ('homecare.aws_location_enabled', 'False'),
  ('homecare.aws_location_daily_cap', '0'),
  ('homecare.aws_location_run_cap', '0'),
  ('homecare_matching.routing_in_background', 'False'),
  ('homecare_matching.paid_location_pass_allowed', 'False'),
  ('homecare_matching.one_time_spend_cap', '0'),
  ('homecare_matching.monthly_spend_cap', '0')
) AS x(k, v)
ON CONFLICT(key) DO UPDATE SET value = excluded.value, write_date = now();

-- Fresh database UUID so staging never matches live identity
UPDATE ir_config_parameter SET value = gen_random_uuid()::text WHERE key = 'database.uuid';
COMMIT;
SQL

  # 6. Build staging odoo.conf (read-only mount, no live S3 writes, crons off)
  cp "$PROD_DIR/odoo.conf" "$STAGING_WORK_DIR/config/odoo.conf"
  sed -i -E '/^[[:space:]]*(db_name|dbfilter|list_db|workers|max_cron_threads|proxy_mode|limit_memory_soft|limit_memory_hard|http_interface|logfile|data_dir|addons_path|s3_attachment_[a-z_]+)[[:space:]]*=/d' "$STAGING_WORK_DIR/config/odoo.conf"
  cat >> "$STAGING_WORK_DIR/config/odoo.conf" <<CONF

; ---- EPHEMERAL STAGING overrides ----
db_name = $STAGING_DB
dbfilter = ^$STAGING_DB$
list_db = False
proxy_mode = True
workers = $STAGING_WORKERS
max_cron_threads = 0
limit_memory_soft = 536870912
limit_memory_hard = 805306368
http_interface = 0.0.0.0
data_dir = /var/lib/erp
logfile = /var/log/erp/odoo.log
addons_path = /opt/erp/src/odoo/addons,/opt/erp/auto/addons,/opt/erp/custom/src/private,/mnt/extra-addons
s3_attachment_enabled = False
CONF
  chown 1000:1000 "$STAGING_WORK_DIR/config/odoo.conf"
  chmod 600 "$STAGING_WORK_DIR/config/odoo.conf"

  # 7. Build container env file (same encryption keys + Entra SSO as prod; outbound creds omitted)
  local env_file="$STAGING_WORK_DIR/container.env"
  : > "$env_file"
  chmod 600 "$env_file"
  python3 - "$PROD_DIR/.env" "$env_file" "$STAGING_DB" "$STAGING_DOMAIN" <<'PY'
import sys
prod_env, out_env, stg_db, stg_domain = sys.argv[1:]
kv = {}
for line in open(prod_env, encoding="utf-8"):
    s = line.strip()
    if not s or s.startswith("#") or "=" not in s:
        continue
    k, v = s.split("=", 1)
    kv[k.strip()] = v.strip()

mapping = {
    "HOST": kv.get("DB_HOST", ""),
    "PORT": kv.get("DB_PORT", "5432"),
    "USER": kv.get("DB_USER", "erp_admin"),
    "PASSWORD": kv.get("DB_PASSWORD", ""),
    "POSTGRES_DB": stg_db,
    "ERPFORGE_ENTRA_TENANT_ID": kv.get("ERPFORGE_ENTRA_TENANT_ID", ""),
    "ERPFORGE_ENTRA_CLIENT_ID": kv.get("ERPFORGE_ENTRA_CLIENT_ID", ""),
    "ERPFORGE_ENTRA_CLIENT_SECRET": kv.get("ERPFORGE_ENTRA_CLIENT_SECRET", ""),
    "ERPFORGE_ENTRA_SSO_ONLY": "true",
    "ERPFORGE_ENTRA_BASE_URL": f"https://{stg_domain}",
    "ERPFORGE_ENVIRONMENT_LABEL": "Staging",
    "ERPFORGE_BLOCK_OUTGOING_MAIL": "true",
    "HOMECARE_ENCRYPTION_KEY": kv.get("HOMECARE_ENCRYPTION_KEY", ""),
    "HOMECARE_BLIND_INDEX_KEY": kv.get("HOMECARE_BLIND_INDEX_KEY", ""),
}
with open(out_env, "w", encoding="utf-8") as f:
    for k, v in mapping.items():
        f.write(f"{k}={v}" + chr(10))
PY

  # 8. Upgrade erpforge_entra_sso on staging so ribbon + mail block are active
  log "Upgrading erpforge_entra_sso on $STAGING_DB"
  docker run --rm     --env-file "$env_file"     --memory "$STAGING_MEM_LIMIT"     -v "$STAGING_FILESTORE_ROOT/$STAGING_DB:/var/lib/erp/filestore/$STAGING_DB"     -v "$STAGING_WORK_DIR/log:/var/log/erp"     -v "$STAGING_WORK_DIR/config/odoo.conf:/etc/erp/odoo.conf:ro"     -v "$STAGING_WORK_DIR/addons:/mnt/extra-addons:ro"     "$STAGING_IMAGE"     odoo -d "$STAGING_DB" -u erpforge_entra_sso --stop-after-init --no-http --max-cron-threads=0 --log-level=warn     > "$STAGING_WORK_DIR/log/upgrade-entra.log" 2>&1

  # 9. Start ephemeral staging container attached to Caddy's frontend network
  log "Starting $STAGING_CONTAINER on network $STAGING_NET (alias $STAGING_ALIAS)"
  docker run -d     --name "$STAGING_CONTAINER"     --restart no     --memory "$STAGING_MEM_LIMIT"     --network "$STAGING_NET"     --network-alias "$STAGING_ALIAS"     -p "127.0.0.1:$STAGING_LOCAL_PORT:8069"     --env-file "$env_file"     -v "$STAGING_FILESTORE_ROOT/$STAGING_DB:/var/lib/erp/filestore/$STAGING_DB"     -v "$STAGING_WORK_DIR/log:/var/log/erp"     -v "$STAGING_WORK_DIR/config/odoo.conf:/etc/erp/odoo.conf:ro"     -v "$STAGING_WORK_DIR/addons:/mnt/extra-addons:ro"     --health-cmd "curl -fsS http://127.0.0.1:8069/web/login >/dev/null || exit 1"     --health-interval 10s     --health-timeout 5s     --health-retries 18     "$STAGING_IMAGE"     odoo > /dev/null

  local st=starting
  for _ in $(seq 1 60); do
    st=$(docker inspect -f '{{.State.Health.Status}}' "$STAGING_CONTAINER" 2>/dev/null || echo unknown)
    [[ "$st" == healthy ]] && break
    sleep 2
  done

  local elapsed
  elapsed=$(python3 -c "print(round($(date +%s.%N)-$t0, 1))")
  log "Staging ready in ${elapsed}s (health=$st, url=https://$STAGING_DOMAIN, loopback=http://127.0.0.1:$STAGING_LOCAL_PORT)"
  [[ "$st" == healthy ]] || { echo "ERROR: staging container not healthy ($st)" >&2; exit 1; }
}

case "$ACTION" in
  up) do_up ;;
  down) do_down ;;
  status) do_status ;;
  *) echo "Usage: $0 {up|down|status}" >&2; exit 2 ;;
esac
