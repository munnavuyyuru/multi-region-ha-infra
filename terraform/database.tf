# PRIMARY REGION: MUMBAI

resource "aws_db_subnet_group" "primary" {
  name       = "ha-primary-db-subnet-group"
  subnet_ids = module.primary_network.private_subnet_ids

  tags = {
    Name = "ha-primary-db-subnet-group"
  }
}

resource "aws_security_group" "primary_db" {
  name        = "ha-primary-db-sg"
  description = "PostgreSQL access from Mumbai application instances"
  vpc_id      = module.primary_network.vpc_id

  ingress {
    description     = "PostgreSQL from primary application"
    from_port       = 5432
    to_port         = 5432
    protocol        = "tcp"
    security_groups = [module.primary_application.app_security_group_id]
  }

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = {
    Name = "ha-primary-db-sg"
  }
}

resource "aws_kms_key" "primary_db" {
  description             = "Encryption key for primary RDS database"
  deletion_window_in_days = 7

  tags = {
    Name = "ha-primary-db-key"
  }
}

resource "aws_kms_alias" "primary_db" {
  name          = "alias/ha-primary-db"
  target_key_id = aws_kms_key.primary_db.key_id
}

resource "aws_db_instance" "primary" {
  identifier = "ha-primary-postgres"

  engine         = "postgres"
  engine_version = "16"
  instance_class = "db.t3.micro"

  username = var.db_username
  password = var.db_password

  allocated_storage     = 20
  max_allocated_storage = 30
  storage_type          = "gp3"
  storage_encrypted     = true
  kms_key_id            = aws_kms_key.primary_db.arn

  db_name = "haapp"

  db_subnet_group_name   = aws_db_subnet_group.primary.name
  vpc_security_group_ids = [aws_security_group.primary_db.id]

  multi_az            = true
  publicly_accessible = false

  backup_retention_period = var.db_backup_retention_period
  backup_window           = "18:00-19:00"
  maintenance_window      = "Mon:19:00-Mon:20:00"

  auto_minor_version_upgrade = true

  deletion_protection       = var.db_deletion_protection
  skip_final_snapshot       = var.db_skip_final_snapshot
  final_snapshot_identifier = var.db_skip_final_snapshot ? null : var.db_final_snapshot_identifier

  tags = {
    Name      = "ha-primary-postgres"
    Role      = "primary"
    Project   = "multi-region-ha"
    ManagedBy = "Terraform"
  }

  # Fixed identifier + create_before_destroy would collide during replacement.
}

# FAILBACK REPLICA: MUMBAI
# Created only after Singapore is promoted. It never replaces or reuses the
# old Mumbai database, which is kept stopped as a diverged snapshot.

resource "aws_db_instance" "failback_replica" {
  count = var.failback_replica_enabled ? 1 : 0

  identifier = var.failback_replica_identifier

  engine         = "postgres"
  engine_version = "16"
  instance_class = "db.t3.micro"

  allocated_storage     = 20
  max_allocated_storage = 30
  storage_type          = "gp3"
  storage_encrypted     = true
  kms_key_id            = aws_kms_key.primary_db.arn

  db_subnet_group_name   = aws_db_subnet_group.primary.name
  vpc_security_group_ids = [aws_security_group.primary_db.id]

  multi_az            = false
  publicly_accessible = false

  replicate_source_db = aws_db_instance.dr_replica.arn

  auto_minor_version_upgrade = true
  apply_immediately          = true

  deletion_protection       = var.db_deletion_protection
  skip_final_snapshot       = var.db_skip_final_snapshot
  final_snapshot_identifier = var.db_skip_final_snapshot ? null : "${var.db_final_snapshot_identifier}-failback"

  tags = {
    Name      = var.failback_replica_identifier
    Role      = "failback-replica"
    Project   = "multi-region-ha"
    ManagedBy = "Terraform"
  }

  lifecycle {
    # Promotion removes the replica source in AWS; keep the promoted database
    # instead of trying to recreate it as a replica.
    ignore_changes = [replicate_source_db]
  }
}

# DR REGION: SINGAPORE

resource "aws_db_subnet_group" "dr" {
  provider = aws.dr

  name       = "ha-dr-db-subnet-group"
  subnet_ids = module.dr_network.private_subnet_ids

  tags = {
    Name = "ha-dr-db-subnet-group"
  }
}

resource "aws_security_group" "dr_db" {
  provider = aws.dr

  name        = "ha-dr-db-sg"
  description = "PostgreSQL access from Singapore application instances"
  vpc_id      = module.dr_network.vpc_id

  ingress {
    description     = "PostgreSQL from DR application"
    from_port       = 5432
    to_port         = 5432
    protocol        = "tcp"
    security_groups = [module.dr_application.app_security_group_id]
  }

  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }

  tags = {
    Name = "ha-dr-db-sg"
  }
}

resource "aws_kms_key" "dr_db" {
  provider = aws.dr

  description             = "Encryption key for DR RDS database"
  deletion_window_in_days = 7

  tags = {
    Name = "ha-dr-db-key"
  }
}

resource "aws_kms_alias" "dr_db" {
  provider = aws.dr

  name          = "alias/ha-dr-db"
  target_key_id = aws_kms_key.dr_db.key_id
}

resource "aws_db_instance" "dr_replica" {
  provider = aws.dr

  identifier = "ha-dr-postgres"

  engine         = "postgres"
  engine_version = "16"
  instance_class = "db.t3.micro"

  allocated_storage     = 20
  max_allocated_storage = 30
  storage_type          = "gp3"
  storage_encrypted     = true
  kms_key_id            = aws_kms_key.dr_db.arn

  db_subnet_group_name   = aws_db_subnet_group.dr.name
  vpc_security_group_ids = [aws_security_group.dr_db.id]

  multi_az            = false
  publicly_accessible = false

  replicate_source_db = aws_db_instance.primary.arn

  auto_minor_version_upgrade = true

  deletion_protection       = var.db_deletion_protection
  skip_final_snapshot       = var.db_skip_final_snapshot
  final_snapshot_identifier = var.db_skip_final_snapshot ? null : "${var.db_final_snapshot_identifier}-dr"

  tags = {
    Name      = "ha-dr-postgres"
    Role      = "replica"
    Project   = "multi-region-ha"
    ManagedBy = "Terraform"
  }

  lifecycle {
    # Ignore this attribute after promotion;
    # otherwise Terraform may replace the database and destroy the promoted data.
    ignore_changes = [replicate_source_db]
  }
}
