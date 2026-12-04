# An agent's own pieces on deploy-eks, made as it's hosted (deploy-agents/places/eks.sh runs it): a secret of its own
# for its model's key (the key written by eks.sh, never by Terraform: in no state, nor needed by a later plan); its
# role, given to its own ServiceAccount in the platform's agents namespace by Pod Identity, with one grant per need;
# and its way in, a target group and a rule at /<agent id> on the platform's listener. Its pods are registered in the
# target group by Auto Mode, a TargetGroupBinding eks.sh applies once the target group is made (tagged with the
# cluster's name, so Auto Mode binds it). Every agent's state apart: its deploy folder's
# (deploy-agents/deploy-<agent>-<platform>/out/, by TF_DATA_DIR and the local backend's path).

terraform {
  required_version = ">= 1.11"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.22"
    }
  }
  backend "local" {}
}

provider "aws" {
  region = var.region
  default_tags {
    tags = { "deploy-agents" = "${var.platform}/${var.agent}" }
  }
}

variable "platform" {
  description = "The platform's name (PLATFORM__NAME)."
  type        = string
}

variable "agent" {
  type = string
}

variable "region" {
  type = string
}

variable "cluster" {
  description = "The platform's cluster."
  type        = string
}

variable "namespace" {
  description = "The platform's namespace for agents."
  type        = string
}

variable "vpc_id" {
  type = string
}

variable "listener_arn" {
  description = "The platform's listener, where the agent's rule goes."
  type        = string
}

variable "port" {
  description = "Where the agent's server listens (AGENTS__PORT)."
  type        = number
}

variable "grace" {
  description = "How long a stopping server finishes its calls (LIFECYCLE__GRACE_S): the target's deregistration."
  type        = number
}

variable "grants" {
  description = "Its parts of buckets, <bucket>/<agent id>: read, write, list and delete there, nothing else."
  type        = list(string)
}

locals {
  name = "${var.platform}-${var.agent}"
  parts = [for grant in var.grants : {
    bucket = split("/", grant)[0]
    prefix = join("/", slice(split("/", grant), 1, length(split("/", grant))))
  }]
}

resource "aws_secretsmanager_secret" "model_key" {
  name                    = "${local.name}/model-key"
  description             = "The model key of ${var.agent}, on ${var.platform}"
  recovery_window_in_days = 0 # removed with the agent, at once
}

resource "aws_iam_role" "agent" {
  name = "${local.name}-agent"
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect = "Allow", Action = ["sts:AssumeRole", "sts:TagSession"], Principal = { Service = "pods.eks.amazonaws.com" }
    }]
  })
}

resource "aws_iam_role_policy" "agent" {
  name = "agent"
  role = aws_iam_role.agent.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat([
      { Effect = "Allow", Action = ["xray:PutTraceSegments", "xray:PutTelemetryRecords"], Resource = "*" },
      { Effect = "Allow", Action = "secretsmanager:GetSecretValue", Resource = aws_secretsmanager_secret.model_key.arn },
      ], [for part in local.parts : {
        Effect   = "Allow", Action = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:PutObjectTagging"]
        Resource = "arn:aws:s3:::${part.bucket}/${part.prefix}/*"
        }], [for part in local.parts : {
        Effect    = "Allow", Action = "s3:ListBucket", Resource = "arn:aws:s3:::${part.bucket}"
        Condition = { StringLike = { "s3:prefix" = ["${part.prefix}/*"] } }
    }])
  })
}

# Its own ServiceAccount's role: none of the default ServiceAccount's (the platform's pods'), none of another agent's.
resource "aws_eks_pod_identity_association" "agent" {
  cluster_name    = var.cluster
  namespace       = var.namespace
  service_account = var.agent
  role_arn        = aws_iam_role.agent.arn
}

resource "aws_lb_target_group" "agent" {
  name                 = substr(local.name, 0, 32)
  port                 = var.port
  protocol             = "HTTP"
  target_type          = "ip"
  vpc_id               = var.vpc_id
  deregistration_delay = var.grace
  health_check {
    path    = "/${var.agent}" # the server's health, at any path: 503 while it stops, so no new call is sent
    matcher = "200"
  }
  tags = { "eks:eks-cluster-name" = var.cluster } # Auto Mode binds it, and deletes it with its binding
}

resource "aws_lb_listener_rule" "agent" {
  listener_arn = var.listener_arn
  action {
    type             = "forward"
    target_group_arn = aws_lb_target_group.agent.arn
  }
  condition {
    path_pattern {
      values = ["/${var.agent}", "/${var.agent}/*"]
    }
  }
}

output "secret_arn" {
  value = aws_secretsmanager_secret.model_key.arn
}

output "secret" {
  value = aws_secretsmanager_secret.model_key.name
}

output "role" {
  value = aws_iam_role.agent.name
}

output "target_group_arn" {
  value = aws_lb_target_group.agent.arn
}
