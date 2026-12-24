# SPDX-License-Identifier: Apache-2.0

output "vpc_id" {
  description = "VPC ID."
  value       = module.vpc.vpc_id
}

output "app_instance_id" {
  description = "EC2 app host ID (access via SSM Session Manager — no SSH)."
  value       = module.tenant.instance_id
}

output "app_public_ip" {
  description = "Stable public IP for DNS (Elastic IP by default)."
  value       = module.tenant.app_public_ip
}

output "app_eip_allocation_id" {
  description = "Elastic IP allocation ID (null when enable_eip is false)."
  value       = module.tenant.app_eip_allocation_id
}

output "db_endpoint" {
  description = "Private RDS endpoint."
  value       = module.tenant.db_endpoint
}

output "backup_bucket_name" {
  description = "S3 backup bucket."
  value       = module.tenant.backup_bucket_name
}

output "kms_key_arn" {
  description = "HIPAA customer-managed KMS key ARN."
  value       = module.hipaa.kms_key_arn
}

output "cloudtrail_arn" {
  description = "CloudTrail ARN."
  value       = module.hipaa.cloudtrail_arn
}

output "hipaa_audit_guardrails" {
  description = "Guardrail map for Phase 3 hipaa.audit."
  value = merge(module.hipaa.hipaa_audit_guardrails, {
    rds_storage_encrypted   = module.tenant.rds_storage_encrypted
    rds_publicly_accessible = module.tenant.rds_publicly_accessible
    backup_bucket_name      = module.tenant.backup_bucket_name
    db_secret_arn           = module.tenant.db_secret_arn
    github_oidc_role_arn    = module.tenant.github_oidc_role_arn
  })
}
