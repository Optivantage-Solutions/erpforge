# On-Demand Ephemeral Staging Runbook

<!-- SPDX-License-Identifier: Apache-2.0 -->

Use a permanent staging URL (for example `https://staging.<client-domain>`) backed by an **on-demand neutralized copy** that exists only during review and is torn down once the change goes live. No standing copy of production or patient data is kept between reviews.

## Prerequisites (one-time per client)

1. **DNS**: Add an `A` record for `staging.<client-domain>` pointing to the host's public IP (TTL 300s). Caddy automatically issues a Let's Encrypt certificate once DNS resolves.
2. **Microsoft Entra ID**: Add `https://staging.<client-domain>/auth_entra/callback` (Web Redirect URI) to the client's Entra app registration (and optionally `https://staging.<client-domain>/auth_entra/backchannel_logout`).
3. **Caddy**: Add a site block for `staging.<client-domain>` that proxies to `127.0.0.1:8179` (the staging container's loopback-bound port, keeping staging off the live Docker network), blocks `/web/database*`, sends `X-Robots-Tag: noindex, nofollow, noarchive`, serves `/robots.txt` disallowing all crawlers, and uses `handle_errors` (502/503/504) to render an offline placeholder page when no staging copy is running.
4. **Config**: Create `/opt/erpforge/staging.env` with:
   - `PROD_DB`, `STAGING_DOMAIN`, `STAGING_DB` (must contain `staging`, lowercase alphanumeric/underscore only)
   - `STAGING_ROOT=/opt/erpforge-staging` (must not equal, sit inside, or be a parent of `/opt/erpforge` or `/opt/erpforge/filestore`)
   - Optional `STAGING_DNS_SERVERS` (comma-separated non-loopback IPv4 resolver IPs; defaults to non-loopback `nameserver` entries from `/etc/resolv.conf`)
   - Optional `STAGING_NON_STAGING_DB_CONNECT_ROLES` (extra legitimate roles besides the RDS admin that need `CONNECT` on non-staging DBs once `PUBLIC` `CONNECT` is revoked)
   - Optional `STAGING_PASSTHROUGH_ENV_KEYS` (comma-separated list of vertical-specific keys such as encryption keys to pass from `/opt/erpforge/.env`)
   - Optional `STAGING_EXTRA_NEUTRALIZE_SQL` (path to a vertical/client-specific neutralization SQL file — for example `/opt/erpforge/thrive-neutralize.sql` to disable routing/AWS Location settings on Thrive. If configured, the script fails closed when the file is missing or unreadable.)

## Security & isolation guarantees

- **Dedicated IPv6-disabled network & pre-start subnet firewall (no host-wide IMDS change):** Live production containers on AWS may rely on the EC2 instance role via IMDS (for example S3 attachments), so the script does **not** change host-wide IMDS hop limits. Instead, it creates a dedicated Docker bridge network (`erpforge-staging-net`, `--ipv6=false`, `enable_icc=false`) and installs subnet-scoped `iptables` rules **before any staging container starts** (covering both the module-upgrade container and the main container):
  - `DOCKER-USER` -> `ERPFORGE_STG_EGRESS`: drops `169.254.169.254` / `169.254.170.2`, allows DNS only to the intended resolver IP(s), allows TCP to the configured PostgreSQL host:port, allows HTTPS (443) only to resolved Microsoft Entra sign-in IPs (failing closed), and drops all other egress.
  - `INPUT` -> `ERPFORGE_STG_INPUT`: blocks all new connections from the staging bridge/subnet to the host (bridge gateway, SSH, host services).
- **Dedicated least-privilege DB role (RDS non-superuser safe):** Staging receives a freshly generated role (`STAGING_DB_ROLE`) with a random password. The script revokes `CONNECT, TEMP` from `PUBLIC` on non-staging databases, explicitly grants `CONNECT` to legitimate roles, verifies with `has_database_privilege()` that the staging role cannot connect to `PROD_DB` or any other non-staging database, and transfers staging DB/object ownership via `GRANT <role> TO current_user` -> `ALTER ... OWNER` -> `REVOKE <role> FROM current_user` so it works with AWS RDS `rds_superuser` admins.
- **Path & deletion guards:** `STAGING_DB`, `STAGING_DB_ROLE`, `STAGING_CONTAINER`, and `STAGING_DOCKER_NETWORK` are validated against strict patterns; `STAGING_ROOT` is rejected if equal to, inside, or a parent of any live directory; `STAGING_WORK_DIR` and `STAGING_FILESTORE_DIR` must stay strictly inside `STAGING_ROOT` (never symlinks).
- **Ordered teardown & automatic cleanup on failed create:** Teardown removes all staging containers and confirms they are gone **before** removing firewall rules and the staging network, then drops the DB, role, filestore, and work dir and fails non-zero unless every artifact is confirmed removed. Any error during `up` runs the same cleanup automatically.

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
