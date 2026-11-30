resource "aws_ssm_parameter" "db_password" {
  name        = "/multi-region-ha/database/password"
  description = "PostgreSQL password for the HA application"
  type        = "SecureString"
  value       = var.db_password

  tags = {
    Project = "multi-region-ha"
  }
}

resource "aws_ssm_parameter" "dr_db_password" {
  provider = aws.dr

  name        = "/multi-region-ha/database/password"
  description = "DR PostgreSQL administrator password"
  type        = "SecureString"
  value       = var.db_password

  tags = {
    Name      = "ha-dr-db-password"
    Project   = "multi-region-ha"
    ManagedBy = "Terraform"
  }
}
