# SPDX-License-Identifier: Apache-2.0
#
# Guardrail outputs for Phase 3 automated hipaa.audit verification.

output "kms_key_arn" {
  description = "ARN of the tenant HIPAA CMK (wire into RDS/EBS/S3/Secrets/Logs)."
  value       = aws_kms_key.tenant.arn
}

output "kms_key_id" {
  description = "ID of the tenant HIPAA CMK."
  value       = aws_kms_key.tenant.key_id
}

output "kms_key_rotation_enabled" {
  description = "Whether CMK auto-rotation is enabled (must be true for HIPAA)."
  value       = aws_kms_key.tenant.enable_key_rotation
}

output "kms_alias_name" {
  description = "KMS alias name."
  value       = aws_kms_alias.tenant.name
}

output "audit_log_group_name" {
  description = "CloudWatch audit log group name."
  value       = aws_cloudwatch_log_group.audit.name
}

output "audit_log_retention_days" {
  description = "Configured audit log retention (days)."
  value       = aws_cloudwatch_log_group.audit.retention_in_days
}

output "cloudtrail_arn" {
  description = "CloudTrail ARN (null if disabled)."
  value       = try(aws_cloudtrail.this[0].arn, null)
}

output "cloudtrail_s3_bucket_id" {
  description = "S3 bucket storing CloudTrail logs (null if disabled)."
  value       = try(aws_s3_bucket.cloudtrail[0].id, null)
}

output "s3_access_logs_bucket_id" {
  description = "S3 access-logging bucket ID (null if disabled)."
  value       = try(aws_s3_bucket.access_logs[0].id, null)
}

output "hipaa_audit_guardrails" {
  description = "Machine-readable guardrail map for Phase 3 hipaa.audit."
  value = {
    kms_key_arn               = aws_kms_key.tenant.arn
    kms_rotation_enabled      = aws_kms_key.tenant.enable_key_rotation
    audit_log_group           = aws_cloudwatch_log_group.audit.name
    audit_retention_days      = aws_cloudwatch_log_group.audit.retention_in_days
    cloudtrail_arn            = try(aws_cloudtrail.this[0].arn, null)
    cloudtrail_log_validation = try(aws_cloudtrail.this[0].enable_log_file_validation, null)
    s3_access_logs_bucket     = try(aws_s3_bucket.access_logs[0].id, null)
    profile                   = "hipaa"
  }
}
