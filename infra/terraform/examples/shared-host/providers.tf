# SPDX-License-Identifier: Apache-2.0

provider "aws" {
  region = var.aws_region

  default_tags {
    tags = {
      Project     = "erpforge"
      Profile     = "standard"
      Mode        = "shared-host"
      ManagedBy   = "opentofu"
      Tenant      = var.name_prefix
      Environment = var.environment
    }
  }
}
