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
