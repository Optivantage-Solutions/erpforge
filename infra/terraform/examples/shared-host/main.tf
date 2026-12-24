# SPDX-License-Identifier: Apache-2.0
#
# Working root example: shared multi-tenant host (standard / non-HIPAA only).
# Packs 4 demo tenants onto one Graviton host with per-tenant S3 backups.
# HIPAA workloads must use dedicated-hipaa (tenant-dedicated + hipaa-overlay).

module "vpc" {
  source = "../../modules/vpc-baseline"

  name_prefix                = var.name_prefix
  vpc_cidr                   = var.vpc_cidr
  az_count                   = 2
  enable_s3_gateway_endpoint = true
}

module "shared" {
  source = "../../modules/shared-host"

  name_prefix           = var.name_prefix
  profile               = "standard"
  public_subnet_ids     = module.vpc.public_subnet_ids
  private_subnet_ids    = module.vpc.private_subnet_ids
  app_security_group_id = module.vpc.app_security_group_id
  db_security_group_id  = module.vpc.db_security_group_id

  tenants               = var.tenants
  instance_type         = var.instance_type
  database_mode         = var.database_mode
  db_instance_class     = var.db_instance_class
  backup_retention_days = var.backup_retention_days
  deletion_protection   = var.deletion_protection
  log_retention_days    = var.log_retention_days

  # Standard profile: AWS-managed encryption keys (no customer CMK)
  kms_key_arn                      = null
  cloudwatch_log_group_kms_key_arn = null

  enable_github_oidc = var.enable_github_oidc
  github_repository  = var.github_repository
}
