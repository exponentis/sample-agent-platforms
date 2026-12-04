# The platform: an EKS cluster in Auto Mode and what's around it, and the Kubernetes manifests rendered for it
# (written to ../out/k8s, applied by bin/up.sh with kubectl).
#
# AWS runs the nodes (Auto Mode's general-purpose pool), their block storage, their load balancers and Pod Identity's
# agent. Add-ons: metrics-server (what autoscalers measure CPU by) and the EFS CSI driver (claims shared by many
# pods). An EFS file system with a mount target in each subnet. Pod Identity roles: the EFS driver's, KEDA's (reads
# CloudWatch metrics) and the default service account's (sends traces to X-Ray; reads and writes the foundation's
# bucket). A load balancer for callers, in subnets of its own, whose listener answers 404 until an agent adds its
# rule. The agents' namespace: Pod Security's restricted level, and a network policy letting in the load balancer
# alone. 5432 into the
# foundation's Postgres group from the cluster.
# Whoever runs the apply is the cluster's admin.

terraform {
  required_version = ">= 1.11"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.22"
    }
    local = {
      source  = "hashicorp/local"
      version = "~> 2.5"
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
  type = string
}

variable "region" {
  type = string
}

variable "subnet_ids" {
  description = "The foundation's two public subnets."
  type        = list(string)
}

variable "front_subnet_ids" {
  description = "The foundation's subnets for the load balancer alone."
  type        = list(string)
}

variable "front_cidrs" {
  description = "Their addresses."
  type        = list(string)
}

variable "postgres_group_id" {
  description = "The foundation's Postgres security group, let in on 5432 from the cluster."
  type        = string
}

variable "bucket" {
  description = "The foundation's bucket, which the default service account's role reads and writes."
  type        = string
}

variable "stock_image" {
  type = string
}

variable "sandbox_image" {
  type = string
}

variable "collector_image" {
  description = "The traces collector: AWS's distribution of the OpenTelemetry Collector."
  type        = string
  default     = "public.ecr.aws/aws-observability/aws-otel-collector:v0.51.0"
}

variable "issuer" {
  description = "The identity provider's issuer, whose tokens the stock server checks."
  type        = string
}

variable "jwks" {
  description = "The issuer's keys (its jwks_uri)."
  type        = string
}

variable "audience" {
  description = "What a token must be for: its aud, or Cognito's client_id (comma-separated for several)."
  type        = string
}

locals {
  prefix        = "${var.name}-eks"
  cluster_group = aws_eks_cluster.this.vpc_config[0].cluster_security_group_id
  pod_trust = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = ["sts:AssumeRole", "sts:TagSession"], Principal = { Service = "pods.eks.amazonaws.com" } }]
  })
}

data "aws_caller_identity" "me" {}

data "aws_iam_session_context" "me" {
  arn = data.aws_caller_identity.me.arn
}

# Roles

resource "aws_iam_role" "cluster" {
  name = "${local.prefix}-cluster"
  assume_role_policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = ["sts:AssumeRole", "sts:TagSession"], Principal = { Service = "eks.amazonaws.com" } }]
  })
}

resource "aws_iam_role" "node" {
  name = "${local.prefix}-node"
  assume_role_policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = ["sts:AssumeRole"], Principal = { Service = "ec2.amazonaws.com" } }]
  })
}

resource "aws_iam_role" "pod" {
  for_each           = toset(["efs", "keda", "pods"])
  name               = "${local.prefix}-${each.key}"
  assume_role_policy = local.pod_trust
}

resource "aws_iam_role_policy_attachment" "cluster" {
  for_each   = toset(["AmazonEKSClusterPolicy", "AmazonEKSComputePolicy", "AmazonEKSBlockStoragePolicy", "AmazonEKSLoadBalancingPolicy", "AmazonEKSNetworkingPolicy"])
  role       = aws_iam_role.cluster.name
  policy_arn = "arn:aws:iam::aws:policy/${each.key}"
}

resource "aws_iam_role_policy_attachment" "node" {
  for_each   = toset(["AmazonEKSWorkerNodeMinimalPolicy", "AmazonEC2ContainerRegistryPullOnly"])
  role       = aws_iam_role.node.name
  policy_arn = "arn:aws:iam::aws:policy/${each.key}"
}

resource "aws_iam_role_policy_attachment" "efs" {
  role       = aws_iam_role.pod["efs"].name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AmazonEFSCSIDriverPolicy"
}

resource "aws_iam_role_policy" "keda" {
  name = "keda"
  role = aws_iam_role.pod["keda"].id
  policy = jsonencode({
    Version   = "2012-10-17"
    Statement = [{ Effect = "Allow", Action = "cloudwatch:GetMetricData", Resource = "*" }]
  })
}

resource "aws_iam_role_policy" "pods" {
  name = "pods"
  role = aws_iam_role.pod["pods"].id
  policy = jsonencode({
    Version = "2012-10-17"
    Statement = [
      { Effect = "Allow", Resource = "*", Action = ["xray:PutTraceSegments", "xray:PutTelemetryRecords"] },
      { Effect = "Allow", Resource = "arn:aws:s3:::${var.bucket}/*", Action = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"] },
      { Effect = "Allow", Resource = "arn:aws:s3:::${var.bucket}", Action = "s3:ListBucket" },
    ]
  })
}

# The cluster

resource "aws_eks_cluster" "this" {
  name                          = local.prefix
  role_arn                      = aws_iam_role.cluster.arn
  bootstrap_self_managed_addons = false
  access_config {
    authentication_mode = "API"
  }
  compute_config {
    enabled       = true
    node_pools    = ["general-purpose"]
    node_role_arn = aws_iam_role.node.arn
  }
  kubernetes_network_config {
    elastic_load_balancing {
      enabled = true
    }
  }
  storage_config {
    block_storage {
      enabled = true
    }
  }
  vpc_config {
    subnet_ids              = var.subnet_ids
    endpoint_private_access = true
    endpoint_public_access  = true
  }
  depends_on = [aws_iam_role_policy_attachment.cluster, aws_iam_role_policy_attachment.node]
}

resource "aws_eks_access_entry" "admin" {
  cluster_name  = aws_eks_cluster.this.name
  principal_arn = data.aws_iam_session_context.me.issuer_arn
}

resource "aws_eks_access_policy_association" "admin" {
  cluster_name  = aws_eks_cluster.this.name
  principal_arn = aws_eks_access_entry.admin.principal_arn
  policy_arn    = "arn:aws:eks::aws:cluster-access-policy/AmazonEKSClusterAdminPolicy"
  access_scope {
    type = "cluster"
  }
}

resource "aws_eks_pod_identity_association" "efs" {
  cluster_name    = aws_eks_cluster.this.name
  namespace       = "kube-system"
  service_account = "efs-csi-controller-sa"
  role_arn        = aws_iam_role.pod["efs"].arn
}

resource "aws_eks_pod_identity_association" "keda" {
  cluster_name    = aws_eks_cluster.this.name
  namespace       = "keda"
  service_account = "keda-operator"
  role_arn        = aws_iam_role.pod["keda"].arn
}

resource "aws_eks_pod_identity_association" "pods" {
  cluster_name    = aws_eks_cluster.this.name
  namespace       = "default"
  service_account = "default"
  role_arn        = aws_iam_role.pod["pods"].arn
}

resource "aws_eks_addon" "metrics" {
  cluster_name = aws_eks_cluster.this.name
  addon_name   = "metrics-server"
}

resource "aws_eks_addon" "efs" {
  cluster_name = aws_eks_cluster.this.name
  addon_name   = "aws-efs-csi-driver"
  depends_on   = [aws_iam_role_policy_attachment.efs, aws_eks_pod_identity_association.efs]
}

# Shared storage: claims for many pods, each an access point of this file system

resource "aws_efs_file_system" "shared" {
  creation_token = "${local.prefix}-shared"
  encrypted      = true
  tags           = { Name = "${local.prefix}-shared" }
}

resource "aws_efs_mount_target" "shared" {
  for_each        = toset(var.subnet_ids)
  subnet_id       = each.value
  file_system_id  = aws_efs_file_system.shared.id
  security_groups = [local.cluster_group]
}

# Postgres from the cluster

resource "aws_vpc_security_group_ingress_rule" "postgres" {
  security_group_id            = var.postgres_group_id
  ip_protocol                  = "tcp"
  from_port                    = 5432
  to_port                      = 5432
  referenced_security_group_id = local.cluster_group
  description                  = "Postgres from ${local.prefix}"
}

# The way in: a load balancer whose listener answers 404 until an agent adds its rule

resource "aws_security_group" "front" {
  name   = "${local.prefix}-front"
  vpc_id = aws_eks_cluster.this.vpc_config[0].vpc_id
}

resource "aws_vpc_security_group_ingress_rule" "port_80" {
  security_group_id = aws_security_group.front.id
  ip_protocol       = "tcp"
  from_port         = 80
  to_port           = 80
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_vpc_security_group_egress_rule" "front" {
  security_group_id            = aws_security_group.front.id
  ip_protocol                  = "-1"
  referenced_security_group_id = local.cluster_group
}

resource "aws_vpc_security_group_ingress_rule" "from_front" {
  security_group_id            = local.cluster_group
  ip_protocol                  = "-1"
  referenced_security_group_id = aws_security_group.front.id
}

resource "aws_lb" "this" {
  name               = local.prefix
  internal           = false
  load_balancer_type = "application"
  security_groups    = [aws_security_group.front.id]
  subnets            = var.front_subnet_ids # its own: the agents' network policy lets in these alone
  idle_timeout       = 300
}

resource "aws_lb_listener" "http" {
  load_balancer_arn = aws_lb.this.arn
  port              = 80
  protocol          = "HTTP"
  default_action {
    type = "fixed-response"
    fixed_response {
      content_type = "text/plain"
      message_body = "nothing's published here"
      status_code  = "404"
    }
  }
}

# The Kubernetes manifests, rendered for this cluster

locals {
  agents = "agents" # the agents' namespace
  manifests = {
    "storage.yaml"        = templatefile("${path.module}/../k8s/storage.yaml.tftpl", { file_system = aws_efs_file_system.shared.id })
    "network-policy.yaml" = file("${path.module}/../k8s/network-policy.yaml")
    "sessions.yaml"       = templatefile("${path.module}/../k8s/sessions.yaml.tftpl", { prefix = local.prefix, sandbox_image = var.sandbox_image, agents = local.agents })
    "agents.yaml"         = templatefile("${path.module}/../k8s/agents.yaml.tftpl", { prefix = local.prefix, agents = local.agents, port = 8080, front_cidrs = var.front_cidrs })
    "services.yaml" = templatefile("${path.module}/../k8s/services.yaml.tftpl", {
      prefix = local.prefix, region = var.region, stock_image = var.stock_image, collector_image = var.collector_image,
      issuer = trimsuffix(var.issuer, "/"), jwks = var.jwks, audience = var.audience
    })
  }
}

resource "local_file" "manifest" {
  for_each        = local.manifests
  filename        = "${path.module}/../out/k8s/${each.key}"
  content         = each.value
  file_permission = "0644"
}

output "cluster" {
  value = aws_eks_cluster.this.name
}

output "cluster_security_group_id" {
  value = local.cluster_group
}

output "way_in" {
  description = "The address callers use."
  value       = "http://${aws_lb.this.dns_name}"
}

output "listener_arn" {
  description = "Where an agent adds its rule."
  value       = aws_lb_listener.http.arn
}

output "agents_namespace" {
  description = "Where agents run: its network policy lets in the load balancer alone."
  value       = local.agents
}

output "file_system" {
  value = aws_efs_file_system.shared.id
}

output "addresses" {
  description = "What the agents are given: the platform's services, by their names in the cluster."
  value = {
    STOCK_MCP_URL               = "http://stock.default.svc:8001/mcp"
    OTEL_EXPORTER_OTLP_ENDPOINT = "http://traces.default.svc:4317"
  }
}
