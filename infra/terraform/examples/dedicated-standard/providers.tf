# SPDX-License-Identifier: Apache-2.0

provider "aws" {
  region = var.aws_region

  # Phase 1 validates without credentials. Skip credential checks at plan time
  # when AWS_ACCESS_KEY_ID is unset by using a static placeholder only if needed.
  # Prefer real credentials for apply (Phase 3+).
  default_tags {
    tags = {
      Project     = "erpforge"
      Profile     = "standard"
      ManagedBy   = "opentofu"
      Tenant      = var.name_prefix
      Environment = var.environment
    }
  }
}
