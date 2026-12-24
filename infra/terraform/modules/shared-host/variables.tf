# SPDX-License-Identifier: Apache-2.0

variable "name_prefix" {
  description = "Prefix for shared-host resource names."
  type        = string

  validation {
    condition     = can(regex("^[a-z0-9][a-z0-9-]{1,30}[a-z0-9]$", var.name_prefix))
    error_message = "name_prefix must be 3-32 chars, lowercase alphanumeric and hyphens."
  }
}

variable "profile" {
  description = "Compliance profile. shared-host only supports standard (non-HIPAA)."
  type        = string
  default     = "standard"

  validation {
    condition     = var.profile == "standard"
    error_message = "shared-host rejects profile=\"hipaa\". HIPAA tenants must use tenant-dedicated + hipaa-overlay."
  }
}

variable "public_subnet_ids" {
  description = "Public subnet IDs for the shared app host."
  type        = list(string)
}

variable "private_subnet_ids" {
  description = "Private subnet IDs for optional shared RDS."
  type        = list(string)
  default     = []
}

variable "app_security_group_id" {
  description = "App host security group ID (80/443 only; no SSH)."
  type        = string
}

variable "db_security_group_id" {
  description = "Database security group ID (required when database_mode=rds)."
  type        = string
  default     = null
}

# --- Tenants -----------------------------------------------------------------

variable "tenants" {
  description = <<-EOT
    Map of small non-HIPAA tenants (demos, sandboxes, internal DBs) hosted on
    this shared Graviton host. Each tenant gets an isolated S3 backup bucket.
    Keys must be lowercase alphanumeric/hyphen (3-32 chars). Typical packing
    is 4–8 tenants; hard max is 8.
  EOT
  type = map(object({
    domain                   = string
    odoo_version             = optional(string, "18.0")
    backup_lifecycle_days    = optional(number, 90)
    enable_github_oidc       = optional(bool, false)
    github_repository        = optional(string, "")
    github_oidc_allowed_refs = optional(list(string), ["refs/heads/main"])
  }))

  validation {
    condition     = length(var.tenants) >= 1 && length(var.tenants) <= 8
    error_message = "tenants must contain between 1 and 8 entries (shared-host packing limit)."
  }

  validation {
    condition = alltrue([
      for k, _ in var.tenants : can(regex("^[a-z0-9][a-z0-9-]{1,30}[a-z0-9]$", k))
    ])
    error_message = "Each tenants key must be 3-32 chars, lowercase alphanumeric and hyphens."
  }
}

# --- Compute -----------------------------------------------------------------

variable "instance_type" {
  description = "EC2 Graviton instance type for the shared host (default t4g.large / 8 GiB)."
  type        = string
  default     = "t4g.large"

  validation {
    condition     = contains(["t4g.large", "t4g.xlarge"], var.instance_type)
    error_message = "shared-host instance_type must be t4g.large or t4g.xlarge."
  }
}

variable "root_volume_gb" {
  description = "Encrypted gp3 root volume size (GiB)."
  type        = number
  default     = 40
}

variable "data_volume_gb" {
  description = "Encrypted gp3 data volume for Docker volumes / local Postgres / filestores."
  type        = number
  default     = 200
}

variable "ami_id" {
  description = "Optional AMI ID. Defaults to latest Amazon Linux 2023 ARM64."
  type        = string
  default     = null
}

# --- Database ----------------------------------------------------------------

variable "database_mode" {
  description = "rds = shared private RDS PostgreSQL; local = Postgres containers on the host."
  type        = string
  default     = "rds"

  validation {
    condition     = contains(["rds", "local"], var.database_mode)
    error_message = "database_mode must be \"rds\" or \"local\"."
  }
}

variable "db_instance_class" {
  description = "RDS PostgreSQL instance class (Graviton) when database_mode=rds."
  type        = string
  default     = "db.t4g.small"
}

variable "db_engine_version" {
  description = "PostgreSQL engine version for shared RDS."
  type        = string
  default     = "16"
}

variable "db_allocated_storage_gb" {
  description = "Allocated storage for shared RDS (GiB)."
  type        = number
  default     = 50
}

variable "db_multi_az" {
  description = "Enable Multi-AZ for shared RDS."
  type        = bool
  default     = false
}

variable "backup_retention_days" {
  description = "RDS automated backup retention (standard profile; not HIPAA)."
  type        = number
  default     = 7
}

variable "deletion_protection" {
  description = "Enable RDS deletion protection."
  type        = bool
  default     = false
}

variable "db_name" {
  description = "Initial PostgreSQL database name on shared RDS (per-tenant DBs are created by runtime)."
  type        = string
  default     = "postgres"
}

variable "db_username" {
  description = "Master username for shared RDS (password is generated)."
  type        = string
  default     = "erp_admin"
}

# --- Logging / encryption ----------------------------------------------------

variable "kms_key_arn" {
  description = "Optional customer-managed KMS key ARN (standard profile typically null)."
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

variable "backup_lifecycle_noncurrent_days" {
  description = "Default expire noncurrent S3 object versions after N days (overridable per tenant)."
  type        = number
  default     = 90
}

# --- GitHub OIDC (host-level optional) ---------------------------------------

variable "enable_github_oidc" {
  description = "Create a shared GitHub OIDC IAM role for this host (zero static keys)."
  type        = bool
  default     = false
}

variable "github_repository" {
  description = "GitHub repository (org/name) allowed to assume the host OIDC role."
  type        = string
  default     = ""
}

variable "github_oidc_allowed_refs" {
  description = "Git ref patterns allowed for host OIDC."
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
