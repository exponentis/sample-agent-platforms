"""The stock MCP server (stock.py) on AWS Bedrock AgentCore Runtime: its MCP contract, Streamable HTTP, stateless, on
:8000 at /mcp. AgentCore checks each call's token before it reaches here."""
from stock import server

if __name__ == "__main__":
    server.run(transport="streamable-http", host="0.0.0.0", port=8000, stateless_http=True)
