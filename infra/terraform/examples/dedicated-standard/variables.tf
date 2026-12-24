# SPDX-License-Identifier: Apache-2.0

variable "aws_region" {
  description = "AWS region for this stack."
  type        = string
  default     = "us-east-1"
}

variable "name_prefix" {
  description = "Tenant name prefix (lowercase, hyphenated)."
  type        = string
  default     = "demo-standard"
}

variable "environment" {
  description = "Environment label (dev, staging, production)."
  type        = string
  default     = "dev"
}

variable "vpc_cidr" {
  description = "VPC CIDR."
  type        = string
  default     = "10.40.0.0/16"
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
  default     = "db.t4g.micro"
}

variable "backup_retention_days" {
  description = "RDS backup retention days."
  type        = number
  default     = 7
}

variable "deletion_protection" {
  description = "RDS deletion protection."
  type        = bool
  default     = false
}

variable "enable_github_oidc" {
  description = "Enable GitHub OIDC deploy role."
  type        = bool
  default     = false
}

variable "github_repository" {
  description = "GitHub org/repo for OIDC trust."
  type        = string
  default     = "Optivantage-Solutions/erpforge"
}
