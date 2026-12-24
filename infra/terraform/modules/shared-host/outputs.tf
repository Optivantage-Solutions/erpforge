# SPDX-License-Identifier: Apache-2.0

output "instance_id" {
  description = "Shared EC2 app host instance ID."
  value       = aws_instance.app.id
}

output "instance_private_ip" {
  description = "Private IP of the shared app host."
  value       = aws_instance.app.private_ip
}

output "instance_public_ip" {
  description = "Public IP of the shared app host (SSM preferred for access)."
  value       = aws_instance.app.public_ip
}

output "data_volume_id" {
  description = "EBS volume ID for shared Docker / filestore data."
  value       = aws_ebs_volume.data.id
}

output "database_mode" {
  description = "Database mode (rds or local)."
  value       = var.database_mode
}

output "db_instance_id" {
  description = "Shared RDS instance identifier (null when database_mode=local)."
  value       = try(aws_db_instance.this[0].id, null)
}

output "db_endpoint" {
  description = "Shared RDS endpoint address (null when database_mode=local)."
  value       = try(aws_db_instance.this[0].address, null)
}

output "db_port" {
  description = "Shared RDS port (null when database_mode=local)."
  value       = try(aws_db_instance.this[0].port, null)
}

output "db_secret_arn" {
  description = "Secrets Manager ARN for shared DB credentials (null when local)."
  value       = try(aws_secretsmanager_secret.db[0].arn, null)
}

output "tenant_backup_bucket_names" {
  description = "Map of tenant key → S3 backup bucket name."
  value       = { for k, b in aws_s3_bucket.tenant_backups : k => b.id }
}

output "tenant_backup_bucket_arns" {
  description = "Map of tenant key → S3 backup bucket ARN."
  value       = { for k, b in aws_s3_bucket.tenant_backups : k => b.arn }
}

output "tenant_domains" {
  description = "Map of tenant key → primary domain."
  value       = { for k, t in var.tenants : k => t.domain }
}

output "instance_role_arn" {
  description = "IAM role ARN attached to the shared app host."
  value       = aws_iam_role.instance.arn
}

output "cloudwatch_log_group_name" {
  description = "CloudWatch log group for the shared host."
  value       = aws_cloudwatch_log_group.app.name
}

output "github_oidc_role_arn" {
  description = "GitHub OIDC deploy role ARN (null if disabled)."
  value       = try(aws_iam_role.github_oidc[0].arn, null)
}

output "rds_storage_encrypted" {
  description = "Whether shared RDS storage encryption is enabled (null when local)."
  value       = try(aws_db_instance.this[0].storage_encrypted, null)
}

output "rds_publicly_accessible" {
  description = "Whether shared RDS is publicly accessible (must be false when present)."
  value       = try(aws_db_instance.this[0].publicly_accessible, null)
}

output "profile" {
  description = "Compliance profile (always standard on shared-host)."
  value       = var.profile
}
