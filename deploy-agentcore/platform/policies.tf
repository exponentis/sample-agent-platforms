# The gateway's Cedar policies: an example, the shop's, to change for your own tools. A tool call is allowed only
# where a policy permits it and none forbids it. A tool is named <target>___<tool>.

resource "aws_bedrockagentcore_policy" "people" {
  name             = "${local.under}_gateway_people"
  policy_engine_id = aws_bedrockagentcore_policy_engine.gateway.policy_engine_id
  definition {
    cedar {
      statement = "permit(principal is AgentCore::OAuthUser, action in [AgentCore::Action::\"stock___stock_level\", AgentCore::Action::\"stock___caller\"], resource == AgentCore::Gateway::\"${aws_bedrockagentcore_gateway.this.gateway_arn}\");"
    }
  }
  depends_on = [aws_bedrockagentcore_gateway_target.stock]
}

# One item's stock withheld from people: the policy engine refuses the call before it reaches stock.
resource "aws_bedrockagentcore_policy" "withheld" {
  name             = "${local.under}_gateway_withheld"
  policy_engine_id = aws_bedrockagentcore_policy_engine.gateway.policy_engine_id
  definition {
    cedar {
      statement = "forbid(principal is AgentCore::OAuthUser, action == AgentCore::Action::\"stock___stock_level\", resource == AgentCore::Gateway::\"${aws_bedrockagentcore_gateway.this.gateway_arn}\") when { context.input.sku == \"S-2\" };"
    }
  }
  depends_on = [aws_bedrockagentcore_gateway_target.stock]
}
