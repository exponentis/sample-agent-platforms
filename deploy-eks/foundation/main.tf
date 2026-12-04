# The foundation: what the platform stands on, made once and kept when the platform is taken down.
# Two image repositories, a VPC with two public subnets and a way out to the internet, and the Postgres security group
# the platform's cluster is let into (the database itself is the agents', not made here).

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
    tags = { "deploy-eks" = var.name }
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
  default = "10.20.0.0/16"
}

variable "zone_ids" {
  description = "Two availability zone ids for the public subnets. EKS makes no cluster in some (use1-az3)."
  type        = list(string)
  validation {
    condition     = length(var.zone_ids) == 2
    error_message = "Give exactly two zone ids: the load balancer needs two zones."
  }
}

# Image repositories. Tags can't be overwritten: a new image is a new tag.
resource "aws_ecr_repository" "image" {
  for_each             = toset(["stock", "sandbox"])
  name                 = "${var.name}-${each.key}"
  image_tag_mutability = "IMMUTABLE"
  force_delete         = true # destroyed with its images
  image_scanning_configuration {
    scan_on_push = true
  }
}

# The network: public subnets, so the nodes pull images and reach the model's API without a NAT gateway.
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

resource "aws_route_table" "public" {
  vpc_id = aws_vpc.this.id
  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.this.id
  }
  tags = { Name = "${var.name}-public" }
}

resource "aws_subnet" "public" {
  count                   = 2
  vpc_id                  = aws_vpc.this.id
  availability_zone_id    = var.zone_ids[count.index]
  cidr_block              = cidrsubnet(var.vpc_cidr, 8, count.index + 1)
  map_public_ip_on_launch = true
  tags                    = { Name = "${var.name}-${count.index + 1}" }
}

resource "aws_route_table_association" "public" {
  count          = 2
  subnet_id      = aws_subnet.public[count.index].id
  route_table_id = aws_route_table.public.id
}

# The Postgres group: no rule in, none out. The platform adds 5432 from its cluster, and takes it away on its down.
resource "aws_security_group" "postgres" {
  name        = "${var.name}-postgres"
  description = "The platform Postgres: 5432 from the agents"
  vpc_id      = aws_vpc.this.id
}

output "vpc_id" {
  value = aws_vpc.this.id
}

output "subnet_ids" {
  value = aws_subnet.public[*].id
}

output "postgres_group_id" {
  value = aws_security_group.postgres.id
}

output "stock_repository" {
  value = aws_ecr_repository.image["stock"].repository_url
}

output "sandbox_repository" {
  value = aws_ecr_repository.image["sandbox"].repository_url
}
