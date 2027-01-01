# On-Demand Ephemeral Staging Runbook

<!-- SPDX-License-Identifier: Apache-2.0 -->

Use a permanent staging URL (for example `https://staging.<client-domain>`) backed by an **on-demand neutralized copy** that exists only during review and is torn down once the change goes live. No standing copy of production or patient data is kept between reviews.

## Prerequisites (one-time per client)

1. **DNS**: Add an `A` record for `staging.<client-domain>` pointing to the host's public IP (TTL 300s). Caddy automatically issues a Let's Encrypt certificate once DNS resolves.
2. **Microsoft Entra ID**: Add `https://staging.<client-domain>/auth_entra/callback` (Web Redirect URI) to the client's Entra app registration (and optionally `https://staging.<client-domain>/auth_entra/backchannel_logout`).
3. **Caddy**: Add a site block for `staging.<client-domain>` that proxies normal requests to `staging-erp:8069` and `/websocket*` and `/longpolling*` to `staging-erp:8072`, blocks `/web/database*`, sends `X-Robots-Tag: noindex, nofollow, noarchive`, serves `/robots.txt` disallowing all crawlers, and uses `handle_errors` (502/503/504) to render an offline placeholder page when no staging copy is running. The script attaches the running Caddy container (`STAGING_CADDY_CONTAINER`, default `erpforge-caddy-1`) to the dedicated staging network after the firewall is in place, and gives the staging container the `staging-erp` alias (`STAGING_ALIAS`). Caddy stays on its existing networks and is not restarted. Do not point Caddy at the container's loopback address `127.0.0.1:8179`.
4. **Config**: Create `/opt/erpforge/staging.env` with:
   - `PROD_DB`, `STAGING_DOMAIN`, `STAGING_DB` (must contain `staging`, lowercase alphanumeric/underscore only)
   - `STAGING_ROOT=/opt/erpforge-staging` (must not equal, sit inside, or be a parent of `/opt/erpforge` or `/opt/erpforge/filestore`)
   - Optional `STAGING_DNS_SERVERS` (comma-separated non-loopback IPv4 resolver IPs; defaults to non-loopback `nameserver` entries from `/etc/resolv.conf`)
   - `STAGING_APP_DB_ROLE` (the application's database role, used by the default database connection lockdown)
   - Optional `STAGING_NON_STAGING_DB_CONNECT_ROLES` (extra legitimate roles besides the RDS admin that need `CONNECT` on non-staging DBs once `PUBLIC` `CONNECT` is revoked)
   - Optional `STAGING_PASSTHROUGH_ENV_KEYS` (comma-separated list of vertical-specific keys such as encryption keys to pass from `/opt/erpforge/.env`)
   - Optional `STAGING_EXTRA_NEUTRALIZE_SQL` (path to a vertical/client-specific neutralization SQL file — for example `/opt/erpforge/thrive-neutralize.sql` to disable routing/AWS Location settings on Thrive. If configured, the script fails closed when the file is missing or unreadable.)

## Security & isolation guarantees

- **Dedicated IPv6-disabled network & pre-start subnet firewall (no host-wide IMDS change):** Live production containers on AWS may rely on the EC2 instance role via IMDS (for example S3 attachments), so the script does **not** change host-wide IMDS hop limits. Instead, it creates a dedicated Docker bridge network (`erpforge-staging-net`, `--ipv6=false`, `enable_icc=false`) and installs subnet-scoped `iptables` rules **before any staging container starts** (covering both the module-upgrade container and the main container):
  - `DOCKER-USER` -> `ERPFORGE_STG_EGRESS`: drops `169.254.169.254` / `169.254.170.2`, allows DNS only to the intended resolver IP(s), allows TCP to the configured PostgreSQL host:port, allows HTTPS (443) only to resolved Microsoft Entra sign-in IPs (failing closed), and drops all other egress.
  - `INPUT` -> `ERPFORGE_STG_INPUT`: blocks all new connections from the staging bridge/subnet to the host (bridge gateway, SSH, host services).
- **Caddy routing:** Caddy receives a reserved address on the staging network. The firewall lets that address open connections only to the main staging container on TCP 8069 and 8072; staging cannot initiate connections to Caddy. Caddy's traffic on its existing networks is unchanged. The watchdog reconnects Caddy if it is recreated while staging is running. Teardown disconnects Caddy before deleting the staging network.
- **Firewall monitoring:** `status` prints the installed firewall rules and checks them. If a required rule or chain is missing or changed, it stops the staging containers and returns an error. A background watchdog started by `up` performs the same check every 10 seconds (`STAGING_FIREWALL_CHECK_INTERVAL`); its log is in the staging work directory under `log/firewall-watch.log`. No host cron job is used. Stopping retains the database and files for investigation; run `down` and then `up` to recreate a protected copy.
- **Dedicated least-privilege DB role (RDS non-superuser safe):** Staging receives a freshly generated role (`STAGING_DB_ROLE`) with a random password. `up` never changes connection permissions on non-staging databases. It performs a read-only preflight for `PUBLIC` access before replacing an existing copy or dumping production, then creates the staging role and verifies with `has_database_privilege()` that it cannot connect to `PROD_DB` or any other non-staging database. If access is possible, `up` refuses and cleans up the new copy. Ownership is transferred via `GRANT <role> TO current_user` -> `ALTER ... OWNER` -> `REVOKE <role> FROM current_user` for AWS RDS non-superuser admins.
- **Neutralization:** Before Odoo opens the staging database, the script disables webhooks, deletes web push subscriptions, devices, and push keys, disables IAP account tokens, and writes the translated company report footer as JSON.
- **Path & deletion guards:** `STAGING_DB`, `STAGING_DB_ROLE`, `STAGING_CONTAINER`, and `STAGING_DOCKER_NETWORK` are validated against strict patterns; `STAGING_ROOT` is rejected if equal to, inside, or a parent of any live directory; `STAGING_WORK_DIR` and `STAGING_FILESTORE_DIR` must stay strictly inside `STAGING_ROOT` (never symlinks).
- **Ordered teardown & automatic cleanup on failed create:** Teardown keeps the firewall watchdog running until it has removed all staging containers and confirmed they are gone; only then does it stop the watchdog. It confirms container removal **before** removing firewall rules and the staging network, then drops the DB, role, filestore, and work dir and fails non-zero unless every artifact is confirmed removed. Any error during `up` runs the same cleanup automatically.

## Default database connection lockdown (every client)

Every new client database server should restrict database connections by default, including clients that do not run staging. This works with Amazon RDS (a non-superuser administrator, such as a member of `rds_superuser`) and with plain PostgreSQL (a superuser or the database owner). Applying or reverting it on an existing server requires the database owner's approval.

Configuration in `/opt/erpforge/staging.env` (or `ERPFORGE_STAGING_CONF`):

- `STAGING_APP_DB_ROLE`: the PostgreSQL role the application connects as (`db_user` in `odoo.conf`). Set this for every client. If unset, the administrator used by the script is assumed to be the application role, for compatibility with existing installations.
- `STAGING_NON_STAGING_DB_CONNECT_ROLES`: optional comma-separated list of other legitimate roles, such as backup, reporting, deployment, or API integration roles that connect directly to PostgreSQL. Web logins and integrations that go through the application use the application's database role.
- `STAGING_LOCKDOWN_BACKUP_DIR`: optional private directory for rollback snapshots. Defaults to `$PROD_DIR/backups/db-lockdown`.

The staging role (`STAGING_DB_ROLE`) and `PUBLIC` cannot be added to these lists.

Review the current state and print the proposed SQL:

```bash
/opt/erpforge/scripts/ephemeral-staging.sh lockdown-db --check
/opt/erpforge/scripts/ephemeral-staging.sh lockdown-db --dry-run
```

`--check` is read-only and reports each database as locked or open. After lockdown it also notes other login roles that can still connect. Before applying, check `pg_stat_activity` and all jobs and services on the host to identify every database user. `--dry-run` only prints SQL.

After approval:

```bash
/opt/erpforge/scripts/ephemeral-staging.sh lockdown-db --confirm-approved-lockdown
/opt/erpforge/scripts/ephemeral-staging.sh lockdown-db --verify
```

The command first saves the current database permissions in a private (mode 600) JSON snapshot. It then runs one transaction: it grants `CONNECT` to each database owner, the current administrator, `STAGING_APP_DB_ROLE`, and `STAGING_NON_STAGING_DB_CONNECT_ROLES`, grants `TEMP` to the additional configured roles, and revokes `CONNECT, TEMP` from `PUBLIC`. Every database is discovered at run time. It skips the staging database, databases that do not allow connections, and AWS-managed `rdsadmin`. If the administrator cannot change a database, or a configured role does not exist, it stops without changing anything. Re-running it is safe and keeps the original rollback snapshot while the lockdown is in place.

`--verify` is read-only and exits non-zero if a database is not locked, a required role lacks access, or the staging role can connect. Applying also runs this verification. Afterwards, confirm the application's login page, sign-in provider, integrations, and backup job still work. The change does not terminate existing connections.

The permissions remain after staging teardown. Any later database created on the same server must also be locked down before another staging copy is created.

### Rollback

Preview the saved rollback SQL, then restore the previous permissions:

```bash
/opt/erpforge/scripts/ephemeral-staging.sh lockdown-db --rollback-dry-run
/opt/erpforge/scripts/ephemeral-staging.sh lockdown-db --rollback --confirm-approved-rollback
```

Both accept an optional snapshot path; otherwise they use the latest snapshot. Rollback runs in one transaction and refuses if a database was recreated or changed owner. Databases deleted since the snapshot are skipped. Rollback reopens any public access that existed before, so use it only for recovery.

### RDS and plain PostgreSQL

The permissions are the same on both. The script runs `psql` through the application container as that container's configured database user. That user must be a superuser or have the privileges of each database owner. If it does not, stop and have the database owner apply the change; do not grant the application additional privileges just to run this command. Keep network firewalls and `pg_hba.conf` controls in place.

## Standard staging step (every release)

1. **Create a fresh neutralized staging copy:**
   ```bash
   /opt/erpforge/scripts/staging-up.sh
   # or: /opt/erpforge/scripts/ephemeral-staging.sh up
   ```
2. **Test and review** the candidate PR/release at `https://staging.<client-domain>`.
3. **Deploy to production** once approved (after taking a verified backup of production).
4. **Tear down staging immediately after go-live (or when review ends):**
   ```bash
   /opt/erpforge/scripts/staging-down.sh
   # or: /opt/erpforge/scripts/ephemeral-staging.sh down
   ```
