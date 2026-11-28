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
