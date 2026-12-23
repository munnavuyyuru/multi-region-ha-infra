variable "alarm_email" {
  description = "Optional email address subscribed to the primary and DR alarm topics. Leave empty to skip email subscriptions."
  type        = string
  default     = ""

  validation {
    condition     = var.alarm_email == "" || can(regex("^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$", var.alarm_email))
    error_message = "alarm_email must be empty or a valid-looking email address."
  }
}
