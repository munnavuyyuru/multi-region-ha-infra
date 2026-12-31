output "aws_account_id" {
  description = "AWS account used by Terraform"
  value       = data.aws_caller_identity.current.account_id
}

output "deployment_region" {
  description = "Current Terraform deployment region"
  value       = data.aws_region.current.region
}

output "primary_vpc_id" {
  value = module.primary_network.vpc_id
}

output "primary_public_subnets" {
  value = module.primary_network.public_subnet_ids
}

output "primary_private_subnets" {
  value = module.primary_network.private_subnet_ids
}

output "primary_nat_gateway" {
  value = module.primary_network.nat_gateway_id
}

output "dr_vpc_id" {
  value = module.dr_network.vpc_id
}

output "dr_public_subnets" {
  value = module.dr_network.public_subnet_ids
}

output "dr_private_subnets" {
  value = module.dr_network.private_subnet_ids
}

output "dr_nat_gateway" {
  value = module.dr_network.nat_gateway_id
}


output "primary_alb_dns_name" {
  value = module.primary_application.alb_dns_name
}

output "primary_alb_zone_id" {
  description = "Route 53 hosted zone ID of the Mumbai ALB (alias target)"
  value       = module.primary_application.alb_zone_id
}

output "primary_target_group_arn" {
  value = module.primary_application.target_group_arn
}

output "primary_autoscaling_group" {
  value = module.primary_application.autoscaling_group_name
}

output "dr_alb_dns_name" {
  value = module.dr_application.alb_dns_name
}

output "dr_alb_zone_id" {
  description = "Route 53 hosted zone ID of the Singapore ALB (alias target)"
  value       = module.dr_application.alb_zone_id
}

output "dr_target_group_arn" {
  value = module.dr_application.target_group_arn
}

output "dr_autoscaling_group" {
  value = module.dr_application.autoscaling_group_name
}


output "primary_db_endpoint" {
  description = "Original Mumbai PostgreSQL endpoint, retained after failback for reference"
  value       = aws_db_instance.primary.address
}

output "mumbai_active_db_endpoint" {
  description = "Mumbai database endpoint currently used by the application"
  value       = local.mumbai_application_db_host
}

output "failback_replica_endpoint" {
  description = "Replacement Mumbai PostgreSQL endpoint created for failback, when enabled"
  value       = try(aws_db_instance.failback_replica[0].address, null)
}

output "failback_replica_identifier" {
  description = "Replacement Mumbai PostgreSQL identifier created for failback, when enabled"
  value       = try(aws_db_instance.failback_replica[0].identifier, null)
}

output "primary_db_port" {
  value = aws_db_instance.primary.port
}

output "primary_db_identifier" {
  value = aws_db_instance.primary.identifier
}

output "dr_db_endpoint" {
  description = "DR read replica endpoint in Singapore"
  value       = aws_db_instance.dr_replica.address
}

output "dr_db_identifier" {
  value = aws_db_instance.dr_replica.identifier
}
