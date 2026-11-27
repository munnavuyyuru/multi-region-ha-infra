terraform {
  backend "s3" {
    bucket       = "ha-project-tfstate-786778375183-5932b67b"
    key          = "multi-region-ha/dev/terraform.tfstate"
    region       = "ap-south-1"
    encrypt      = true
    use_lockfile = true
  }
}
