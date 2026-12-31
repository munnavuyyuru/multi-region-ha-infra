variable "primary_desired_capacity" {
  description = "Desired and minimum instance count for the Mumbai application Auto Scaling group"
  type        = number
  default     = 2

  validation {
    condition     = var.primary_desired_capacity >= 0 && var.primary_desired_capacity <= 3
    error_message = "primary_desired_capacity must be between 0 and 3."
  }
}
