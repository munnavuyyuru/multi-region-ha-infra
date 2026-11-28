data "aws_caller_identity" "current" {}

data "aws_region" "current" {}

# Mumbai primary network
module "primary_network" {
  source = "../modules/networking"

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
  source = "../modules/networking"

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
  source = "../modules/application"

  name               = "ha-primary"
  region_name        = "ap-south-1"
  vpc_id             = module.primary_network.vpc_id
  public_subnet_ids  = module.primary_network.public_subnet_ids
  private_subnet_ids = module.primary_network.private_subnet_ids

  # Two instances across two AZs for primary-region availability
  desired_capacity = 2
}

module "dr_application" {
  source = "../modules/application"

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
}
