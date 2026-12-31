# First live AWS deploy — example sandbox (Odoo 20 Community)

<!-- SPDX-License-Identifier: Apache-2.0 -->

Runbook for a synthetic **acme-demo** example tenant on a dedicated standard stack
(Graviton `t4g`, Amazon Linux 2023 ARM64, managed RDS Postgres, Elastic IP).

## Prerequisites

- AWS account + credentials with rights to apply the example root
- OpenTofu ≥ 1.6
- A DNS name you control (A/AAAA → `app_public_ip` for Let's Encrypt)
- A clone of this repository (`main`)

## 1. Apply infrastructure

```bash
cd infra/terraform/examples/dedicated-standard
tofu init
tofu apply \
  -var='name_prefix=acme-demo' \
  -var='aws_region=us-east-1' \
  -var='enable_eip=true' \
  -var='enable_github_oidc=false'
```

Record outputs:

```bash
tofu output -json > /tmp/acme-demo-outputs.json
# app_instance_id, app_public_ip, app_eip_allocation_id,
# db_endpoint, db_secret_arn, backup_bucket_name
```

Point DNS: `acme-demo.example.com` → `app_public_ip` (Elastic IP).

## 2. Wait for host bootstrap

`user_data` installs Docker, Compose v2, `git`, `jq`, and creates
`/opt/erpforge/{runtime,addons,filestore}` plus `/var/log/erpforge`.

```bash
INSTANCE_ID="$(tofu output -raw app_instance_id)"
aws ssm start-session --target "${INSTANCE_ID}"
# on host:
docker compose version
ls -la /opt/erpforge
```

## 3. Sync runtime sources to the host

From your workstation (example via SSM + S3, or `scp` through Session Manager
port-forwarding). Minimal approach — clone on the host:

```bash
# inside SSM session
sudo dnf install -y git   # already installed by user_data
sudo git clone --depth 1 \
  https://github.com/Optivantage-Solutions/erpforge.git /tmp/erpforge
sudo cp -a /tmp/erpforge/runtime/docker/. /opt/erpforge/runtime/
sudo cp -a /tmp/erpforge/runtime/scripts /opt/erpforge/scripts
```

Clone `main`, which includes the live-deploy readiness fixes.

## 4. Bootstrap runtime against RDS

```bash
# inside SSM session (never echo secrets)
export AWS_REGION=us-east-1
sudo -E /opt/erpforge/scripts/bootstrap-host.sh \
  --db-secret-arn "$(aws secretsmanager list-secrets \
    --query "SecretList[?starts_with(Name,'acme-demo-db-')].ARN | [0]" \
    --output text)" \
  --domain acme-demo.example.com \
  --odoo-version 20.0 \
  --runtime-src /opt/erpforge/runtime \
  --db-name erp \
  --init-modules base,web
```

Or pass the ARN from `tofu output -raw db_secret_arn` on the workstation and
inject it into the SSM command.

This writes `/opt/erpforge/.env` and `/opt/erpforge/odoo.conf` (`chmod 600`,
`chown 1000:1000` for the container user), sets `http_interface = 0.0.0.0` so
Caddy can reach the app, configures Caddy for HTTPS, and either:

- **builds** `erpforge-community:20.0` on-host when `IMAGE_URI` is empty, or
- **pulls** `IMAGE_URI` when set (ECR/GHCR).

`--init-modules` runs a one-shot `odoo -i … --stop-after-init` before
`docker compose up -d` for clean first-boot installs.

## 5. Custom addons

```bash
sudo cp -a /path/to/addons/. /opt/erpforge/addons/
sudo chown -R 1000:1000 /opt/erpforge/addons
sudo /opt/erpforge/scripts/bootstrap-host.sh \
  --db-secret-arn "$DB_SECRET_ARN" \
  --domain acme-demo.example.com \
  --db-name erp \
  --init-modules base,web,my_module \
  --addons-update my_module,another_module
```

Addons mount at `/mnt/extra-addons` inside the container.

For an existing database, follow [Releasing and upgrading modules](module-releases.md):
copy only the modules upgraded in that step, and run its pre-upgrade check before
starting Odoo or running the upgrade.

## 6. Registry-based redeploy (optional)

```bash
./runtime/scripts/ssm-deploy.sh \
  --instance-id "$INSTANCE_ID" \
  --image "ghcr.io/YOUR_ORG/erpforge-community:20.0" \
  --compose-dir /opt/erpforge/runtime
```

## Notes

- RDS user is **`erp_admin`** (not `erp`); password lives only in Secrets Manager.
- Local development still uses `runtime/docker/docker-compose.yml` + Postgres 16.
- HIPAA tenants use `dedicated-hipaa` (never `shared-host` + `profile=hipaa`).
