# SPDX-License-Identifier: Apache-2.0

variable "aws_region" {
  description = "AWS region for this stack."
  type        = string
  default     = "us-east-1"
}

variable "name_prefix" {
  description = "Shared-host name prefix (lowercase, hyphenated)."
  type        = string
  default     = "demo-shared"
}

variable "environment" {
  description = "Environment label (dev, staging, production)."
  type        = string
  default     = "dev"
}

variable "vpc_cidr" {
  description = "VPC CIDR."
  type        = string
  default     = "10.50.0.0/16"
}

variable "instance_type" {
  description = "Shared host Graviton instance type (t4g.large or t4g.xlarge)."
  type        = string
  default     = "t4g.large"
}

variable "database_mode" {
  description = "rds or local (Docker Postgres on the host)."
  type        = string
  default     = "rds"
}

variable "db_instance_class" {
  description = "Shared RDS PostgreSQL instance class."
  type        = string
  default     = "db.t4g.small"
}

variable "backup_retention_days" {
  description = "RDS backup retention days (standard profile)."
  type        = number
  default     = 7
}

variable "deletion_protection" {
  description = "RDS deletion protection (true for durable shared hosts; false for ephemeral sandboxes)."
  type        = bool
  default     = true
}

variable "log_retention_days" {
  description = "CloudWatch log retention days (Checkov baseline expects >= 365)."
  type        = number
  default     = 365
}

variable "enable_github_oidc" {
  description = "Enable GitHub OIDC deploy role for the shared host."
  type        = bool
  default     = false
}

variable "github_repository" {
  description = "GitHub org/repo for OIDC trust."
  type        = string
  default     = "Optivantage-Solutions/erpforge"
}

variable "tenants" {
  description = "Map of non-HIPAA tenants packed onto this shared host (1–8)."
  type = map(object({
    domain                   = string
    odoo_version             = optional(string, "18.0")
    backup_lifecycle_days    = optional(number, 90)
    enable_github_oidc       = optional(bool, false)
    github_repository        = optional(string, "")
    github_oidc_allowed_refs = optional(list(string), ["refs/heads/main"])
  }))
  default = {
    demo-alpha = {
      domain       = "alpha.shared.example.com"
      odoo_version = "18.0"
    }
    demo-beta = {
      domain       = "beta.shared.example.com"
      odoo_version = "18.0"
    }
    sandbox-one = {
      domain       = "sb1.shared.example.com"
      odoo_version = "19.0"
    }
    internal-ops = {
      domain       = "ops.shared.example.com"
      odoo_version = "18.0"
    }
  }
}
