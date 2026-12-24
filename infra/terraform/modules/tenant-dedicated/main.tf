# SPDX-License-Identifier: Apache-2.0
#
# Single-tenant stack: EC2 Graviton + RDS PostgreSQL + S3 backups + Secrets + IAM.
# Never hardcodes credentials — passwords come from random_password → Secrets Manager.

data "aws_partition" "current" {}

data "aws_ssm_parameter" "al2023_arm64" {
  count = var.ami_id == null ? 1 : 0
  name  = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-arm64"
}

locals {
  ami_id = var.ami_id != null ? var.ami_id : data.aws_ssm_parameter.al2023_arm64[0].value

  common_tags = merge(var.tags, {
    Module = "tenant-dedicated"
  })

  # Prefer first public subnet for the single app host
  app_subnet_id = var.public_subnet_ids[0]

  secrets_kms = var.kms_key_arn
  ebs_kms     = var.kms_key_arn
  rds_kms     = var.kms_key_arn
  s3_kms      = var.kms_key_arn

  # Stable public IP for DNS when EIP is enabled; otherwise the instance's ephemeral IP.
  app_public_ip = length(aws_eip.app) > 0 ? aws_eip.app[0].public_ip : aws_instance.app.public_ip
}

# ---------------------------------------------------------------------------
# Secrets (generated — never hardcoded)
# ---------------------------------------------------------------------------

resource "random_password" "db" {
  length           = 32
  special          = true
  override_special = "!#$%&*()-_=+[]{}<>:?"
}

resource "random_password" "admin_master" {
  length           = 32
  special          = true
  override_special = "!#$%&*()-_=+[]{}<>:?"
}

resource "aws_secretsmanager_secret" "db" {
  name_prefix             = "${var.name_prefix}-db-"
  description             = "RDS PostgreSQL credentials for ${var.name_prefix}"
  kms_key_id              = local.secrets_kms
  recovery_window_in_days = 7

  tags = merge(local.common_tags, {
    Name = "${var.name_prefix}-db-secret"
  })
}

resource "aws_secretsmanager_secret_version" "db" {
  secret_id = aws_secretsmanager_secret.db.id
  secret_string = jsonencode({
    username = var.db_username
    password = random_password.db.result
    engine   = "postgres"
    host     = aws_db_instance.this.address
    port     = aws_db_instance.this.port
    dbname   = var.db_name
  })
}

resource "aws_secretsmanager_secret" "admin_master" {
  name_prefix             = "${var.name_prefix}-admin-"
  description             = "ERP admin master password for ${var.name_prefix}"
  kms_key_id              = local.secrets_kms
  recovery_window_in_days = 7

  tags = merge(local.common_tags, {
    Name = "${var.name_prefix}-admin-secret"
  })
}

resource "aws_secretsmanager_secret_version" "admin_master" {
  secret_id = aws_secretsmanager_secret.admin_master.id
  secret_string = jsonencode({
    password = random_password.admin_master.result
  })
}

# ---------------------------------------------------------------------------
# S3 backup bucket — private, versioned, encrypted, TLS-only
# ---------------------------------------------------------------------------

resource "aws_s3_bucket" "backups" {
  bucket_prefix = "${var.name_prefix}-backups-"
  force_destroy = false

  tags = merge(local.common_tags, {
    Name = "${var.name_prefix}-backups"
  })
}

resource "aws_s3_bucket_versioning" "backups" {
  bucket = aws_s3_bucket.backups.id

  versioning_configuration {
    status = "Enabled"
  }
}

resource "aws_s3_bucket_server_side_encryption_configuration" "backups" {
  bucket = aws_s3_bucket.backups.id

  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm     = local.s3_kms != null ? "aws:kms" : "AES256"
      kms_master_key_id = local.s3_kms
    }
    bucket_key_enabled = local.s3_kms != null
  }
}

resource "aws_s3_bucket_public_access_block" "backups" {
  bucket = aws_s3_bucket.backups.id

  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_policy" "backups_tls_only" {
  bucket = aws_s3_bucket.backups.id

  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Sid       = "DenyInsecureTransport"
        Effect    = "Deny"
        Principal = "*"
        Action    = "s3:*"
        Resource = [
          aws_s3_bucket.backups.arn,
          "${aws_s3_bucket.backups.arn}/*"
        ]
        Condition = {
          Bool = {
            "aws:SecureTransport" = "false"
          }
        }
      }
    ]
  })

  depends_on = [aws_s3_bucket_public_access_block.backups]
}

resource "aws_s3_bucket_lifecycle_configuration" "backups" {
  bucket = aws_s3_bucket.backups.id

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
      noncurrent_days = var.backup_lifecycle_noncurrent_days
    }
  }
}

# ---------------------------------------------------------------------------
# IAM — instance profile (SSM + CW Logs + tenant secrets + tenant S3)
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

data "aws_iam_policy_document" "instance_tenant" {
  statement {
    sid = "ReadTenantSecrets"
    actions = [
      "secretsmanager:GetSecretValue",
      "secretsmanager:DescribeSecret"
    ]
    resources = [
      aws_secretsmanager_secret.db.arn,
      aws_secretsmanager_secret.admin_master.arn
    ]
  }

  statement {
    sid = "TenantBackupBucket"
    actions = [
      "s3:ListBucket",
      "s3:GetBucketLocation"
    ]
    resources = [aws_s3_bucket.backups.arn]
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
    resources = ["${aws_s3_bucket.backups.arn}/*"]
  }

  dynamic "statement" {
    for_each = local.secrets_kms != null ? [1] : []
    content {
      sid = "DecryptWithTenantKms"
      actions = [
        "kms:Decrypt",
        "kms:DescribeKey",
        "kms:GenerateDataKey"
      ]
      resources = [local.secrets_kms]
    }
  }
}

resource "aws_iam_role_policy" "instance_tenant" {
  name_prefix = "${var.name_prefix}-tenant-"
  role        = aws_iam_role.instance.id
  policy      = data.aws_iam_policy_document.instance_tenant.json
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
  name              = "/optivantage/${var.name_prefix}/app"
  retention_in_days = var.log_retention_days
  kms_key_id        = var.cloudwatch_log_group_kms_key_arn

  tags = merge(local.common_tags, {
    Name = "${var.name_prefix}-app-logs"
  })
}

# ---------------------------------------------------------------------------
# RDS PostgreSQL — private, encrypted, TLS forced
# ---------------------------------------------------------------------------

resource "aws_db_subnet_group" "this" {
  name_prefix = "${var.name_prefix}-db-"
  subnet_ids  = var.private_subnet_ids

  tags = merge(local.common_tags, {
    Name = "${var.name_prefix}-db-subnets"
  })
}

resource "aws_db_parameter_group" "postgres" {
  name_prefix = "${var.name_prefix}-pg-"
  family      = "postgres${split(".", var.db_engine_version)[0]}"
  description = "Force SSL for ${var.name_prefix}"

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
  identifier_prefix = "${var.name_prefix}-"

  engine         = "postgres"
  engine_version = var.db_engine_version
  instance_class = var.db_instance_class

  allocated_storage     = var.db_allocated_storage_gb
  max_allocated_storage = var.db_allocated_storage_gb * 2
  storage_type          = "gp3"
  storage_encrypted     = true
  kms_key_id            = local.rds_kms

  db_name  = var.db_name
  username = var.db_username
  password = random_password.db.result

  db_subnet_group_name   = aws_db_subnet_group.this.name
  vpc_security_group_ids = [var.db_security_group_id]
  publicly_accessible    = false
  multi_az               = var.db_multi_az
  parameter_group_name   = aws_db_parameter_group.postgres.name

  backup_retention_period   = var.backup_retention_days
  deletion_protection       = var.deletion_protection
  skip_final_snapshot       = !var.deletion_protection
  final_snapshot_identifier = var.deletion_protection ? "${var.name_prefix}-final" : null

  copy_tags_to_snapshot               = true
  apply_immediately                   = false
  auto_minor_version_upgrade          = true
  iam_database_authentication_enabled = true

  tags = merge(local.common_tags, {
    Name = "${var.name_prefix}-postgres"
  })
}

# ---------------------------------------------------------------------------
# EC2 Graviton app host — IMDSv2, encrypted volumes, no SSH key required
# ---------------------------------------------------------------------------

resource "aws_ebs_volume" "filestore" {
  availability_zone = data.aws_subnet.app.availability_zone
  size              = var.filestore_volume_gb
  type              = "gp3"
  encrypted         = true
  kms_key_id        = local.ebs_kms

  tags = merge(local.common_tags, {
    Name = "${var.name_prefix}-filestore"
  })
}

data "aws_subnet" "app" {
  id = local.app_subnet_id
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

  # Idempotent AL2023 ARM64 bootstrap: docker + compose + /opt/erpforge layout.
  user_data                   = templatefile("${path.module}/user_data.sh.tftpl", { name_prefix = var.name_prefix })
  user_data_replace_on_change = true

  tags = merge(local.common_tags, {
    Name = "${var.name_prefix}-app"
  })
}

resource "aws_eip" "app" {
  count  = var.enable_eip ? 1 : 0
  domain = "vpc"

  tags = merge(local.common_tags, {
    Name = "${var.name_prefix}-app-eip"
  })
}

resource "aws_eip_association" "app" {
  count         = var.enable_eip ? 1 : 0
  instance_id   = aws_instance.app.id
  allocation_id = aws_eip.app[0].id
}

resource "aws_volume_attachment" "filestore" {
  device_name = "/dev/xvdf"
  volume_id   = aws_ebs_volume.filestore.id
  instance_id = aws_instance.app.id
}

# ---------------------------------------------------------------------------
# GitHub OIDC deploy role (optional) — short-lived credentials, zero static keys
# ---------------------------------------------------------------------------

resource "aws_iam_openid_connect_provider" "github" {
  count = var.enable_github_oidc && var.github_oidc_provider_arn == "" ? 1 : 0

  url            = "https://token.actions.githubusercontent.com"
  client_id_list = ["sts.amazonaws.com"]
  # GitHub Actions OIDC IdP intermediate CA thumbprint (attribute still required).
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

  # Describe/list APIs are account-scoped by AWS and require Resource "*".
  # Object/secret access below is constrained to this tenant only.
  statement {
    sid = "DescribeTenantScopedApis"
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
      "iam:GetRolePolicy"
    ]
    resources = ["*"]
  }

  statement {
    sid = "TenantSecretsRead"
    actions = [
      "secretsmanager:DescribeSecret",
      "secretsmanager:GetSecretValue"
    ]
    resources = [
      aws_secretsmanager_secret.db.arn,
      aws_secretsmanager_secret.admin_master.arn
    ]
  }

  statement {
    sid = "TenantBackupBucket"
    actions = [
      "s3:ListBucket",
      "s3:GetBucketLocation"
    ]
    resources = [aws_s3_bucket.backups.arn]
  }

  statement {
    sid       = "TenantBackupObjects"
    actions   = ["s3:GetObject", "s3:PutObject"]
    resources = ["${aws_s3_bucket.backups.arn}/*"]
  }
}

resource "aws_iam_role_policy" "github_oidc" {
  count = var.enable_github_oidc ? 1 : 0

  name_prefix = "${var.name_prefix}-gha-"
  role        = aws_iam_role.github_oidc[0].id
  policy      = data.aws_iam_policy_document.github_oidc_deploy[0].json
}
