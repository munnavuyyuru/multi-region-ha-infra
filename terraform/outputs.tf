output "aws_account_id" {
  description = "AWS account used by Terraform"
  value       = data.aws_caller_identity.current.account_id
}

output "deployment_region" {
  description = "Current Terraform deployment region"
  value       = data.aws_region.current.name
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

output "primary_target_group_arn" {
  value = module.primary_application.target_group_arn
}

output "primary_autoscaling_group" {
  value = module.primary_application.autoscaling_group_name
}

output "dr_alb_dns_name" {
  value = module.dr_application.alb_dns_name
}

output "dr_target_group_arn" {
  value = module.dr_application.target_group_arn
}

output "dr_autoscaling_group" {
  value = module.dr_application.autoscaling_group_name
}
