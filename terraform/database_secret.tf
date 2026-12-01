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
  description = "PostgreSQL password for the Singapore DR application"
  type        = "SecureString"
  value       = var.db_password

  tags = {
    Project = "multi-region-ha"
    Role    = "disaster-recovery"
  }
}
