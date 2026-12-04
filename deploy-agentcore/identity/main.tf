# The identity provider, Cognito: optional. With IDENTITY=own in deploy.env this stack isn't applied, and your own
# OpenID Connect provider's issuer, keys and audience are given instead.
#
# A user pool on the Essentials plan; a domain with managed login (version 2), which Cognito's token exchange needs;
# a resource server `stock` with one scope, `stock/call`; the agents' client (a secret, the client credentials grant,
# token exchange with an actor) and the people's client (the authorization code flow), each branded. An addition for
# the scripts' checks, as deploy-local's: a test person, pat, and the tests' client signing pat in.

terraform {
  required_version = ">= 1.11"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.22"
    }
    awscc = {
      source  = "hashicorp/awscc"
      version = "~> 1.60"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.7"
    }
  }
}

provider "aws" {
  region = var.region
  default_tags {
    tags = { "deploy-agentcore" = var.name }
  }
}

provider "awscc" {
  region = var.region
}

variable "name" {
  type = string
}

variable "region" {
  type = string
}

variable "callback_urls" {
  description = "Where the people's sign-in returns to: the client's own address."
  type        = list(string)
}

resource "aws_cognito_user_pool" "this" {
  name           = var.name
  user_pool_tier = "ESSENTIALS"
}

resource "random_id" "domain" {
  byte_length = 3
}

resource "aws_cognito_user_pool_domain" "this" {
  domain                = "${var.name}-agents-${random_id.domain.hex}"
  user_pool_id          = aws_cognito_user_pool.this.id
  managed_login_version = 2
}

resource "aws_cognito_resource_server" "stock" {
  identifier   = "stock"
  name         = "stock"
  user_pool_id = aws_cognito_user_pool.this.id
  scope {
    scope_name        = "call"
    scope_description = "Call the stock MCP server"
  }
}

# The agents' client, by AWS's Cloud Control provider: the AWS provider's client doesn't take
# ALLOW_TOKEN_EXCHANGE_DELEGATION (its list of flows predates it, as of 6.75), which Cognito's exchange with an actor needs.
resource "awscc_cognito_user_pool_client" "agents" {
  client_name                           = "${var.name}-agents"
  user_pool_id                          = aws_cognito_user_pool.this.id
  generate_secret                       = true
  allowed_o_auth_flows                  = ["client_credentials"]
  allowed_o_auth_scopes                 = aws_cognito_resource_server.stock.scope_identifiers
  allowed_o_auth_flows_user_pool_client = true
  explicit_auth_flows                   = ["ALLOW_TOKEN_EXCHANGE_DELEGATION", "ALLOW_REFRESH_TOKEN_AUTH"]
}

resource "aws_cognito_user_pool_client" "people" {
  name                                 = "${var.name}-people"
  user_pool_id                         = aws_cognito_user_pool.this.id
  allowed_oauth_flows                  = ["code"]
  allowed_oauth_scopes                 = concat(["openid"], aws_cognito_resource_server.stock.scope_identifiers)
  allowed_oauth_flows_user_pool_client = true
  callback_urls                        = var.callback_urls
  supported_identity_providers         = ["COGNITO"]
  explicit_auth_flows                  = ["ALLOW_USER_SRP_AUTH", "ALLOW_REFRESH_TOKEN_AUTH"]
}

# The tests' client and its people, pat and sam: an addition, for the scripts' checks (an agent's check.sh calls it as
# pat; as sam, it's refused pat's session). They sign in by AWS's admin call alone (ALLOW_ADMIN_USER_PASSWORD_AUTH: an IAM caller allowed
# cognito-idp:AdminInitiateAuth on this pool), never by a password sent to Cognito's public endpoints, nor by its
# managed login: no OAuth flow. Their passwords are made here, kept in this stack's state (yours alone, as the agents'
# client secret is), and never printed.
resource "aws_cognito_user_pool_client" "tests" {
  name                = "${var.name}-tests"
  user_pool_id        = aws_cognito_user_pool.this.id
  explicit_auth_flows = ["ALLOW_ADMIN_USER_PASSWORD_AUTH", "ALLOW_REFRESH_TOKEN_AUTH"]
}

locals {
  tests_people = ["pat", "sam"]
}

resource "random_password" "person" {
  for_each         = toset(local.tests_people)
  length           = 32
  min_upper        = 1
  min_lower        = 1
  min_numeric      = 1
  min_special      = 1
  override_special = "!#%*-_=+"
}

resource "aws_cognito_user" "person" {
  for_each       = toset(local.tests_people)
  user_pool_id   = aws_cognito_user_pool.this.id
  username       = each.key
  password       = random_password.person[each.key].result
  message_action = "SUPPRESS"
}

# pat, made before sam: kept as it is.
moved {
  from = random_password.pat
  to   = random_password.person["pat"]
}

moved {
  from = aws_cognito_user.pat
  to   = aws_cognito_user.person["pat"]
}

resource "aws_cognito_managed_login_branding" "client" {
  for_each                    = { agents = awscc_cognito_user_pool_client.agents.client_id, people = aws_cognito_user_pool_client.people.id }
  user_pool_id                = aws_cognito_user_pool.this.id
  client_id                   = each.value
  use_cognito_provided_values = true
  depends_on                  = [aws_cognito_user_pool_domain.this]
}

locals {
  issuer = "https://${aws_cognito_user_pool.this.endpoint}"
}

output "issuer" {
  value = local.issuer
}

output "jwks" {
  value = "${local.issuer}/.well-known/jwks.json"
}

output "audience" {
  description = "What the stock server takes a token for: the agents' client (Cognito's client_id claim)."
  value       = awscc_cognito_user_pool_client.agents.client_id
}

output "token_endpoint" {
  value = "https://${aws_cognito_user_pool_domain.this.domain}.auth.${var.region}.amazoncognito.com/oauth2/token"
}

output "user_pool_id" {
  value = aws_cognito_user_pool.this.id
}

output "agents_client_id" {
  value = awscc_cognito_user_pool_client.agents.client_id
}

output "agents_client_secret" {
  description = "For the agents, later. Read it with: terraform -chdir=identity output -raw agents_client_secret"
  value       = awscc_cognito_user_pool_client.agents.client_secret
  sensitive   = true
}

output "people_client_id" {
  value = aws_cognito_user_pool_client.people.id
}

output "tests_client_id" {
  description = "The tests' client: pat's and sam's tokens are for it."
  value       = aws_cognito_user_pool_client.tests.id
}

output "tests_passwords" {
  description = "The test people's passwords, by name, for the scripts' checks (bin/lib.sh's person_token)."
  value       = { for name in local.tests_people : name => random_password.person[name].result }
  sensitive   = true
}
