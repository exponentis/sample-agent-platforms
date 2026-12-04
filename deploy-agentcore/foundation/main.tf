# The foundation: what the platform stands on, made once and kept when the platform is taken down.
# Two image repositories (stock, the agents); the agents' S3 bucket and its expiry rules; and the platform's Postgres
# with the network it needs: a VPC, an Aurora PostgreSQL Serverless v2 cluster in two private subnets, and the
# security group of the agents' runtimes that reach it (AgentCore's VPC mode). stock itself stays in AgentCore's own
# network (public mode). The private subnets have no route to the internet here: the platform's NAT gateway gives
# them one while it's up.

terraform {
  required_version = ">= 1.11"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.22"
    }
  }
}

provider "aws" {
  region = var.region
  default_tags {
    tags = { "deploy-agentcore" = var.name }
  }
}

variable "name" {
  description = "The prefix of every name made here."
  type        = string
}

variable "region" {
  type = string
}

variable "vpc_cidr" {
  type    = string
  default = "10.30.0.0/16"
}

variable "zone_ids" {
  description = "Two availability zone ids AgentCore Runtime takes in VPC mode (us-east-1: use1-az1, use1-az2, use1-az4)."
  type        = list(string)
  validation {
    condition     = length(var.zone_ids) == 2
    error_message = "Give exactly two zone ids: the database's subnet group needs two zones."
  }
}

variable "postgres_version" {
  description = "Aurora PostgreSQL's version: one that pauses at 0 ACU (17.11 ran on 2026-11-24)."
  type        = string
  default     = "17.11"
}

variable "expires_days" {
  description = "The days an object tagged expires=<days> is kept: a file given a person (1), a session's events (30)."
  type        = list(number)
  default     = [1, 30]
}

data "aws_caller_identity" "me" {}

locals {
  under = replace(var.name, "-", "_") # names Postgres takes with underscores alone
}

# Tags can't be overwritten: a new image is a new tag.
resource "aws_ecr_repository" "stock" {
  name                 = "${var.name}-stock"
  image_tag_mutability = "IMMUTABLE"
  force_delete         = true # destroyed with its images
  image_scanning_configuration {
    scan_on_push = true
  }
}

# The agents' images, all in one: ECR grants by repository, and an image holds no secret.
resource "aws_ecr_repository" "agents" {
  name                 = "${var.name}-agents"
  image_tag_mutability = "IMMUTABLE"
  force_delete         = true # destroyed with its images
  image_scanning_configuration {
    scan_on_push = true
  }
}

# The agents' bucket: nothing of it public, encrypted by S3. Its name ends in the account's id: bucket names are
# shared by all of AWS. An agent's runtime reaches it by its own role.
resource "aws_s3_bucket" "agents" {
  bucket        = "${var.name}-agents-${data.aws_caller_identity.me.account_id}"
  force_destroy = true # destroyed with what's in it
}

resource "aws_s3_bucket_public_access_block" "agents" {
  bucket                  = aws_s3_bucket.agents.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

# What expires in the bucket: an object tagged `expires=<days>`, after that many days, for each of the days offered
# (platform.env's OBJECTS__EXPIRES). Agents tag what's short-lived (a session's events, a file given a person);
# their parts of the bucket begin with their ids, so the rules go by tag, not by prefix.
resource "aws_s3_bucket_lifecycle_configuration" "agents" {
  bucket = aws_s3_bucket.agents.id
  dynamic "rule" {
    for_each = toset(var.expires_days)
    content {
      id     = "expires-${rule.value}"
      status = "Enabled"
      filter {
        tag {
          key   = "expires"
          value = tostring(rule.value)
        }
      }
      expiration {
        days = rule.value
      }
    }
  }
}

# The network: one public subnet, where the platform's NAT gateway goes, and two private ones, the database's and
# the runtimes'.
resource "aws_vpc" "this" {
  cidr_block           = var.vpc_cidr
  enable_dns_support   = true
  enable_dns_hostnames = true
  tags                 = { Name = var.name }
}

resource "aws_internet_gateway" "this" {
  vpc_id = aws_vpc.this.id
  tags   = { Name = var.name }
}

resource "aws_subnet" "public" {
  vpc_id               = aws_vpc.this.id
  availability_zone_id = var.zone_ids[0]
  cidr_block           = cidrsubnet(var.vpc_cidr, 8, 1)
  tags                 = { Name = "${var.name}-public" }
}

resource "aws_route_table" "public" {
  vpc_id = aws_vpc.this.id
  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.this.id
  }
  tags = { Name = "${var.name}-public" }
}

resource "aws_route_table_association" "public" {
  subnet_id      = aws_subnet.public.id
  route_table_id = aws_route_table.public.id
}

resource "aws_subnet" "private" {
  count                = 2
  vpc_id               = aws_vpc.this.id
  availability_zone_id = var.zone_ids[count.index]
  cidr_block           = cidrsubnet(var.vpc_cidr, 8, count.index + 11)
  tags                 = { Name = "${var.name}-private-${count.index + 1}" }
}

# The private subnets' routes: the VPC's own and S3's alone. The platform adds the way out, through its NAT gateway.
resource "aws_route_table" "private" {
  vpc_id = aws_vpc.this.id
  tags   = { Name = "${var.name}-private" }
}

resource "aws_route_table_association" "private" {
  count          = 2
  subnet_id      = aws_subnet.private[count.index].id
  route_table_id = aws_route_table.private.id
}

# S3's gateway endpoint (free): the bucket's calls from the runtimes stay off the NAT gateway.
resource "aws_vpc_endpoint" "s3" {
  vpc_id            = aws_vpc.this.id
  vpc_endpoint_type = "Gateway"
  service_name      = "com.amazonaws.${var.region}.s3"
  route_table_ids   = [aws_route_table.private.id]
  tags              = { Name = "${var.name}-s3" }
}

# The runtimes' group: nothing in, anything out. An agent's runtime that reaches Postgres is given it.
resource "aws_security_group" "runtimes" {
  name        = "${var.name}-agentcore"
  description = "AgentCore runtimes in the VPC: nothing in"
  vpc_id      = aws_vpc.this.id
}

resource "aws_vpc_security_group_egress_rule" "runtimes" {
  security_group_id = aws_security_group.runtimes.id
  ip_protocol       = "-1"
  cidr_ipv4         = "0.0.0.0/0"
}

# The Postgres group: 5432 from the runtimes' group alone, nothing out (the database reaches nothing).
resource "aws_security_group" "postgres" {
  name        = "${var.name}-postgres"
  description = "The platform Postgres: 5432 from the agents"
  vpc_id      = aws_vpc.this.id
}

resource "aws_vpc_security_group_ingress_rule" "postgres" {
  security_group_id            = aws_security_group.postgres.id
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
  referenced_security_group_id = aws_security_group.runtimes.id
  description                  = "Postgres from the agents runtimes"
}

# Postgres: one cluster, each agent a database and a role of its own in it. Paused (0 ACU, storage alone billed)
# after 5 minutes with no connection open; a connection wakes it, in some 15 seconds. Its admin's password is RDS's
# own, in Secrets Manager, never in Terraform's state. The Data API is on: how a machine outside the VPC makes an
# agent's database and role, as the admin. TLS is required of every connection.
resource "aws_db_subnet_group" "postgres" {
  name        = "${var.name}-postgres"
  description = "The platform Postgres: private"
  subnet_ids  = aws_subnet.private[*].id
}

resource "aws_rds_cluster_parameter_group" "postgres" {
  name        = "${var.name}-postgres"
  family      = "aurora-postgresql${split(".", var.postgres_version)[0]}"
  description = "The platform Postgres: TLS required"
  parameter {
    name  = "rds.force_ssl"
    value = "1"
  }
}

resource "aws_rds_cluster" "postgres" {
  cluster_identifier              = "${var.name}-postgres"
  engine                          = "aurora-postgresql"
  engine_mode                     = "provisioned"
  engine_version                  = var.postgres_version
  master_username                 = "${local.under}_admin"
  manage_master_user_password     = true
  storage_encrypted               = true
  enable_http_endpoint            = true
  db_subnet_group_name            = aws_db_subnet_group.postgres.name
  vpc_security_group_ids          = [aws_security_group.postgres.id]
  db_cluster_parameter_group_name = aws_rds_cluster_parameter_group.postgres.name
  backup_retention_period         = 1
  skip_final_snapshot             = true # destroyed with its databases, no snapshot kept
  serverlessv2_scaling_configuration {
    min_capacity             = 0
    max_capacity             = 2
    seconds_until_auto_pause = 300
  }
}

resource "aws_rds_cluster_instance" "postgres" {
  identifier          = "${var.name}-postgres-1"
  cluster_identifier  = aws_rds_cluster.postgres.id
  engine              = aws_rds_cluster.postgres.engine
  instance_class      = "db.serverless"
  publicly_accessible = false
}

output "bucket" {
  description = "The agents' bucket (s3://<bucket>/...)."
  value       = aws_s3_bucket.agents.bucket
}

output "database_cluster" {
  description = "The Postgres cluster's ARN, for the Data API."
  value       = aws_rds_cluster.postgres.arn
}

output "database_secret" {
  description = "The ARN of the admin's secret in Secrets Manager (RDS's own, rotated by it)."
  value       = aws_rds_cluster.postgres.master_user_secret[0].secret_arn
}

output "database_host" {
  description = "Where a runtime in the VPC connects, on 5432, with sslmode=require."
  value       = aws_rds_cluster.postgres.endpoint
}

output "private_subnet_ids" {
  description = "The subnets of an agent's runtime that reaches Postgres (VPC mode)."
  value       = aws_subnet.private[*].id
}

output "runtimes_group_id" {
  description = "The security group of an agent's runtime that reaches Postgres (VPC mode)."
  value       = aws_security_group.runtimes.id
}

output "public_subnet_id" {
  value = aws_subnet.public.id
}

output "private_route_table_id" {
  value = aws_route_table.private.id
}

output "stock_repository" {
  value = aws_ecr_repository.stock.repository_url
}

output "agents_repository" {
  description = "The agents' images, one repository: an agent's image is tagged <agent id>-<version>."
  value       = aws_ecr_repository.agents.repository_url
}

output "expires_days" {
  value = var.expires_days
}
