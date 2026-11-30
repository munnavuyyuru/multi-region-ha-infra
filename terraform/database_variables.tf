
variable "db_username" {
  description = "PostgreSQL administrator username"
  type        = string
  default     = "HA-admin"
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
