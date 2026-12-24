# SPDX-License-Identifier: Apache-2.0

output "vpc_id" {
  description = "VPC ID."
  value       = module.vpc.vpc_id
}

output "app_instance_id" {
  description = "EC2 app host ID (access via SSM Session Manager)."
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

output "db_secret_arn" {
  description = "Secrets Manager ARN for DB credentials."
  value       = module.tenant.db_secret_arn
}

output "github_oidc_role_arn" {
  description = "GitHub OIDC role ARN if enabled."
  value       = module.tenant.github_oidc_role_arn
}
