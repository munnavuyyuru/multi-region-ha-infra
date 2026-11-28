# Primary region: Mumbai
provider "aws" {
  region = "ap-south-1"

  default_tags {
    tags = {
      Project     = "multi-region-ha"
      Environment = "dev"
      ManagedBy   = "Terraform"
    }
  }
}

# Disaster recovery region: Singapore
provider "aws" {
  alias  = "dr"
  region = "ap-southeast-1"

  default_tags {
    tags = {
      Project     = "multi-region-ha"
      Environment = "dev"
      ManagedBy   = "Terraform"
    }
  }
}
