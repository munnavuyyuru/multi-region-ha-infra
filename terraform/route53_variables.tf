variable "route53_failover" {
  description = "Route 53 failover DNS configuration"

  type = object({
    enabled     = bool
    zone_id     = string
    record_name = string
  })

  default = {
    enabled     = false
    zone_id     = ""
    record_name = ""
  }

  validation {
    condition = (
      !var.route53_failover.enabled ||
      (
        length(trimspace(var.route53_failover.zone_id)) > 0 &&
        length(trimspace(var.route53_failover.record_name)) > 0
      )
    )

    error_message = "When Route 53 failover is enabled, provide both a hosted zone ID and a DNS record name."
  }
}
