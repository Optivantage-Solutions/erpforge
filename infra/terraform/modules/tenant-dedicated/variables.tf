# SPDX-License-Identifier: Apache-2.0

variable "name_prefix" {
  description = "Prefix for resource names."
  type        = string

  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]{1,30}[a-z0-9]$", var.name_prefix))
    error_message = "name_prefix must be 3-32 chars, lowercase alphanumeric and hyphens."
  }
}

variable "public_subnet_ids" {
  description = "Public subnet IDs for the app host."
  type        = list(string)
}

variable "private_subnet_ids" {
  description = "Private subnet IDs for RDS."
  type        = list(string)
}

variable "app_security_group_id" {
  description = "App host security group ID."
  type        = string
}

variable "db_security_group_id" {
  description = "Database security group ID."
  type        = string
}

# --- Compute -----------------------------------------------------------------

variable "instance_type" {
  description = "EC2 Graviton instance type."
  type        = string
  default     = "t4g.medium"
}

variable "root_volume_gb" {
  description = "Encrypted gp3 root volume size (GiB)."
  type        = number
  default     = 30
}

variable "filestore_volume_gb" {
  description = "Encrypted gp3 filestore volume size (GiB)."
  type        = number
  default     = 100
}

variable "ami_id" {
  description = "Optional AMI ID. Defaults to latest Amazon Linux 2023 ARM64."
  type        = string
  default     = null
}

variable "enable_eip" {
  description = "Allocate and associate an Elastic IP so stop/start does not change the public IP."
  type        = bool
  default     = true
}

# --- Database ----------------------------------------------------------------

variable "db_instance_class" {
  description = "RDS PostgreSQL instance class (Graviton)."
  type        = string
  default     = "db.t4g.micro"
}

variable "db_engine_version" {
  description = "PostgreSQL engine version."
  type        = string
  default     = "16"
}

variable "db_allocated_storage_gb" {
  description = "Allocated storage for RDS (GiB)."
  type        = number
  default     = 20
}

variable "db_multi_az" {
  description = "Enable Multi-AZ for RDS."
  type        = bool
  default     = false
}

variable "backup_retention_days" {
  description = "RDS automated backup retention. HIPAA examples use 35."
  type        = number
  default     = 7
}

variable "deletion_protection" {
  description = "Enable RDS deletion protection."
  type        = bool
  default     = false
}

variable "db_name" {
  description = "Initial PostgreSQL database name."
  type        = string
  default     = "erp"
}

variable "db_username" {
  description = "Master username for RDS (password is generated)."
  type        = string
  default     = "erp_admin"
}

# --- Encryption (from hipaa-overlay when profile=hipaa) -----------------------

variable "kms_key_arn" {
  description = "Optional customer-managed KMS key ARN for EBS/RDS/S3/Secrets."
  type        = string
  default     = null
}

variable "cloudwatch_log_group_kms_key_arn" {
  description = "Optional KMS key ARN for CloudWatch log group encryption."
  type        = string
  default     = null
}

variable "log_retention_days" {
  description = "CloudWatch log retention in days."
  type        = number
  default     = 30
}

# --- S3 ----------------------------------------------------------------------

variable "backup_lifecycle_noncurrent_days" {
  description = "Expire noncurrent S3 object versions after N days."
  type        = number
  default     = 90
}

# --- GitHub OIDC -------------------------------------------------------------

variable "enable_github_oidc" {
  description = "Create a GitHub OIDC IAM role for this tenant (zero static keys)."
  type        = bool
  default     = false
}

variable "github_repository" {
  description = "GitHub repository (org/name) allowed to assume the OIDC role."
  type        = string
  default     = ""
}

variable "github_oidc_allowed_refs" {
  description = "Git ref patterns allowed for OIDC (e.g. refs/heads/main)."
  type        = list(string)
  default     = ["refs/heads/main"]
}

variable "github_oidc_provider_arn" {
  description = "Existing GitHub OIDC provider ARN. If empty and enable_github_oidc, one is created."
  type        = string
  default     = ""
}

# --- Misc --------------------------------------------------------------------

variable "tags" {
  description = "Additional tags."
  type        = map(string)
  default     = {}
}
