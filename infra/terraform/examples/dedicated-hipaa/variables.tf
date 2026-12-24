# SPDX-License-Identifier: Apache-2.0

variable "aws_region" {
  description = "AWS region for this stack."
  type        = string
  default     = "us-east-1"
}

variable "name_prefix" {
  description = "Tenant name prefix (lowercase, hyphenated)."
  type        = string
  default     = "demo-hipaa"
}

variable "environment" {
  description = "Environment label (dev, staging, production)."
  type        = string
  default     = "production"
}

variable "vpc_cidr" {
  description = "VPC CIDR."
  type        = string
  default     = "10.50.0.0/16"
}

variable "instance_type" {
  description = "EC2 Graviton instance type."
  type        = string
  default     = "t4g.medium"
}

variable "enable_eip" {
  description = "Allocate an Elastic IP for the dedicated app host (recommended for DNS)."
  type        = bool
  default     = true
}

variable "db_instance_class" {
  description = "RDS PostgreSQL instance class."
  type        = string
  default     = "db.t4g.small"
}

variable "backup_retention_days" {
  description = "RDS backup retention days (HIPAA default 35)."
  type        = number
  default     = 35
}

variable "deletion_protection" {
  description = "RDS deletion protection (recommended true for HIPAA)."
  type        = bool
  default     = true
}

variable "audit_log_retention_days" {
  description = "CloudWatch audit retention (minimum 365)."
  type        = number
  default     = 365
}

variable "enable_s3_access_logging" {
  description = "Enable HIPAA overlay S3 access-logging bucket and attach it to tenant backups."
  type        = bool
  default     = true
}

variable "kms_deletion_window_in_days" {
  description = "KMS CMK pending-deletion window in days (AWS allows 7-30)."
  type        = number
  default     = 30

  validation {
    condition     = var.kms_deletion_window_in_days >= 7 && var.kms_deletion_window_in_days <= 30
    error_message = "kms_deletion_window_in_days must be between 7 and 30."
  }
}

variable "enable_github_oidc" {
  description = "Enable GitHub OIDC deploy role."
  type        = bool
  default     = true
}

variable "github_repository" {
  description = "GitHub org/repo for OIDC trust."
  type        = string
  default     = "Optivantage-Solutions/erpforge"
}

variable "github_oidc_allowed_refs" {
  description = "Allowed git refs for OIDC assume role."
  type        = list(string)
  default     = ["refs/heads/main"]
}
