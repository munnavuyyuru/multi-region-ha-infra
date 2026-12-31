data "aws_caller_identity" "current" {}

data "aws_region" "current" {}

locals {
  # After a failback, the new Mumbai database becomes the application target.
  mumbai_application_db_host = var.failback_replica_enabled ? aws_db_instance.failback_replica[0].address : aws_db_instance.primary.address
}

# Mumbai primary network
module "primary_network" {
  source = "./modules/networking"

  name     = "ha-primary"
  vpc_cidr = "10.0.0.0/16"

  public_subnet_cidrs = [
    "10.0.1.0/24",
    "10.0.2.0/24"
  ]

  private_subnet_cidrs = [
    "10.0.11.0/24",
    "10.0.12.0/24"
  ]
}

# Singapore disaster recovery network
module "dr_network" {
  source = "./modules/networking"

  providers = {
    aws = aws.dr
  }

  name     = "ha-dr"
  vpc_cidr = "10.1.0.0/16"

  public_subnet_cidrs = [
    "10.1.1.0/24",
    "10.1.2.0/24"
  ]

  private_subnet_cidrs = [
    "10.1.11.0/24",
    "10.1.12.0/24"
  ]
}


module "primary_application" {
  source = "./modules/application"

  name               = "ha-primary"
  region_name        = "ap-south-1"
  vpc_id             = module.primary_network.vpc_id
  public_subnet_ids  = module.primary_network.public_subnet_ids
  private_subnet_ids = module.primary_network.private_subnet_ids

  # Two instances across two AZs for primary-region availability
  desired_capacity = var.primary_desired_capacity

  db_host               = local.mumbai_application_db_host
  db_username           = var.db_username
  db_name               = "haapp"
  db_port               = 5432
  db_password_parameter = "/multi-region-ha/database/password"
  db_read_only          = false
}

module "dr_application" {
  source                  = "./modules/application"
  dr_activation_parameter = aws_ssm_parameter.dr_activation.name

  providers = {
    aws = aws.dr
  }

  name               = "ha-dr"
  region_name        = "ap-southeast-1"
  vpc_id             = module.dr_network.vpc_id
  public_subnet_ids  = module.dr_network.public_subnet_ids
  private_subnet_ids = module.dr_network.private_subnet_ids

  # One running instance as the warm standby
  desired_capacity = 1

  db_host               = aws_db_instance.dr_replica.address
  db_username           = var.db_username
  db_name               = "haapp"
  db_port               = 5432
  db_password_parameter = "/multi-region-ha/database/password"
  db_read_only          = true
}

# Singapore DR activation control.
# It starts disabled and is manually enabled during approved failover.

resource "aws_ssm_parameter" "dr_activation" {
  provider = aws.dr

  name        = "/multi-region-ha/dr/active"
  description = "Controls whether the Singapore DR application accepts writes"
  type        = "String"
  value       = "false"

  tags = {
    Project = "multi-region-ha"
    Role    = "dr-activation"
  }

  # Preserve manual activation changes during normal Terraform applies.
  lifecycle {
    ignore_changes = [value]
  }
}
