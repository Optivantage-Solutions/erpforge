# SPDX-License-Identifier: Apache-2.0

variable "name_prefix" {
  description = "Prefix for resource names."
  type        = string

  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]{1,30}[a-z0-9]$", var.name_prefix))
    error_message = "name_prefix must be 3-32 chars, lowercase alphanumeric and hyphens."
  }
}

variable "audit_log_retention_days" {
  description = "CloudWatch retention for audit log groups (HIPAA default 365+)."
  type        = number
  default     = 365

  validation {
    condition     = var.audit_log_retention_days >= 365
    error_message = "HIPAA audit log retention must be at least 365 days."
  }
}

variable "enable_cloudtrail" {
  description = "Create a CloudTrail trail for this tenant overlay."
  type        = bool
  default     = true
}

variable "enable_s3_access_logging" {
  description = "Create an access-logging bucket for tenant backup-bucket logging."
  type        = bool
  default     = true
}

variable "kms_deletion_window_in_days" {
  description = "Waiting period before a scheduled KMS CMK deletion completes (AWS allows 7-30)."
  type        = number
  default     = 30

  validation {
    condition     = var.kms_deletion_window_in_days >= 7 && var.kms_deletion_window_in_days <= 30
    error_message = "kms_deletion_window_in_days must be between 7 and 30."
  }
}

variable "backup_bucket_id" {
  description = "Optional tenant backup bucket ID to attach S3 access logging to."
  type        = string
  default     = null
}

variable "tags" {
  description = "Additional tags."
  type        = map(string)
  default     = {}
}
