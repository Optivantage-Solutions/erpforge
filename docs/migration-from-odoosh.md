# Migrating from Odoo.sh / Odoo Online Community to ErpForge

<!-- SPDX-License-Identifier: Apache-2.0 -->

This guide moves an **Odoo Community** database, filestore, and custom modules
from **Odoo.sh** (or an Odoo Online Community export) onto this AWS platform.
Enterprise / proprietary Odoo.sh-only features are out of scope.

> **Trademark note.** Odoo, Odoo.sh, and Odoo Online are trademarks of Odoo S.A.
> This project is independent and not affiliated with or endorsed by Odoo S.A.

## Prerequisites

- A working `tenant.yaml` (`erpforge init` or `examples/tenant.yaml` /
  `examples/tenant-shared.yaml`)
- Target stack applied (`dedicated-standard`, `dedicated-hipaa`, or
  `shared-host`)
- SSM Session Manager access to the app host (no SSH)
- Community edition line matching your dump (`18.0` / `19.0` / `20.0`)

**HIPAA / PHI:** use `mode: dedicated` + `profile: hipaa` only. Never pack PHI
onto `shared-host`.

## Step 1 — Export source data

### Database

On Odoo.sh (or your Community host), take a PostgreSQL dump of the production
database (custom format preferred):

```bash
# Example on a source host with psql access
pg_dump -Fc -d YOUR_DB_NAME -f community.dump
```

Or use the Odoo.sh backup UI / build download that includes the database dump.

### Filestore

Copy the filestore directory for that database
(`~/.local/share/Odoo/filestore/<db>` on typical Community installs, or the
filestore artifact from an Odoo.sh backup).

```bash
tar -czf filestore.tar.gz -C /path/to/filestore .
```

### Custom modules

Collect private addons (git submodule, zip, or Odoo.sh private repository
checkout). Place them under `runtime/docker/addons/private/` (or your tenant
image build context) so the ARM64 image includes them.

## Step 2 — Choose hosting mode

| Source workload | Target |
| --- | --- |
| Healthcare / PHI / HIPAA | `mode: dedicated`, `profile: hipaa` → `dedicated-hipaa` example |
| Single non-PHI production | `mode: dedicated`, `profile: standard` → `dedicated-standard` |
| Demo / sandbox / internal (non-PHI) | `mode: shared-host`, `profile: standard` → `shared-host` |

Validate before apply:

```bash
erpforge validate --tenant-yaml tenant.yaml --schema examples/tenant.schema.json
```

`mode: shared-host` combined with `profile: hipaa` is **rejected**.

## Step 3 — Provision AWS (OpenTofu)

```bash
cd infra/terraform/examples/dedicated-standard   # or dedicated-hipaa / shared-host
tofu init
tofu plan
tofu apply   # human-approved; never from unattended agents when require_human_approval_for_apply
```

Record outputs: `app_instance_id`, `db_endpoint`, `backup_bucket_name`,
`db_secret_arn`.

## Step 4 — Build and push the Community image

```bash
cd runtime/docker
docker buildx build --platform linux/arm64 \
  --build-arg ODOO_VERSION=18.0 \
  -t YOUR_REGISTRY/erp-community:18.0-migrate .
# push to your registry / GHCR as used by deploy workflows
```

## Step 5 — Restore database

Via SSM on the app host (or a one-shot restore job):

1. Fetch DB credentials from Secrets Manager (`db_secret_arn`).
2. Create the target database/role if needed (shared-host: use rendered
   `initdb/<tenant>.sql` from `shared-tenant`).
3. Restore:

```bash
pg_restore --no-owner --role=TARGET_ROLE -d TARGET_DB community.dump
```

4. Confirm `rds.force_ssl=1` / TLS connection strings for production RDS.

## Step 6 — Restore filestore

Mount or copy into the container filestore volume
(`/var/lib/erp/filestore` in Compose):

```bash
sudo mkdir -p /var/lib/erp/filestore
sudo tar -xzf filestore.tar.gz -C /var/lib/erp/filestore
# fix ownership to the runtime UID used by the image
```

For shared-host, use the per-tenant volume `filestore_<tenant>`.

## Step 7 — Configure domain + TLS

- Point DNS `A`/`AAAA` (or CNAME) at the app host public IP / load target.
- Caddy issues certificates automatically (`runtime/docker/Caddyfile` or
  shared-host `Caddyfile.d/<tenant>.caddy`).
- Set `web.base.url` / system parameters after first login as needed.

## Step 8 — Deploy and smoke-test

```bash
# From a client repo using reusable workflows, or dry-run locally:
erpforge deploy --image-uri YOUR_REGISTRY/erp-community:18.0-migrate --dry-run
DRY_RUN=1 ./runtime/scripts/healthcheck.sh --url https://your.domain.example
```

Checklist:

- [ ] `/web/login` returns 200 over HTTPS
- [ ] Longpolling / websocket path works
- [ ] Custom modules appear in Apps
- [ ] Scheduled actions reviewed (disable dangerous crons on staging)
- [ ] Backups land in the tenant S3 bucket
- [ ] For HIPAA: `erpforge hipaa-audit --apply` (or dry-run mock) is green

## Step 9 — Staging refresh (PHI-safe)

For dedicated HIPAA tenants, never copy prod → staging without neutralization:

```bash
erpforge staging-refresh --tenant-yaml tenant.yaml --dry-run
# then approved apply via workflow_dispatch / deploy-staging.yml
```

See `runtime/neutralize/README.md`.

## Shared-host packing notes

1. List tenants in `examples/shared-host.yaml` (kind: `SharedHost`).
2. Render stacks:

```bash
./runtime/scripts/shared-tenant.sh --dry-run --manifest examples/shared-host.yaml render
./runtime/scripts/shared-tenant.sh --manifest examples/shared-host.yaml render
```

3. Each tenant gets an isolated Docker network, DB role, filestore volume, and
   Caddy site block.

## Rollback

- Prefer RDS snapshot restore (`runtime/scripts/rds-snapshot.sh`) taken before
  cutover.
- Redeploy the previous image URI via `erpforge rollback` /
  `deploy-prod.yml` `previous_image_uri`.

## Getting help

- Architecture: [`docs/architecture.md`](architecture.md)
- HIPAA map: [`docs/hipaa-compliance-map.md`](hipaa-compliance-map.md)
- Security disclosure: [`../SECURITY.md`](../SECURITY.md)
