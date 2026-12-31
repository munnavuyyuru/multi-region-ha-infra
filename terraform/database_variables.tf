variable "db_username" {
  description = "PostgreSQL administrator username"
  type        = string
  default     = "haadmin"
}

variable "db_password" {
  description = "PostgreSQL administrator password"
  type        = string
  sensitive   = true

  validation {
    condition     = length(var.db_password) >= 12
    error_message = "Database password must be at least 12 characters."
  }
}

variable "db_backup_retention_period" {
  description = "Number of days to retain automated backups on the Mumbai primary (0-35)"
  type        = number
  default     = 1

  validation {
    condition     = var.db_backup_retention_period >= 0 && var.db_backup_retention_period <= 35
    error_message = "db_backup_retention_period must be between 0 and 35."
  }
}

variable "db_deletion_protection" {
  description = "Enable RDS deletion protection. Enable for shared/production environments; default false keeps lab teardown easy."
  type        = bool
  default     = false
}

variable "db_skip_final_snapshot" {
  description = "Skip the final RDS snapshot on destroy. Default true is lab-only; set false before destroying durable environments."
  type        = bool
  default     = true
}

variable "db_final_snapshot_identifier" {
  description = "Base name for the final snapshot when db_skip_final_snapshot is false"
  type        = string
  default     = "ha-primary-postgres-final-snapshot"
}

variable "failback_replica_enabled" {
  description = "Create the replacement Mumbai replica from promoted Singapore during a controlled failback"
  type        = bool
  default     = false
}

variable "failback_replica_identifier" {
  description = "Identifier for the replacement Mumbai database created during failback"
  type        = string
  default     = "ha-primary-postgres-failback"
}
