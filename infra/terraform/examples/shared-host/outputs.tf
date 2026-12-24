# SPDX-License-Identifier: Apache-2.0

output "vpc_id" {
  description = "VPC ID."
  value       = module.vpc.vpc_id
}

output "app_instance_id" {
  description = "Shared EC2 app host ID (access via SSM Session Manager)."
  value       = module.shared.instance_id
}

output "database_mode" {
  description = "rds or local."
  value       = module.shared.database_mode
}

output "db_endpoint" {
  description = "Private shared RDS endpoint (null when local)."
  value       = module.shared.db_endpoint
}

output "tenant_backup_bucket_names" {
  description = "Per-tenant S3 backup buckets."
  value       = module.shared.tenant_backup_bucket_names
}

output "tenant_domains" {
  description = "Per-tenant primary domains."
  value       = module.shared.tenant_domains
}

output "db_secret_arn" {
  description = "Secrets Manager ARN for shared DB credentials."
  value       = module.shared.db_secret_arn
}

output "github_oidc_role_arn" {
  description = "GitHub OIDC role ARN if enabled."
  value       = module.shared.github_oidc_role_arn
}

output "profile" {
  description = "Compliance profile (always standard)."
  value       = module.shared.profile
}
