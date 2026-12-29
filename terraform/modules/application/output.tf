output "alb_dns_name" {
  description = "Public DNS name of the application load balancer"
  value       = aws_lb.app.dns_name
}

output "alb_arn" {
  description = "Application load balancer ARN"
  value       = aws_lb.app.arn
}

output "target_group_arn" {
  description = "Application target group ARN"
  value       = aws_lb_target_group.app.arn
}

output "autoscaling_group_name" {
  description = "Application Auto Scaling Group"
  value       = aws_autoscaling_group.app.name
}


output "app_security_group_id" {
  description = "Security group ID for the private application instances"
  value       = aws_security_group.app.id
}

output "alb_zone_id" {
  description = "Route 53 hosted zone ID associated with the ALB"
  value       = aws_lb.app.zone_id
}

output "alb_arn_suffix" {
  description = "ARN suffix of the ALB, used as a CloudWatch metric dimension"
  value       = aws_lb.app.arn_suffix
}
