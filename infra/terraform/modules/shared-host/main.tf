# SPDX-License-Identifier: Apache-2.0
#
# Shared multi-tenant host: one Graviton EC2 + optional shared RDS + per-tenant
# S3 backup buckets. HIPAA profile is rejected in variables.tf — use
# tenant-dedicated + hipaa-overlay for PHI workloads.

data "aws_partition" "current" {}

data "aws_ssm_parameter" "al2023_arm64" {
  count = var.ami_id == null ? 1 : 0
  name  = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-arm64"
}

locals {
  ami_id = var.ami_id != null ? var.ami_id : data.aws_ssm_parameter.al2023_arm64[0].value

  common_tags = merge(var.tags, {
    Module  = "shared-host"
    Profile = var.profile
    Mode    = "shared-host"
  })

  app_subnet_id = var.public_subnet_ids[0]

  secrets_kms = var.kms_key_arn
  ebs_kms     = var.kms_key_arn
  rds_kms     = var.kms_key_arn
  s3_kms      = var.kms_key_arn

  create_rds = var.database_mode == "rds"

  tenant_keys = keys(var.tenants)
}

# ---------------------------------------------------------------------------
# Secrets (generated — never hardcoded)
# ---------------------------------------------------------------------------

resource "random_password" "db" {
  count = local.create_rds ? 1 : 0

  length           = 32
  special          = true
  override_special = "!#$%&*()-_=+[]{}<>:?"
}

resource "aws_secretsmanager_secret" "db" {
  count = local.create_rds ? 1 : 0

  name_prefix             = "${var.name_prefix}-shared-db-"
  description             = "Shared RDS PostgreSQL master credentials for ${var.name_prefix}"
  kms_key_id              = local.secrets_kms
  recovery_window_in_days = 7

  tags = merge(local.common_tags, {
    Name = "${var.name_prefix}-shared-db-secret"
  })
}

resource "aws_secretsmanager_secret_version" "db" {
  count = local.create_rds ? 1 : 0

  secret_id = aws_secretsmanager_secret.db[0].id
  secret_string = jsonencode({
    username = var.db_username
    password = random_password.db[0].result
    engine   = "postgres"
    host     = aws_db_instance.this[0].address
    port     = aws_db_instance.this[0].port
    dbname   = var.db_name
  })
}

# ---------------------------------------------------------------------------
# Per-tenant S3 backup buckets — private, versioned, encrypted, TLS-only
# ---------------------------------------------------------------------------

resource "aws_s3_bucket" "tenant_backups" {
  for_each = var.tenants

  bucket_prefix = "${var.name_prefix}-${each.key}-bk-"
  force_destroy = false

  tags = merge(local.common_tags, {
    Name   = "${var.name_prefix}-${each.key}-backups"
    Tenant = each.key
  })
}

resource "aws_s3_bucket_versioning" "tenant_backups" {
  for_each = var.tenants

  bucket = aws_s3_bucket.tenant_backups[each.key].id

  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "tenant_backups" {
  for_each = var.tenants

  bucket = aws_s3_bucket.tenant_backups[each.key].id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm     = local.s3_kms != null ? "aws:kms" : "AES256"
      kms_master_key_id = local.s3_kms
    }
    bucket_key_enabled = local.s3_kms != null
  }
}

resource "aws_s3_bucket_public_access_block" "tenant_backups" {
  for_each = var.tenants

  bucket = aws_s3_bucket.tenant_backups[each.key].id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_policy" "tenant_backups_tls_only" {
  for_each = var.tenants

  bucket = aws_s3_bucket.tenant_backups[each.key].id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "DenyInsecureTransport"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:*"
        Resource = [
          aws_s3_bucket.tenant_backups[each.key].arn,
          "${aws_s3_bucket.tenant_backups[each.key].arn}/*"
        ]
        Condition = {
          Bool = {
            "aws:SecureTransport" = "false"
          }
        }
      }
    ]
  })

  depends_on = [aws_s3_bucket_public_access_block.tenant_backups]
}

resource "aws_s3_bucket_lifecycle_configuration" "tenant_backups" {
  for_each = var.tenants

  bucket = aws_s3_bucket.tenant_backups[each.key].id

  rule {
    id     = "abort-incomplete-multipart"
    status = "Enabled"

    filter {}

    abort_incomplete_multipart_upload {
      days_after_initiation = 7
    }
  }

  rule {
    id     = "expire-noncurrent-versions"
    status = "Enabled"

    filter {}

    noncurrent_version_expiration {
      noncurrent_days = coalesce(
        each.value.backup_lifecycle_days,
        var.backup_lifecycle_noncurrent_days
      )
    }
  }
}

# ---------------------------------------------------------------------------
# IAM — instance profile (SSM + CW Logs + shared secrets + all tenant S3)
# ---------------------------------------------------------------------------

data "aws_iam_policy_document" "ec2_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "instance" {
  name_prefix        = "${var.name_prefix}-ec2-"
  assume_role_policy = data.aws_iam_policy_document.ec2_assume.json

  tags = merge(local.common_tags, {
    Name = "${var.name_prefix}-ec2-role"
  })
}

resource "aws_iam_role_policy_attachment" "ssm_core" {
  role       = aws_iam_role.instance.name
  policy_arn = "arn:${data.aws_partition.current.partition}:iam::aws:policy/AmazonSSMManagedInstanceCore"
}

resource "aws_iam_role_policy_attachment" "cw_agent" {
  role       = aws_iam_role.instance.name
  policy_arn = "arn:${data.aws_partition.current.partition}:iam::aws:policy/CloudWatchAgentServerPolicy"
}

data "aws_iam_policy_document" "instance_shared" {
  dynamic "statement" {
    for_each = local.create_rds ? [1] : []
    content {
      sid = "ReadSharedDbSecret"
      actions = [
        "secretsmanager:GetSecretValue",
        "secretsmanager:DescribeSecret"
      ]
      resources = [aws_secretsmanager_secret.db[0].arn]
    }
  }

  statement {
    sid = "TenantBackupBuckets"
    actions = [
      "s3:ListBucket",
      "s3:GetBucketLocation"
    ]
    resources = [for k, b in aws_s3_bucket.tenant_backups : b.arn]
  }

  statement {
    sid = "TenantBackupObjects"
    actions = [
      "s3:GetObject",
      "s3:PutObject",
      "s3:DeleteObject",
      "s3:AbortMultipartUpload",
      "s3:ListMultipartUploadParts"
    ]
    resources = [for k, b in aws_s3_bucket.tenant_backups : "${b.arn}/*"]
  }

  dynamic "statement" {
    for_each = local.secrets_kms != null ? [1] : []
    content {
      sid = "DecryptWithSharedKms"
      actions = [
        "kms:Decrypt",
        "kms:DescribeKey",
        "kms:GenerateDataKey"
      ]
      resources = [local.secrets_kms]
    }
  }
}

resource "aws_iam_role_policy" "instance_shared" {
  name_prefix = "${var.name_prefix}-shared-"
  role        = aws_iam_role.instance.id
  policy      = data.aws_iam_policy_document.instance_shared.json
}

resource "aws_iam_instance_profile" "this" {
  name_prefix = "${var.name_prefix}-ec2-"
  role        = aws_iam_role.instance.name

  tags = local.common_tags
}

# ---------------------------------------------------------------------------
# CloudWatch log group
# ---------------------------------------------------------------------------

resource "aws_cloudwatch_log_group" "app" {
  name              = "/optivantage/${var.name_prefix}/shared-host"
  retention_in_days = var.log_retention_days
  kms_key_id        = var.cloudwatch_log_group_kms_key_arn

  tags = merge(local.common_tags, {
    Name = "${var.name_prefix}-shared-logs"
  })
}

# ---------------------------------------------------------------------------
# Optional shared RDS PostgreSQL — private, encrypted, TLS forced
# ---------------------------------------------------------------------------

resource "aws_db_subnet_group" "this" {
  count = local.create_rds ? 1 : 0

  name_prefix = "${var.name_prefix}-db-"
  subnet_ids  = var.private_subnet_ids

  tags = merge(local.common_tags, {
    Name = "${var.name_prefix}-db-subnets"
  })
}

resource "aws_db_parameter_group" "postgres" {
  count = local.create_rds ? 1 : 0

  name_prefix = "${var.name_prefix}-pg-"
  family      = "postgres${split(".", var.db_engine_version)[0]}"
  description = "Force SSL for shared-host ${var.name_prefix}"

  parameter {
    name         = "rds.force_ssl"
    value        = "1"
    apply_method = "pending-reboot"
  }

  tags = merge(local.common_tags, {
    Name = "${var.name_prefix}-pg-params"
  })
}

resource "aws_db_instance" "this" {
  count = local.create_rds ? 1 : 0

  identifier_prefix = "${var.name_prefix}-"

  engine         = "postgres"
  engine_version = var.db_engine_version
  instance_class = var.db_instance_class

  allocated_storage     = var.db_allocated_storage_gb
  max_allocated_storage = var.db_allocated_storage_gb * 2
  storage_type          = "gp3"
  storage_encrypted     = true
  kms_key_id            = local.rds_kms

  db_name  = var.db_name == "postgres" ? null : var.db_name
  username = var.db_username
  password = random_password.db[0].result

  db_subnet_group_name   = aws_db_subnet_group.this[0].name
  vpc_security_group_ids = [var.db_security_group_id]
  publicly_accessible    = false
  multi_az               = var.db_multi_az
  parameter_group_name   = aws_db_parameter_group.postgres[0].name

  backup_retention_period   = var.backup_retention_days
  deletion_protection       = var.deletion_protection
  skip_final_snapshot       = !var.deletion_protection
  final_snapshot_identifier = var.deletion_protection ? "${var.name_prefix}-final" : null

  copy_tags_to_snapshot               = true
  apply_immediately                   = false
  auto_minor_version_upgrade          = true
  iam_database_authentication_enabled = true

  tags = merge(local.common_tags, {
    Name = "${var.name_prefix}-shared-postgres"
  })
}

# ---------------------------------------------------------------------------
# EC2 Graviton shared host — IMDSv2, encrypted volumes, no SSH key
# ---------------------------------------------------------------------------

data "aws_subnet" "app" {
  id = local.app_subnet_id
}

resource "aws_ebs_volume" "data" {
  availability_zone = data.aws_subnet.app.availability_zone
  size              = var.data_volume_gb
  type              = "gp3"
  encrypted         = true
  kms_key_id        = local.ebs_kms

  tags = merge(local.common_tags, {
    Name = "${var.name_prefix}-data"
  })
}

resource "aws_instance" "app" {
  ami                    = local.ami_id
  instance_type          = var.instance_type
  subnet_id              = local.app_subnet_id
  vpc_security_group_ids = [var.app_security_group_id]
  iam_instance_profile   = aws_iam_instance_profile.this.name

  # No key_name — access via SSM Session Manager only (zero SSH).
  associate_public_ip_address = true
  ebs_optimized               = true

  metadata_options {
    http_endpoint               = "enabled"
    http_tokens                 = "required"
    http_put_response_hop_limit = 2
    instance_metadata_tags      = "enabled"
  }

  root_block_device {
    volume_type = "gp3"
    volume_size = var.root_volume_gb
    encrypted   = true
    kms_key_id  = local.ebs_kms
  }

  user_data = <<-EOT
    #!/bin/bash
    set -euo pipefail
    # Shared-host bootstrap: SSM agent + data mount for Docker volumes.
    systemctl enable --now amazon-ssm-agent || true
    mkdir -p /var/lib/erp/shared /opt/erp/shared-host
    echo "tenants=${join(",", local.tenant_keys)}" > /opt/erp/shared-host/tenants.list
  EOT

  tags = merge(local.common_tags, {
    Name = "${var.name_prefix}-shared-host"
  })
}

resource "aws_volume_attachment" "data" {
  device_name = "/dev/xvdf"
  volume_id   = aws_ebs_volume.data.id
  instance_id = aws_instance.app.id
}

# ---------------------------------------------------------------------------
# GitHub OIDC deploy role (optional) — short-lived credentials, zero static keys
# ---------------------------------------------------------------------------

resource "aws_iam_openid_connect_provider" "github" {
  count = var.enable_github_oidc && var.github_oidc_provider_arn == "" ? 1 : 0

  url             = "https://token.actions.githubusercontent.com"
  client_id_list  = ["sts.amazonaws.com"]
  thumbprint_list = ["6938fd4d98bab03faadb97b34396831e3780aea1"]

  tags = local.common_tags
}

locals {
  github_oidc_provider_arn = var.enable_github_oidc ? (
    var.github_oidc_provider_arn != "" ? var.github_oidc_provider_arn : aws_iam_openid_connect_provider.github[0].arn
  ) : ""

  github_sub_conditions = [
    for ref in var.github_oidc_allowed_refs :
    "repo:${var.github_repository}:ref:${ref}"
  ]

  tenant_backup_arns = [for k, b in aws_s3_bucket.tenant_backups : b.arn]
  tenant_object_arns = [for k, b in aws_s3_bucket.tenant_backups : "${b.arn}/*"]
}

data "aws_iam_policy_document" "github_oidc_assume" {
  count = var.enable_github_oidc ? 1 : 0

  statement {
    actions = ["sts:AssumeRoleWithWebIdentity"]

    principals {
      type        = "Federated"
      identifiers = [local.github_oidc_provider_arn]
    }

    condition {
      test     = "StringEquals"
      variable = "token.actions.githubusercontent.com:aud"
      values   = ["sts.amazonaws.com"]
    }

    condition {
      test     = "StringLike"
      variable = "token.actions.githubusercontent.com:sub"
      values   = local.github_sub_conditions
    }
  }
}

resource "aws_iam_role" "github_oidc" {
  count = var.enable_github_oidc ? 1 : 0

  name_prefix        = "${var.name_prefix}-gha-"
  assume_role_policy = data.aws_iam_policy_document.github_oidc_assume[0].json

  tags = merge(local.common_tags, {
    Name = "${var.name_prefix}-github-oidc"
  })
}

data "aws_iam_policy_document" "github_oidc_deploy" {
  count = var.enable_github_oidc ? 1 : 0

  statement {
    sid = "DescribeSharedHostApis"
    actions = [
      "ec2:DescribeInstances",
      "ec2:DescribeVolumes",
      "ec2:DescribeSecurityGroups",
      "ec2:DescribeSubnets",
      "ec2:DescribeVpcs",
      "rds:DescribeDBInstances",
      "rds:DescribeDBSubnetGroups",
      "rds:DescribeDBParameterGroups",
      "logs:DescribeLogGroups",
      "iam:GetRole",
      "iam:GetInstanceProfile",
      "iam:ListRolePolicies",
      "iam:GetRolePolicy",
      "ssm:SendCommand",
      "ssm:GetCommandInvocation",
      "ssm:DescribeInstanceInformation"
    ]
    resources = ["*"]
  }

  dynamic "statement" {
    for_each = local.create_rds ? [1] : []
    content {
      sid = "SharedDbSecretRead"
      actions = [
        "secretsmanager:DescribeSecret",
        "secretsmanager:GetSecretValue"
      ]
      resources = [aws_secretsmanager_secret.db[0].arn]
    }
  }

  statement {
    sid       = "TenantBackupBuckets"
    actions   = ["s3:ListBucket", "s3:GetBucketLocation"]
    resources = local.tenant_backup_arns
  }

  statement {
    sid       = "TenantBackupObjects"
    actions   = ["s3:GetObject", "s3:PutObject"]
    resources = local.tenant_object_arns
  }
}

resource "aws_iam_role_policy" "github_oidc" {
  count = var.enable_github_oidc ? 1 : 0

  name_prefix = "${var.name_prefix}-gha-"
  role        = aws_iam_role.github_oidc[0].id
  policy      = data.aws_iam_policy_document.github_oidc_deploy[0].json
}
