# On-Demand Ephemeral Staging Runbook

<!-- SPDX-License-Identifier: Apache-2.0 -->

Use a permanent staging URL (for example `https://staging.<client-domain>`) backed by an **on-demand neutralized copy** that exists only during review and is torn down once the change goes live. No standing copy of production or patient data is kept between reviews.

## Prerequisites (one-time per client)

1. **DNS**: Add an `A` record for `staging.<client-domain>` pointing to the host's public IP (TTL 300s). Caddy automatically issues a Let's Encrypt certificate once DNS resolves.
2. **Microsoft Entra ID**: Add `https://staging.<client-domain>/auth_entra/callback` (Web Redirect URI) to the client's Entra app registration (and optionally `https://staging.<client-domain>/auth_entra/backchannel_logout`).
3. **Caddy**: Add a site block for `staging.<client-domain>` that proxies to `staging-erp:8069` / `staging-erp:8072`, blocks `/web/database*`, sends `X-Robots-Tag: noindex, nofollow, noarchive`, serves `/robots.txt` disallowing all crawlers, and uses `handle_errors` (502/503/504) to render an offline placeholder page when no staging copy is running.
4. **Config**: Create `/opt/erpforge/staging.env` with:
   - `PROD_DB`, `STAGING_DOMAIN`, `STAGING_DB` (must contain `staging`, lowercase alphanumeric/underscore only)
   - `STAGING_ROOT=/opt/erpforge-staging` (strictly outside `/opt/erpforge` and `/opt/erpforge/filestore` so production backups never capture staging files)
   - Optional `STAGING_PASSTHROUGH_ENV_KEYS` (comma-separated list of vertical-specific keys such as encryption keys to pass from `/opt/erpforge/.env`)
   - Optional `STAGING_EXTRA_NEUTRALIZE_SQL` (path to a vertical/client-specific neutralization SQL file)

## Security & isolation guarantees

- **Per-container egress firewall (no host-wide IMDS change):** Live production containers on AWS may rely on the EC2 instance role via IMDS (for example S3 attachments), so the script does **not** change host-wide IMDS hop limits. Instead, it installs a per-container `iptables` chain (`ERPFORGE_STG_EGRESS`, hooked from `DOCKER-USER` only for the staging container's IP) that explicitly drops `169.254.169.254` / `169.254.170.2` and restricts outbound traffic to the PostgreSQL host:port, DNS, and Microsoft Entra sign-in HTTPS endpoints.
- **Dedicated least-privilege DB role:** Staging receives a freshly generated role (`STAGING_DB_ROLE`) with a random password, scoped only to `STAGING_DB` (`REVOKE ALL ON DATABASE PROD_DB`). Production admin credentials are never written to staging config or container env.
- **Path & deletion guards:** `STAGING_DB`, `STAGING_DB_ROLE`, and `STAGING_CONTAINER` are validated against strict patterns, and `STAGING_WORK_DIR` / `STAGING_FILESTORE_DIR` are canonicalized and required to stay strictly inside `STAGING_ROOT` (never symlinks, never inside production paths).
- **Automatic cleanup on failed create:** Any error during `up` triggers cleanup of the unneutralized dump, staging DB, role, container, filestore, and firewall rules.
- **Verified teardown:** `down` fails non-zero unless the container, DB, role, filestore, work directory, and firewall rules are all confirmed removed.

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
