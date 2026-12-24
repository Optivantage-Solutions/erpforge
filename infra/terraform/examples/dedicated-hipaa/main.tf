# SPDX-License-Identifier: Apache-2.0
#
# Working root example: dedicated tenant with HIPAA overlay (KMS CMK, CloudTrail,
# extended retention). Compatible with Odoo Community 18/19/20.

module "vpc" {
  source = "../../modules/vpc-baseline"

  name_prefix                = var.name_prefix
  vpc_cidr                   = var.vpc_cidr
  az_count                   = 2
  enable_s3_gateway_endpoint = true
}

module "hipaa" {
  source = "../../modules/hipaa-overlay"

  name_prefix                 = var.name_prefix
  audit_log_retention_days    = var.audit_log_retention_days
  enable_cloudtrail           = true
  enable_s3_access_logging    = var.enable_s3_access_logging
  kms_deletion_window_in_days = var.kms_deletion_window_in_days
  # Backup-bucket logging is attached below after the tenant module creates the bucket.
  backup_bucket_id = null
}

module "tenant" {
  source = "../../modules/tenant-dedicated"

  name_prefix           = var.name_prefix
  public_subnet_ids     = module.vpc.public_subnet_ids
  private_subnet_ids    = module.vpc.private_subnet_ids
  app_security_group_id = module.vpc.app_security_group_id
  db_security_group_id  = module.vpc.db_security_group_id

  instance_type         = var.instance_type
  db_instance_class     = var.db_instance_class
  backup_retention_days = var.backup_retention_days
  deletion_protection   = var.deletion_protection
  log_retention_days    = var.audit_log_retention_days
  enable_eip            = var.enable_eip

  # Wire HIPAA CMK into RDS, EBS, S3, Secrets, and app log group
  kms_key_arn                      = module.hipaa.kms_key_arn
  cloudwatch_log_group_kms_key_arn = module.hipaa.kms_key_arn

  enable_github_oidc       = var.enable_github_oidc
  github_repository        = var.github_repository
  github_oidc_allowed_refs = var.github_oidc_allowed_refs
}

# Attach S3 access logging from the HIPAA overlay logging bucket to the tenant backups bucket.
# Key count on a known boolean (not the module output) so the first tofu apply does not
# fail with "Invalid count argument" while s3_access_logs_bucket_id is still unknown.
resource "aws_s3_bucket_logging" "tenant_backups" {
  count = var.enable_s3_access_logging ? 1 : 0

  bucket        = module.tenant.backup_bucket_name
  target_bucket = module.hipaa.s3_access_logs_bucket_id
  target_prefix = "backup-access/"
}
