# The platform on Amazon Bedrock AgentCore: the stock MCP server as an AgentCore Runtime, and an AgentCore Gateway in
# front of it for people's calls.
#
# - stock: a runtime of the MCP protocol, in AgentCore's public network. AgentCore checks each call's token (the
#   agents' client, with the scope stock/call) and passes its Authorization header on; the server checks it again.
#   Idle 60 seconds, a session 8 hours at most.
# - The gateway: MCP, its callers' tokens checked (the people's client), every tool call decided by its policy engine
#   (ENFORCE: Cedar policies, policies.tf). It calls stock on the person's behalf: the person's token exchanged
#   (RFC 8693) by AgentCore Identity's token vault, through a credential provider holding the agents' client.
# - The way out of the foundation's private subnets: a NAT gateway (one, in the public subnet) and the route to it.
#   An agent's runtime in the VPC, there to reach Postgres, has no internet without it (the model's API, the identity
#   provider, AWS's services). Billed by the hour, so it's here and not in the foundation: down takes it away.
# - Two roles: the runtime's (pull its image, write its logs, traces and metrics) and the gateway's (its workload
#   identity's tokens, the credential provider and its secret, the policy engine).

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
  type = string
}

variable "region" {
  type = string
}

variable "stock_image" {
  type = string
}

variable "public_subnet_id" {
  description = "The foundation's public subnet, where the NAT gateway goes."
  type        = string
}

variable "private_route_table_id" {
  description = "The foundation's private subnets' route table, given its way out here."
  type        = string
}

variable "issuer" {
  description = "The identity provider's issuer."
  type        = string
}

variable "jwks" {
  description = "The issuer's keys (its jwks_uri), for the stock server's own check."
  type        = string
}

variable "agents_client_id" {
  description = "The agents' client: what stock takes a token from, and what the credential provider signs in as."
  type        = string
}

variable "people_client_id" {
  description = "The people's client: what the gateway takes a token from."
  type        = string
}

variable "stock_client_id" {
  description = "The agents' client id, written to the credential provider: never kept in Terraform's state."
  type        = string
  sensitive   = true
  ephemeral   = true
}

variable "stock_client_secret" {
  description = "The agents' client secret, written to the credential provider: never kept in Terraform's state."
  type        = string
  sensitive   = true
  ephemeral   = true
}

variable "client_credentials_version" {
  description = "Raise it by one to write a new client id or secret to the credential provider."
  type        = number
  default     = 1
}

data "aws_caller_identity" "current" {}

locals {
  account   = data.aws_caller_identity.current.account_id
  issuer    = trimsuffix(var.issuer, "/")
  discovery = "${local.issuer}/.well-known/openid-configuration"
  under     = replace(var.name, "-", "_") # names AgentCore takes with underscores alone
  gateway   = "${var.name}-gateway"
  identity  = "arn:aws:bedrock-agentcore:${var.region}:${local.account}:workload-identity-directory/default"
}

# Roles

resource "aws_iam_role" "runtime" {
  name = "${var.name}-runtime"
  assume_role_policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = "sts:AssumeRole", Principal = { Service = "bedrock-agentcore.amazonaws.com" } }]
  })
}

resource "aws_iam_role_policy" "runtime" {
  name = "runtime"
  role = aws_iam_role.runtime.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Effect = "Allow", Action = ["ecr:GetAuthorizationToken", "ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"], Resource = "*" },
      {
        Effect   = "Allow"
        Action   = ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents", "logs:DescribeLogStreams", "logs:DescribeLogGroups", "logs:PutResourcePolicy"]
        Resource = "arn:aws:logs:*:*:log-group:/aws/bedrock-agentcore/runtimes/*"
      },
      { Effect = "Allow", Action = ["xray:PutTraceSegments", "xray:PutTelemetryRecords", "xray:GetSamplingRules", "xray:GetSamplingTargets"], Resource = "*" },
      { Effect = "Allow", Action = "cloudwatch:PutMetricData", Resource = "*", Condition = { StringEquals = { "cloudwatch:namespace" = "bedrock-agentcore" } } },
    ]
  })
}

resource "aws_iam_role" "gateway" {
  name = local.gateway
  assume_role_policy = jsonencode({
    Version = "2012-10-17"
    Statement = [{
      Effect    = "Allow", Action = "sts:AssumeRole", Principal = { Service = "bedrock-agentcore.amazonaws.com" },
      Condition = { StringEquals = { "aws:SourceAccount" = local.account } }
    }]
  })
}

resource "aws_iam_role_policy" "gateway" {
  name = "gateway"
  role = aws_iam_role.gateway.id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      {
        Effect   = "Allow"
        Action   = ["bedrock-agentcore:GetWorkloadAccessToken", "bedrock-agentcore:GetWorkloadAccessTokenForJWT", "bedrock-agentcore:GetWorkloadAccessTokenForUserId"]
        Resource = [local.identity, "${local.identity}/workload-identity/${local.gateway}-*"]
      },
      {
        Effect = "Allow"
        Action = "bedrock-agentcore:GetResourceOauth2Token"
        Resource = [
          "arn:aws:bedrock-agentcore:${var.region}:${local.account}:token-vault/default", local.identity,
          "${local.identity}/workload-identity/${local.gateway}-*",
          aws_bedrockagentcore_oauth2_credential_provider.stock.credential_provider_arn,
        ]
      },
      { Effect = "Allow", Action = "secretsmanager:GetSecretValue", Resource = [aws_bedrockagentcore_oauth2_credential_provider.stock.client_secret_arn[0].secret_arn] },
      { Effect = "Allow", Action = "bedrock-agentcore:GetPolicyEngine", Resource = aws_bedrockagentcore_policy_engine.gateway.policy_engine_arn },
      {
        Effect   = "Allow"
        Action   = ["bedrock-agentcore:AuthorizeAction", "bedrock-agentcore:PartiallyAuthorizeActions"]
        Resource = [aws_bedrockagentcore_policy_engine.gateway.policy_engine_arn, "arn:aws:bedrock-agentcore:${var.region}:${local.account}:gateway/${local.gateway}-*"]
      },
    ]
  })
}

# The way out for the runtimes in the VPC

resource "aws_eip" "nat" {
  domain = "vpc"
  tags   = { Name = "${var.name}-nat" }
}

resource "aws_nat_gateway" "this" {
  subnet_id     = var.public_subnet_id
  allocation_id = aws_eip.nat.id
  tags          = { Name = "${var.name}-nat" }
}

resource "aws_route" "out" {
  route_table_id         = var.private_route_table_id
  destination_cidr_block = "0.0.0.0/0"
  nat_gateway_id         = aws_nat_gateway.this.id
}

# The credential provider: the agents' client in AgentCore Identity's token vault, exchanging a person's token

resource "aws_bedrockagentcore_oauth2_credential_provider" "stock" {
  name                       = "${local.under}_stock_token"
  credential_provider_vendor = "CustomOauth2"
  oauth2_provider_config {
    custom_oauth2_provider_config {
      oauth_discovery {
        discovery_url = local.discovery
      }
      client_id_wo                  = var.stock_client_id
      client_secret_wo              = var.stock_client_secret
      client_credentials_wo_version = var.client_credentials_version
      on_behalf_of_token_exchange_config {
        grant_type = "TOKEN_EXCHANGE"
        token_exchange_grant_type_config {
          actor_token_content = "M2M"
          actor_token_scopes  = ["stock/call"]
        }
      }
    }
  }
}

# stock

resource "aws_bedrockagentcore_agent_runtime" "stock" {
  agent_runtime_name = "${local.under}_stock"
  description        = "stock, of ${var.name}"
  role_arn           = aws_iam_role.runtime.arn
  agent_runtime_artifact {
    container_configuration {
      container_uri = var.stock_image
    }
  }
  network_configuration {
    network_mode = "PUBLIC"
  }
  protocol_configuration {
    server_protocol = "MCP"
  }
  authorizer_configuration {
    custom_jwt_authorizer {
      discovery_url   = local.discovery
      allowed_clients = [var.agents_client_id]
      allowed_scopes  = ["stock/call"]
    }
  }
  request_header_configuration {
    request_header_allowlist = ["Authorization"]
  }
  environment_variables = {
    STOCK_ISSUER   = local.issuer
    STOCK_JWKS     = var.jwks
    STOCK_AUDIENCE = var.agents_client_id
  }
  lifecycle_configuration {
    idle_runtime_session_timeout = 60
    max_lifetime                 = 28800
  }
  depends_on = [aws_iam_role_policy.runtime, aws_bedrockagentcore_oauth2_credential_provider.stock]
}

locals {
  stock_url = "https://bedrock-agentcore.${var.region}.amazonaws.com/runtimes/${urlencode(aws_bedrockagentcore_agent_runtime.stock.agent_runtime_arn)}/invocations?qualifier=DEFAULT"
}

# The gateway

resource "aws_bedrockagentcore_policy_engine" "gateway" {
  name        = "${local.under}_gateway"
  description = "The gateway's policies, of ${var.name}"
}

resource "aws_bedrockagentcore_gateway" "this" {
  name            = local.gateway
  description     = "The gateway, of ${var.name}"
  role_arn        = aws_iam_role.gateway.arn
  protocol_type   = "MCP"
  authorizer_type = "CUSTOM_JWT"
  authorizer_configuration {
    custom_jwt_authorizer {
      discovery_url   = local.discovery
      allowed_clients = [var.people_client_id]
    }
  }
  policy_engine_configuration {
    arn  = aws_bedrockagentcore_policy_engine.gateway.policy_engine_arn
    mode = "ENFORCE"
  }
  depends_on = [aws_iam_role_policy.gateway]
}

resource "aws_bedrockagentcore_gateway_target" "stock" {
  name               = "stock"
  gateway_identifier = aws_bedrockagentcore_gateway.this.gateway_id
  target_configuration {
    mcp {
      mcp_server {
        endpoint     = local.stock_url
        listing_mode = "DEFAULT"
      }
    }
  }
  credential_provider_configuration {
    oauth {
      provider_arn      = aws_bedrockagentcore_oauth2_credential_provider.stock.credential_provider_arn
      scopes            = ["stock/call"]
      grant_type        = "TOKEN_EXCHANGE"
      custom_parameters = { subject_token_type = "urn:ietf:params:oauth:token-type:access_token" }
    }
  }
  depends_on = [aws_bedrockagentcore_oauth2_credential_provider.stock, aws_bedrockagentcore_agent_runtime.stock]
}

output "stock_runtime_arn" {
  value = aws_bedrockagentcore_agent_runtime.stock.agent_runtime_arn
}

output "stock_url" {
  description = "Where an agent calls stock (STOCK_MCP_URL), with a token of the agents' client."
  value       = local.stock_url
}

output "gateway_url" {
  description = "Where a person's call goes, with their token."
  value       = aws_bedrockagentcore_gateway.this.gateway_url
}

output "credential_provider" {
  description = "The agents' client in the token vault, by name (an agent's own credential provider may be another)."
  value       = aws_bedrockagentcore_oauth2_credential_provider.stock.name
}
