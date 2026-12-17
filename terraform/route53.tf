locals {
  enable_route53_failover = var.route53_failover.enabled
}

# ---------------------------------------------------------------------------
# Health checks are MONITORING ONLY.
#
# They are deliberately NOT attached to the serving records. Attaching them
# would let Route 53 switch traffic automatically in both directions,
# including an unsafe failback the instant Mumbai's health check recovers.
# Traffic only moves when an operator runs scripts/dr/switch_traffic.sh.
# ---------------------------------------------------------------------------

# Monitors the Mumbai application and its database connection.
resource "aws_route53_health_check" "primary" {
  count = local.enable_route53_failover ? 1 : 0

  fqdn              = module.primary_application.alb_dns_name
  port              = 80
  type              = "HTTP"
  resource_path     = "/api/status"
  failure_threshold = 3
  request_interval  = 30

  tags = {
    Name = "ha-primary-mumbai-health-check"
    Role = "primary"
  }
}

# Reports ready only after operator activation AND a promoted (writable)
# database.
resource "aws_route53_health_check" "dr" {
  count = local.enable_route53_failover ? 1 : 0

  fqdn              = module.dr_application.alb_dns_name
  port              = 80
  type              = "HTTP"
  resource_path     = "/dr-ready"
  failure_threshold = 3
  request_interval  = 30

  tags = {
    Name = "ha-dr-singapore-readiness-check"
    Role = "secondary"
  }
}

# Mumbai primary record. No health_check_id: Route 53 always serves this
# record unless an operator rewrites it.
resource "aws_route53_record" "primary" {
  count = local.enable_route53_failover ? 1 : 0

  zone_id        = var.route53_failover.zone_id
  name           = var.route53_failover.record_name
  type           = "A"
  set_identifier = "mumbai-primary"

  failover_routing_policy {
    type = "PRIMARY"
  }

  alias {
    name                   = module.primary_application.alb_dns_name
    zone_id                = module.primary_application.alb_zone_id
    evaluate_target_health = false
  }

  # The operator rewrites this target during a failover. Without this,
  # `terraform apply` would silently drag traffic back to Mumbai.
  lifecycle {
    ignore_changes = [alias]
  }
}

# Singapore secondary record. Also unattached, so it never receives traffic
# on its own.
resource "aws_route53_record" "dr" {
  count = local.enable_route53_failover ? 1 : 0

  zone_id        = var.route53_failover.zone_id
  name           = var.route53_failover.record_name
  type           = "A"
  set_identifier = "singapore-secondary"

  failover_routing_policy {
    type = "SECONDARY"
  }

  alias {
    name                   = module.dr_application.alb_dns_name
    zone_id                = module.dr_application.alb_zone_id
    evaluate_target_health = false
  }

  lifecycle {
    ignore_changes = [alias]
  }
}

output "application_dns_name" {
  description = "DNS name used to access the multi-region application"

  value = (
    local.enable_route53_failover
    ? aws_route53_record.primary[0].fqdn
    : null
  )
}

output "primary_health_check_id" {
  description = "Route 53 health check ID for the Mumbai application (monitoring only)"
  value       = try(aws_route53_health_check.primary[0].id, null)
}

output "dr_health_check_id" {
  description = "Route 53 health check ID for the Singapore DR application (monitoring only)"
  value       = try(aws_route53_health_check.dr[0].id, null)
}
