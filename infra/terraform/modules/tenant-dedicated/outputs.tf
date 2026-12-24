# SPDX-License-Identifier: Apache-2.0

output "instance_id" {
  description = "EC2 app host instance ID."
  value       = aws_instance.app.id
}

output "instance_private_ip" {
  description = "Private IP of the app host."
  value       = aws_instance.app.private_ip
}

output "instance_public_ip" {
  description = "Public IP of the app host (Elastic IP when enable_eip, else ephemeral)."
  value       = local.app_public_ip
}

output "app_public_ip" {
  description = "Stable public IP for DNS (Elastic IP when enable_eip is true)."
  value       = local.app_public_ip
}

output "app_eip_allocation_id" {
  description = "Elastic IP allocation ID (null when enable_eip is false)."
  value       = try(aws_eip.app[0].id, null)
}

output "filestore_volume_id" {
  description = "EBS volume ID for the filestore."
  value       = aws_ebs_volume.filestore.id
}

output "db_instance_id" {
  description = "RDS instance identifier."
  value       = aws_db_instance.this.id
}

output "db_endpoint" {
  description = "RDS endpoint address (private)."
  value       = aws_db_instance.this.address
}

output "db_port" {
  description = "RDS port."
  value       = aws_db_instance.this.port
}

output "db_secret_arn" {
  description = "Secrets Manager ARN for database credentials."
  value       = aws_secretsmanager_secret.db.arn
}

output "db_username" {
  description = "RDS master username (password is only in Secrets Manager)."
  value       = var.db_username
}

output "db_name" {
  description = "Initial PostgreSQL database name."
  value       = var.db_name
}

output "admin_master_secret_arn" {
  description = "Secrets Manager ARN for the admin master password."
  value       = aws_secretsmanager_secret.admin_master.arn
}

output "backup_bucket_name" {
  description = "S3 bucket name for DB + filestore backups."
  value       = aws_s3_bucket.backups.id
}

output "backup_bucket_arn" {
  description = "S3 bucket ARN for backups."
  value       = aws_s3_bucket.backups.arn
}

output "instance_role_arn" {
  description = "IAM role ARN attached to the app host."
  value       = aws_iam_role.instance.arn
}

output "cloudwatch_log_group_name" {
  description = "CloudWatch log group for the app host."
  value       = aws_cloudwatch_log_group.app.name
}

output "github_oidc_role_arn" {
  description = "GitHub OIDC deploy role ARN (null if disabled)."
  value       = try(aws_iam_role.github_oidc[0].arn, null)
}

output "rds_storage_encrypted" {
  description = "Whether RDS storage encryption is enabled."
  value       = aws_db_instance.this.storage_encrypted
}

output "rds_publicly_accessible" {
  description = "Whether RDS is publicly accessible (must be false)."
  value       = aws_db_instance.this.publicly_accessible
}
