output "aws_account_id" {
  description = "AWS account used by Terraform"
  value       = data.aws_caller_identity.current.account_id
}

output "deployment_region" {
  description = "Current Terraform deployment region"
  value       = data.aws_region.current.name
}
