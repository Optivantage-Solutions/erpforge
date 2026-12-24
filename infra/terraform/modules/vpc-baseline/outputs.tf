# SPDX-License-Identifier: Apache-2.0

output "vpc_id" {
  description = "ID of the VPC."
  value       = aws_vpc.this.id
}

output "vpc_cidr" {
  description = "CIDR block of the VPC."
  value       = aws_vpc.this.cidr_block
}

output "public_subnet_ids" {
  description = "Public subnet IDs (app host placement)."
  value       = aws_subnet.public[*].id
}

output "private_subnet_ids" {
  description = "Private subnet IDs (RDS placement)."
  value       = aws_subnet.private[*].id
}

output "app_security_group_id" {
  description = "Security group ID for the ERP app host (no SSH)."
  value       = aws_security_group.app.id
}

output "db_security_group_id" {
  description = "Security group ID for RDS PostgreSQL."
  value       = aws_security_group.db.id
}

output "s3_gateway_endpoint_id" {
  description = "S3 Gateway VPC Endpoint ID, if enabled."
  value       = try(aws_vpc_endpoint.s3[0].id, null)
}

output "availability_zones" {
  description = "Availability zones used by this VPC."
  value       = local.azs
}
