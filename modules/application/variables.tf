variable "name" {
  description = "Application environment name"
  type        = string
}

variable "region_name" {
  description = "AWS region displayed by the Flask application"
  type        = string
}

variable "vpc_id" {
  description = "VPC where the application will run"
  type        = string
}

variable "public_subnet_ids" {
  description = "Public subnets for the ALB"
  type        = list(string)
}

variable "private_subnet_ids" {
  description = "Private subnets for EC2 instances"
  type        = list(string)
}

variable "desired_capacity" {
  description = "Desired number of EC2 instances"
  type        = number
}
