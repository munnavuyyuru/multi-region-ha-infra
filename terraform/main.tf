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
