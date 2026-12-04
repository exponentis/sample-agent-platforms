# An agent's own pieces on deploy-agentcore, made as it's hosted (deploy-agents/places/agentcore.sh runs it): a
# secret of its own for its model's key (the key written by agentcore.sh, never by Terraform: in no state, nor needed
# by a later plan); its role, with one grant per need; and its runtime, the platform's identity provider checking each
# caller's token before the agent's own server checks it again. Every agent's state apart: its deploy folder's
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

variable "image" {
  description = "The agent's image, in the platform's registry (PLATFORM__REGISTRY), for arm64."
  type        = string
}

variable "environment" {
  description = "The agent's environment: the platform's settings (agent.env), its model's key named here in place."
  type        = map(string)
}

variable "model_key_settings" {
  description = "The settings naming each agent's own model key (MODELS__<ACCESS>__CREDENTIALS): its secret's ARN."
  type        = list(string)
}

variable "grants" {
  description = "Its parts of buckets, <bucket>/<agent id>: read, write, list and delete there, nothing else."
  type        = list(string)
}

variable "discovery_url" {
  type = string
}

variable "allowed_clients" {
  description = "The clients whose tokens AgentCore lets through (the people's)."
  type        = list(string)
}

data "aws_caller_identity" "current" {}

locals {
  account    = data.aws_caller_identity.current.account_id
  name       = "${var.platform}-${var.agent}"
  under      = replace(local.name, "-", "_") # names AgentCore takes with underscores alone
  repository = split(":", element(split("/", var.image), 1))[0]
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
      Effect    = "Allow", Action = "sts:AssumeRole", Principal = { Service = "bedrock-agentcore.amazonaws.com" }
      Condition = { StringEquals = { "aws:SourceAccount" = local.account } }
    }]
  })
}

resource "aws_iam_role_policy" "agent" {
  name = "agent"
  role = aws_iam_role.agent.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = concat([
      { Effect = "Allow", Action = "ecr:GetAuthorizationToken", Resource = "*" },
      {
        Effect   = "Allow", Action = ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"]
        Resource = "arn:aws:ecr:${var.region}:${local.account}:repository/${local.repository}"
      },
      {
        Effect   = "Allow"
        Action   = ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents", "logs:DescribeLogStreams", "logs:DescribeLogGroups"]
        Resource = "arn:aws:logs:${var.region}:${local.account}:log-group:/aws/bedrock-agentcore/runtimes/*"
      },
      { Effect = "Allow", Action = ["xray:PutTraceSegments", "xray:PutTelemetryRecords", "xray:GetSamplingRules", "xray:GetSamplingTargets"], Resource = "*" },
      { Effect = "Allow", Action = "cloudwatch:PutMetricData", Resource = "*", Condition = { StringEquals = { "cloudwatch:namespace" = "bedrock-agentcore" } } },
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

resource "aws_bedrockagentcore_agent_runtime" "agent" {
  agent_runtime_name = local.under
  description        = "${var.agent}, on ${var.platform}"
  role_arn           = aws_iam_role.agent.arn
  agent_runtime_artifact {
    container_configuration {
      container_uri = var.image
    }
  }
  network_configuration {
    network_mode = "PUBLIC"
  }
  protocol_configuration {
    server_protocol = "HTTP"
  }
  authorizer_configuration {
    custom_jwt_authorizer {
      discovery_url   = var.discovery_url
      allowed_clients = var.allowed_clients
    }
  }
  request_header_configuration {
    request_header_allowlist = ["Authorization"] # the agent's own server checks the token again
  }
  environment_variables = merge(var.environment,
  { for name in var.model_key_settings : name => "aws-secret:${aws_secretsmanager_secret.model_key.arn}" })
  lifecycle_configuration {
    idle_runtime_session_timeout = 60
    max_lifetime                 = 28800
  }
  depends_on = [aws_iam_role_policy.agent]
}

output "runtime_arn" {
  value = aws_bedrockagentcore_agent_runtime.agent.agent_runtime_arn
}

output "url" {
  value = "https://bedrock-agentcore.${var.region}.amazonaws.com/runtimes/${urlencode(aws_bedrockagentcore_agent_runtime.agent.agent_runtime_arn)}/invocations?qualifier=DEFAULT"
}

output "role" {
  value = aws_iam_role.agent.name
}

output "secret" {
  value = aws_secretsmanager_secret.model_key.name
}

output "secret_arn" {
  value = aws_secretsmanager_secret.model_key.arn
}
