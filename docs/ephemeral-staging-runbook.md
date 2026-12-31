# On-Demand Ephemeral Staging Runbook

<!-- SPDX-License-Identifier: Apache-2.0 -->

Use a permanent staging URL (for example `https://staging.<client-domain>`) backed by an **on-demand neutralized copy** that exists only during review and is torn down once the change goes live. No standing copy of production or patient data is kept between reviews.

## Prerequisites (one-time per client)

1. **DNS**: Add an `A` record for `staging.<client-domain>` pointing to the host's public IP (TTL 300s). Caddy automatically issues a Let's Encrypt certificate once DNS resolves.
2. **Microsoft Entra ID**: Add `https://staging.<client-domain>/auth_entra/callback` (Web Redirect URI) to the client's Entra app registration (and optionally `https://staging.<client-domain>/auth_entra/backchannel_logout`).
3. **Caddy**: Add a site block for `staging.<client-domain>` that proxies to `staging-erp:8069` / `staging-erp:8072`, blocks `/web/database*`, sends `X-Robots-Tag: noindex, nofollow, noarchive`, serves `/robots.txt` disallowing all crawlers, and uses `handle_errors` (502/503/504) to render an offline placeholder page when no staging copy is running.
4. **Config**: Create `/opt/erpforge/staging.env` with the client's `PROD_DB`, `STAGING_DOMAIN`, `STAGING_DB`, and filestore/attachment settings (no secrets stored in `staging.env`; DB, encryption, and Entra credentials are read from `/opt/erpforge/.env` at runtime).

## Standard staging step (every release)

1. **Create a fresh neutralized staging copy:**
   ```bash
   /opt/erpforge/scripts/staging-up.sh
   # or: /opt/erpforge/scripts/ephemeral-staging.sh up
   ```
   - Takes a read-only `pg_dump` of production and restores into `STAGING_DB`.
   - Copies filestore to the encrypted filestore volume and syncs S3 attachments read-only (`s3_attachment_enabled = False`).
   - Neutralizes **before** Odoo opens the DB: `database.is_neutralized = True`, fresh `database.uuid`, all `ir_mail_server` rows deleted, all `ir_cron` disabled, queued mail/SMS cancelled, webhooks/push/IAP/Smartsheet/Twilio/Bedrock/xAI/Graph parameters cleared, outbound env vars omitted, and code-level SMTP mail block enabled (`ERPFORGE_BLOCK_OUTGOING_MAIL=true`).
   - Keeps Microsoft-only SSO (`erpforge_entra_sso`) and live users intact, with a red **STAGING** ribbon and **Staging** sign-in page label.
2. **Test and review** the candidate PR/release at `https://staging.<client-domain>`.
3. **Deploy to production** once approved (after taking a verified backup of production).
4. **Tear down staging immediately after go-live (or if review ends):**
   ```bash
   /opt/erpforge/scripts/staging-down.sh
   # or: /opt/erpforge/scripts/ephemeral-staging.sh down
   ```
   - Stops and removes the staging container, drops `STAGING_DB`, and deletes the staging filestore and work directory.
   - Caddy automatically falls back to the offline placeholder page with zero reload and zero effect on production.
