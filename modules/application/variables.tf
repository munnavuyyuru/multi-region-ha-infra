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

variable "db_host" {
  description = "Database hostname for the application"
  type        = string
  default     = ""
}

variable "db_username" {
  description = "Database username for the application"
  type        = string
  default     = "haadmin"
}

variable "db_name" {
  description = "Database name for the application"
  type        = string
  default     = "haapp"
}

variable "db_port" {
  description = "Database port for the application"
  type        = number
  default     = 5432
}

variable "db_password_parameter" {
  description = "SSM Parameter Store name holding the database password"
  type        = string
  default     = "/multi-region-ha/database/password"
}


variable "db_read_only" {
  description = "Whether the application must prevent database writes"
  type        = bool
  default     = false
}

variable "dr_activation_parameter" {
  description = "SSM parameter used to activate the DR application"
  type        = string
  default     = ""
}
