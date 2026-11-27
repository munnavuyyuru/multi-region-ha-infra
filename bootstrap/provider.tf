
provider "aws" {
  region = "ap-south-1"

  default_tags {
    tags = {
      Project     = "multi-region-ha"
      Environment = "learning"
      ManagedBy   = "Terraform"
    }
  }
}
