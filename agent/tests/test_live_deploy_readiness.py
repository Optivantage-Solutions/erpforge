# SPDX-License-Identifier: Apache-2.0
"""Static readiness checks for first live AWS deploy (zero cloud credentials)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TENANT_DEDICATED = REPO_ROOT / "infra/terraform/modules/tenant-dedicated"
DEDICATED_STANDARD = REPO_ROOT / "infra/terraform/examples/dedicated-standard"
DEDICATED_HIPAA = REPO_ROOT / "infra/terraform/examples/dedicated-hipaa"
SHARED_HOST_VARS = REPO_ROOT / "infra/terraform/modules/shared-host/variables.tf"
DOCKER_DIR = REPO_ROOT / "runtime/docker"
SCRIPTS_DIR = REPO_ROOT / "runtime/scripts"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _render_user_data_template(template: str, *, name_prefix: str = "acme-demo") -> str:
    """Approximate Terraform templatefile() escaping for this module's user_data.

    Only ``$${`` → ``${`` and ``${name_prefix}`` are substituted. Command
    substitutions must already be plain ``$(...)`` in the source template —
    ``$$(...)`` is *not* rewritten by templatefile and breaks cloud-init bash.
    """
    rendered = template.replace("$${", "${")
    rendered = rendered.replace("${name_prefix}", name_prefix)
    return rendered


def test_user_data_is_real_bootstrap_not_placeholder() -> None:
    main_tf = _read(TENANT_DEDICATED / "main.tf")
    user_data = _read(TENANT_DEDICATED / "user_data.sh.tftpl")
    assert "Phase 1 placeholder" not in main_tf
    assert "host bootstrap lands in Phase 2" not in main_tf
    assert "templatefile" in main_tf
    assert "user_data.sh.tftpl" in main_tf
    assert "dnf install -y docker git jq" in user_data
    assert "docker compose version" in user_data
    assert "/opt/erpforge" in user_data
    assert 'ERP_ROOT="/$${ERP_ROOT:-/opt/erpforge}"' in user_data or "ERP_ROOT=" in user_data
    assert "/runtime" in user_data
    assert "/addons" in user_data
    assert "/filestore" in user_data
    assert "/var/log/erpforge" in user_data
    assert "systemctl enable --now docker" in user_data
    # templatefile does not unescape $$(...); command subs must be plain $(...).
    assert "$$(" not in user_data
    assert "$(seq 1 30)" in user_data
    assert "$(blkid" in user_data


def test_user_data_template_renders_and_passes_bash_n(tmp_path: Path) -> None:
    template = _read(TENANT_DEDICATED / "user_data.sh.tftpl")
    assert "$$(" not in template, "templatefile leaves $$(...) intact and breaks bash"
    rendered = _render_user_data_template(template, name_prefix="acme-demo")
    assert "$$(" not in rendered
    assert "$(seq 1 30)" in rendered
    assert "$(blkid" in rendered
    assert "ERPFORGE_NAME_PREFIX=acme-demo" in rendered
    # No Terraform-only interpolations should remain (name_prefix is the only TF var).
    assert "${name_prefix}" not in rendered

    script_path = tmp_path / "user_data.sh"
    script_path.write_text(rendered, encoding="utf-8")
    result = subprocess.run(
        ["bash", "-n", str(script_path)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_instance_iam_least_privilege_surfaces() -> None:
    main_tf = _read(TENANT_DEDICATED / "main.tf")
    assert "AmazonSSMManagedInstanceCore" in main_tf
    assert "secretsmanager:GetSecretValue" in main_tf
    assert "aws_secretsmanager_secret.db.arn" in main_tf
    assert "s3:GetObject" in main_tf
    assert "s3:PutObject" in main_tf
    assert "aws_s3_bucket.backups.arn" in main_tf


def test_enable_eip_variable_and_resources() -> None:
    variables = _read(TENANT_DEDICATED / "variables.tf")
    main_tf = _read(TENANT_DEDICATED / "main.tf")
    outputs = _read(TENANT_DEDICATED / "outputs.tf")
    assert 'variable "enable_eip"' in variables
    assert "default     = true" in variables.split('variable "enable_eip"')[1].split("variable ")[0]
    assert 'resource "aws_eip" "app"' in main_tf
    assert 'resource "aws_eip_association" "app"' in main_tf
    assert 'output "app_public_ip"' in outputs
    assert 'output "app_eip_allocation_id"' in outputs


@pytest.mark.parametrize(
    "example_dir",
    [DEDICATED_STANDARD, DEDICATED_HIPAA],
    ids=["dedicated-standard", "dedicated-hipaa"],
)
def test_examples_export_app_public_ip(example_dir: Path) -> None:
    outputs = _read(example_dir / "outputs.tf")
    main_tf = _read(example_dir / "main.tf")
    variables = _read(example_dir / "variables.tf")
    assert 'output "app_public_ip"' in outputs
    assert "module.tenant.app_public_ip" in outputs
    assert 'output "app_eip_allocation_id"' in outputs
    assert "enable_eip" in main_tf
    assert 'variable "enable_eip"' in variables


def test_shared_host_still_rejects_hipaa() -> None:
    text = _read(SHARED_HOST_VARS)
    assert 'var.profile == "standard"' in text
    assert "shared-host rejects profile" in text


def test_db_username_default_is_erp_admin() -> None:
    variables = _read(TENANT_DEDICATED / "variables.tf")
    assert 'variable "db_username"' in variables
    assert 'default     = "erp_admin"' in variables
    outputs = _read(TENANT_DEDICATED / "outputs.tf")
    assert 'output "db_username"' in outputs
    assert 'output "db_secret_arn"' in outputs


def test_aws_compose_uses_rds_not_local_postgres() -> None:
    aws_compose = _read(DOCKER_DIR / "docker-compose.aws.yml")
    local_compose = _read(DOCKER_DIR / "docker-compose.yml")
    assert "postgres:" not in aws_compose
    assert "DB_HOST" in aws_compose
    assert "erp_admin" in aws_compose
    assert "IMAGE_URI" in aws_compose
    assert "/mnt/extra-addons" in aws_compose
    assert "odoo.conf" in aws_compose
    # Local compose keeps Postgres for developer machines.
    assert "postgres:16-alpine" in local_compose
    assert "IMAGE_URI" in local_compose


def test_odoo_conf_proxy_and_addons_path() -> None:
    conf = _read(DOCKER_DIR / "odoo.conf")
    assert "proxy_mode = True" in conf
    assert "/mnt/extra-addons" in conf
    assert "http_interface = 0.0.0.0" in conf


def test_dockerfile_defaults_odoo_20_and_arm64_notes() -> None:
    dockerfile = _read(DOCKER_DIR / "Dockerfile")
    assert "ARG ODOO_VERSION=20.0" in dockerfile
    assert "linux/arm64" in dockerfile
    assert "odoo:20.0" in dockerfile
    assert "runtime-hub" in dockerfile
    assert "wkhtmltox" in dockerfile


def test_bootstrap_host_script_contract() -> None:
    script = _read(SCRIPTS_DIR / "bootstrap-host.sh")
    assert "secretsmanager get-secret-value" in script
    assert "/opt/erpforge/.env" in script
    assert "chmod 600" in script
    assert "db_sslmode = require" in script
    assert "proxy_mode = True" in script
    assert "http_interface = 0.0.0.0" in script
    assert "/mnt/extra-addons" in script
    assert "docker compose" in script
    assert "IMAGE_URI" in script
    assert "erp_admin" in script
    assert 'chown "${ERP_UID}:${ERP_GID}" "${ERP_ROOT}/odoo.conf"' in script
    assert 'chown -R "${ERP_UID}:${ERP_GID}" "${ERP_ROOT}/filestore"' in script
    assert "--db-name" in script
    assert "--init-modules" in script
    assert 'DB_NAME_OVERRIDE' in script
    assert 'INIT_MODULES' in script
    assert '-d "${db_name}"' in script
    assert "--without-demo=all" in script
    # Compose --env-file must receive $$ for literal dollars; INI stays literal.
    assert "optivantage_env_escape" in script
    assert "optivantage_ini_escape" in script
    # Never print secret payloads.
    assert "echo \"${db_password" not in script
    assert "printf '%s' \"${db_password" not in script


def test_dedicated_hipaa_logging_count_uses_known_boolean() -> None:
    main_tf = _read(DEDICATED_HIPAA / "main.tf")
    variables = _read(DEDICATED_HIPAA / "variables.tf")
    assert "var.enable_s3_access_logging" in main_tf
    assert "s3_access_logs_bucket_id != null" not in main_tf
    assert 'variable "enable_s3_access_logging"' in variables
    assert 'variable "kms_deletion_window_in_days"' in variables
    hipaa_vars = _read(REPO_ROOT / "infra/terraform/modules/hipaa-overlay/variables.tf")
    hipaa_main = _read(REPO_ROOT / "infra/terraform/modules/hipaa-overlay/main.tf")
    assert 'variable "kms_deletion_window_in_days"' in hipaa_vars
    assert "var.kms_deletion_window_in_days" in hipaa_main
    assert "deletion_window_in_days = 30" not in hipaa_main


def test_backup_restore_scripts_contract() -> None:
    backup = _read(SCRIPTS_DIR / "backup.sh")
    restore = _read(SCRIPTS_DIR / "restore.sh")
    for text in (backup, restore):
        assert "set -euo pipefail" in text
        assert "optivantage_dry_run" in text
        assert "--sse aws:kms" in text
        assert "--sse-kms-key-id" in text
        assert "DB_PASSWORD" in text
        assert "echo \"${DB_PASSWORD" not in text
        assert "printf '%s' \"${DB_PASSWORD" not in text
    assert "pg_dump" in backup
    assert "pg_restore" in restore
    assert (SCRIPTS_DIR / "backup.sh").stat().st_mode & 0o111
    assert (SCRIPTS_DIR / "restore.sh").stat().st_mode & 0o111


def test_deploy_host_wrapper_exists() -> None:
    wrapper = SCRIPTS_DIR / "deploy-host.sh"
    assert wrapper.is_file()
    text = _read(wrapper)
    assert "bootstrap-host.sh" in text


def test_caddyfile_forwards_headers_and_websocket() -> None:
    caddy = _read(DOCKER_DIR / "Caddyfile")
    assert "/websocket" in caddy
    assert "/longpolling" in caddy
    assert "X-Forwarded-Proto" in caddy
    assert "erp:8069" in caddy
    assert "erp:8072" in caddy


def test_entrypoint_applies_db_env_overrides() -> None:
    entry = _read(DOCKER_DIR / "entrypoint.sh")
    assert "HOST" in entry
    assert "PASSWORD" in entry
    assert "db_host" in entry
    assert "/mnt/extra-addons" in entry


def test_first_aws_deploy_runbook_present() -> None:
    runbook = REPO_ROOT / "docs/first-aws-deploy.md"
    assert runbook.is_file()
    text = _read(runbook)
    assert "acme-demo" in text
    assert "bootstrap-host.sh" in text
    assert "enable_eip" in text
    assert "20.0" in text
