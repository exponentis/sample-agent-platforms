# The foundation: the stock image's repository, made once and kept when the platform is taken down. AgentCore
# Runtime runs it in AgentCore's own network (public mode), so there's no VPC here.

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

# Tags can't be overwritten: a new image is a new tag.
resource "aws_ecr_repository" "stock" {
  name                 = "${var.name}-stock"
  image_tag_mutability = "IMMUTABLE"
  force_delete         = true # destroyed with its images
  image_scanning_configuration {
    scan_on_push = true
  }
}

output "stock_repository" {
  value = aws_ecr_repository.stock.repository_url
}
