# New client Odoo checklist

The standard for every client Odoo. Each new client follows this list, and each
existing client is brought in line with it. The scripts in
[`scripts/client-standard/`](../scripts/client-standard/) automate the parts that
can be checked or filled by machine. Anything they cannot do yet is marked
**manual**.

Client-specific values (names, logo, address, domain, Microsoft IDs) come from a
per-client config file. Start from
[`scripts/client-standard/example-client.yaml`](../scripts/client-standard/example-client.yaml).
Keep the filled-in file outside this repository; real client configs are ignored
by git. Never put passwords, client secrets or API keys in it.

## Names

Every client has two names:

| Name | Config key | Where it is used |
|---|---|---|
| Friendly display name | `company.display_name` (or `signin.display_name`) | Sign-in page, welcome text, "employees of ..." text |
| Legal company name | `company.legal_name` | Company record (`res.company.name`), official documents, reports |

The welcome line on the sign-in page is "Welcome to {display name}" unless the
optional sign-in "Welcome headline" (`signin.welcome_headline`) is set. When the
sign-in display name is empty, the sign-in module falls back to the company
name, then to a neutral default. The sign-in logo falls back to the company
logo, and the homepage link falls back to the company website. So seeding fills
the company record first, and only fills a sign-in field when it should differ
from that fallback.

## Before starting

- [ ] Owner approval for the new client and its host.
- [ ] Private config file filled in and checked: `python3 scripts/client-standard/client_standard.py check --config <file>`.
- [ ] Logo as PNG, and the administrator headshot if one is used.

## 1. Provisioning (manual, scripted where the host tooling allows)

- [ ] Tenant container (shared host) or database (dedicated host) created, no demo data.
- [ ] `odoo.conf`: `db_name` set, `dbfilter = ^<database>$`, `list_db = False`, `proxy_mode = True`.
- [ ] `web.base.url` = `https://<domain>` and `web.base.url.freeze = True`.
- [ ] Container publishes no host ports; only the reverse proxy reaches it.
- [ ] Database connections locked down, on both RDS and plain PostgreSQL. Set `STAGING_APP_DB_ROLE` to the application's database role and list any separate integration or backup roles in `STAGING_NON_STAGING_DB_CONNECT_ROLES`. Run `lockdown-db --check` and `--dry-run`, then `--confirm-approved-lockdown` and `--verify`, as described in the [database connection lockdown runbook](ephemeral-staging-runbook.md#default-database-connection-lockdown-every-client). Keep the rollback snapshot.

## 2. HTTPS and reverse proxy (manual)

- [ ] DNS record for the domain points at the host (DNS only, not proxied, when the proxy gets its own certificate).
- [ ] Site block serves HTTPS with an automatically renewed certificate.
- [ ] Plain HTTP redirects to HTTPS.
- [ ] `/web/database` and `/web/database/*` are blocked with a `handle` block placed before the catch-all proxy. A bare `respond` can be ordered after the catch-all and never run.
- [ ] Websockets: route `/websocket*` and `/longpolling*` with Caddy `reverse_proxy`, before the catch-all. When `workers` is greater than 0, send them to `gevent_port` (default 8072). When `workers = 0` (the Odoo default if unset), Odoo does not start a gevent process, so send them to the main HTTP port (default 8069). Caddy handles the upgrade automatically. Recheck this route whenever the worker count changes.
- [ ] Worker count and Caddy routing: set `workers` on each tenant in the shared-host manifest (then run `shared-tenant render`). If `workers` is omitted, render, add, and remove preserve each existing tenant's count, including during dry runs, and stop with an error if that count is unknown or conflicting. Only a new tenant defaults to 0; an explicit `workers: 0` switches to a single process.
- [ ] Single-host Compose keeps the worker count in `odoo.conf` when `ODOO_WORKERS` is unset and passes the same effective count to Caddy. Set `ODOO_WORKERS` explicitly to change it, or to 0 for a new deployment. Recreate both containers after changing it; rebuilding an older ERP image is required for this synchronization.
- [ ] Dedicated AWS host: `bootstrap-host.sh --workers N` sets the count; rerunning without `--workers` preserves the existing value.
- [ ] Audit shared and single-host Odoo with `--container <Odoo container>` so the audit reads the container's command and environment, even when `odoo.conf` is only inside the container. Add `--caddy-container <Caddy container>` to check the running Caddy setting. `--compose <docker-compose.yml>` checks the rendered Compose file instead. The audit fails if the container and `odoo.conf` disagree.
- [ ] A websocket upgrade to `https://<domain>/websocket` returns **101 Switching Protocols**. Include `Origin: https://<domain>`, because Odoo rejects upgrades without it. A failed upgrade shows users "Real-time connection lost". Run:

  ```bash
  curl --http1.1 --max-time 5 -i \
    -H 'Connection: Upgrade' -H 'Upgrade: websocket' \
    -H 'Sec-WebSocket-Version: 13' \
    -H 'Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==' \
    -H 'Origin: https://<domain>' https://<domain>/websocket
  ```

  The first response line must be `HTTP/1.1 101`. Curl may exit with a timeout afterwards because the websocket stays open; the status line is what matters.

- [ ] Reload the proxy gracefully instead of restarting it when other sites share it.

## 3. Backups

- [ ] Daily backup job for this tenant (database dump and filestore) to private, encrypted storage.
- [ ] Before every change: a manual backup, verified by reading it back (dump readable, table count, filestore files).

## 4. Mail

- [ ] No outgoing mail server until the owner approves mail.
- [ ] Optionally point `smtp_server` at a closed local port so any send fails instead of leaving the host.
- [ ] Seeding and user setup run with mail-suppressing context, so no invitation or notice is queued.

## 5. Users

- [ ] Operator administrator: login and email are the `admin_user.login` in the config, administrator rights, no password (signs in with Microsoft).
- [ ] Assistant user for automation: API key only, random password not stored, no second factor. Store the key in the secret store and record its expiry.
- [ ] Default administrator (uid 2, `admin`) archived.
- [ ] `auth_ldap` not installed: it would bypass strict Microsoft-only sign-in.

## 6. Microsoft sign-in

- [ ] `erpforge_entra_sso` installed at the standard version (`standard.entra_sso_version`, 20.0.1.5.1) or newer.
- [ ] Microsoft app registration: single tenant; redirect `https://<domain>/auth_entra/callback`; scopes openid, profile, email; email claim in the ID token; assignment required, only approved users assigned.
- [ ] Tenant ID and client ID stored in the database parameters; client secret copied from the secret store; expiry recorded in `erpforge_entra_sso.client_secret_expires` and in the secret store.
- [ ] `erpforge_entra_sso.sso_only = true` and `erpforge_entra_sso.sso_only_strict = true`.
- [ ] Break-glass off (`erpforge_entra_sso.break_glass_enabled = false`), password allowlist empty.
- [ ] Sign-up by invitation only (`auth_signup.invitation_scope = b2b`), password reset off (`auth_signup.reset_password = False`).
- [ ] If the environment variable `ERPFORGE_ENTRA_SSO_ONLY` is set, record it: it overrides the database setting.

## 7. Break-glass (manual)

- [ ] Recovery procedure written in the host's private admin notes: who may run it, server-side steps to turn strict mode off and restore access, and how to return to Microsoft-only afterwards.
- [ ] Recovery tested in a transaction and rolled back, or on a staging copy.

## 8. Branded sign-in

Needs `erpforge_entra_sso` **20.0.1.5.1** or newer, which includes the sign-in branding fields.

- [ ] Display name (friendly name).
- [ ] Logo: leave empty to use the company logo unless a separate sign-in logo is wanted.
- [ ] Short description.
- [ ] Homepage: leave empty to use the company website.
- [ ] Support contact.
- [ ] Brand color (hex).
- [ ] Welcome headline, only when the welcome line should differ from "Welcome to {display name}".
- [ ] Support contact: leave empty to use the sign-in module's default support contact.

## 9. Seed data

A new database must not stay blank. Run the seed as a dry run first:

```bash
python3 scripts/client-standard/client_standard.py seed --config <private config> \
  | <odoo shell command for the database>
```

The dry run is read-only. For each field it prints FILL (empty, would be
filled), OK (already the standard value), SKIP (a different value exists and is
never overwritten), FALLBACK (left empty so the sign-in page uses the company
value), PENDING (field not installed yet) or NO_VALUE (nothing in the config).

Only empty values are filled. These Odoo defaults count as empty: company name
"My Company", the default logo, the default avatar (the image is compared with
Odoo's generated initials avatar and placeholder images), and timezone UTC.
Archived users are skipped entirely. If the plan contains any error, the seed
aborts without writing or committing.

The address is treated as one group. If an existing part of the address differs
from the config, the whole existing address is left unchanged, so two addresses
are not mixed. Odoo copies company address fields to the company's child
contacts of type contact, including child contacts that already have an address.
Check those child contacts before filling or replacing a company address.

Three optional replacements are off by default and can each be enabled alone:
`--replace legal_name`, `--replace address` (all address fields together) and
`--replace logo`. Every dry run lists the old and new values of these optional
replacements. Replacing the legal name does not change the sign-in display name.
An enabled replacement still needs approval and a verified backup before it is
applied to a live database.

- [ ] Company name = legal name.
- [ ] Company logo.
- [ ] Address, phone, website, email (company record only).
- [ ] Timezone America/New_York, currency USD, date format MM/DD/YYYY.
- [ ] Sign-in display name and the other sign-in fields, once the branding release is installed.
- [ ] Administrator photo, name and title (`admin_user.title`, stored in the user's contact field `res.partner.function`, shown as Job Position).
- [ ] Apply only after the dry run is reviewed and, on a live database, after the owner's go-ahead and a verified backup: add `--apply --commit`. `--apply` without `--commit` rehearses the writes and rolls them back.

## Products app

Applies to every client with Sales or Inventory installed.

- [ ] `erpforge_products_app` from `Optivantage-Solutions/optivantage-odoo-apps` is installed at version 20.0.1.0.0 or newer. On an existing client, install it on staging or a test copy first and get the owner's approval before a live change.
- [ ] If `erpforge_showroom_catalog` is installed, the automatically installed `erpforge_products_app_showroom` integration is installed too.
- [ ] The home screen shows **Products** and opens product templates with photos, with a list view. Categories show only visible categories when the showroom catalog is installed.
- [ ] Sales, Inventory and Purchase users can see the app; portal users cannot. **Categories** is visible only to managers, and **Product Variants** only when product variants are enabled.
- [ ] Any client-specific visibility, hidden categories or extra search fields are set with `erpforge_products_app.*` system parameters, not by copying or changing the addon.
- [ ] To opt a client out intentionally, set `standard.products_app: disabled` in its private config; otherwise the database audit requires the addon.

## 10. Verification

```bash
python3 scripts/client-standard/client_standard.py audit --config <private config> \
  | <odoo shell command for the database>

scripts/client-standard/host_audit.sh --domain <domain> --database <database> \
  --conf <odoo.conf> --caddy <site file> --container <Odoo container> \
  --backup-name <tenant>
```

- [ ] `ephemeral-staging.sh lockdown-db --verify` passes for the database server.
- [ ] Every database check passes: module versions, sign-in security, URL, users, company data, administrator photo, mail.
- [ ] Every host and public check passes: config, Caddy block, daily backup, HTTPS, redirect, database manager blocked, Microsoft-only login page, websocket upgrade returns 101, Caddy websocket routing matches workers, runtime workers agree with odoo.conf.
- [ ] Administrator can sign in with Microsoft (owner or client confirms).

## Upgrading a client

- [ ] Before every module upgrade, follow [Releasing and upgrading modules](module-releases.md) and run its pre-upgrade check.
- [ ] After an upgrade, run `ephemeral-staging.sh lockdown-db --verify` to check existing and newly added databases.
- [ ] Upgrade module by module in order. Put each module's new code on disk only for its own upgrade step, or upgrade every module whose code changed in one `-u` run.

On December 30, 2026, an upgrade failed because `erpforge_entra_sso` 1.6.2 code
was on disk before the `homecare_*` modules were upgraded. The shared registry
load read the new SSO code and failed because the `entra_home_greeting` column
did not exist yet.

## Drift

Run the same audit on every client on a schedule or after each upgrade. Record
results outside this repository. Fix drift on staging or a test copy first; a
live change needs the owner's approval.
