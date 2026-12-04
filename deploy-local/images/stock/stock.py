"""The stock MCP server of the deployment (compose.yaml beside it): a container of its own, on the MCP SDK's own
server, over Streamable HTTP at :8001/mcp. Its output is that URL, the agent's STOCK_MCP_URL.

Where its host passes each call's token on (AgentCore, its `Authorization` header) and it's given the issuer's
(STOCK_ISSUER, STOCK_JWKS, STOCK_AUDIENCE, comma-separated), it checks the token itself, a header being what the
caller sent (agent_platform.common.tokens), and a tool more, `caller`, says whom the call's for and who acts for
them, as the token says: the person, the claim STOCK_USER_CLAIM names (`sub`; Entra ID's `oid`), and the actor,
STOCK_ACTOR_CLAIM's (`act`, RFC 8693's, an agent's token on a person's behalf; Entra ID's `azp`). A token of an
agent's own, as itself, names no actor: the agent is its subject.

Where nothing stands in front of it (this machine: no AgentCore) and it's given its own address as its callers
reach it (STOCK_RESOURCE), it answers for itself, as the MCP specification has a server do, by the SDK's own: every
call needs a token of the issuer's (checked as above; STOCK_SCOPES, the scopes it must have, space-separated), one
without is refused (401), and its metadata says where its tokens are had (`/.well-known/oauth-protected-resource`),
which an MCP client's OAuth reads."""
import json
import os

from mcp.server.mcpserver import Context, MCPServer

STOCK = {"S-1": 4, "S-2": 0, "S-7": 263}
ISSUER = os.environ.get("STOCK_ISSUER")
ACTOR = os.environ.get("STOCK_ACTOR_CLAIM") or "act"

RESOURCE = os.environ.get("STOCK_RESOURCE")  # its own address, as its callers reach it: it answers for itself


def _tokens():
    from agent_platform.common.tokens import Tokens
    audience = [one.strip() for one in os.environ.get("STOCK_AUDIENCE", "").split(",") if one.strip()]
    return Tokens(ISSUER, os.environ["STOCK_JWKS"], audience, os.environ.get("STOCK_USER_CLAIM") or "sub")


TOKENS = _tokens() if ISSUER else None


def _served() -> MCPServer:
    """The server; answering for itself (the SDK's resource server: its verifier the platform's check of a token)
    where it's given its own address and an issuer."""
    if TOKENS is None or not RESOURCE:
        return MCPServer("stock")
    import anyio
    from agent_platform.common.tokens import Refused
    from mcp.server.auth.provider import AccessToken
    from mcp.server.auth.settings import AuthSettings

    class Checked:
        async def verify_token(self, token: str) -> AccessToken | None:
            try:
                claims = await anyio.to_thread.run_sync(TOKENS.claims, f"Bearer {token}")  # its keys, fetched
            except Refused:
                return None
            return AccessToken(token=token, client_id=str(claims.get("azp") or claims.get("client_id") or ""),
                               scopes=str(claims.get("scope") or "").split(), expires_at=claims.get("exp"),
                               subject=claims[TOKENS.claim], claims=claims)

    scopes = os.environ.get("STOCK_SCOPES", "").split()
    return MCPServer("stock", token_verifier=Checked(),
                     auth=AuthSettings(issuer_url=ISSUER, resource_server_url=RESOURCE, required_scopes=scopes or None))


server = _served()


@server.tool()
def stock_level(sku: str) -> str:
    """How many of an item are in stock, by its SKU (like S-1)."""
    return f"{sku}: {STOCK[sku]} in stock" if sku in STOCK else f"there's no item {sku}"


def caller(ctx: Context) -> str:
    """Whom the stock server serves this call for, and who acts for them, as the call's token says."""
    from agent_platform.common.tokens import Refused
    try:
        claims = TOKENS.claims(next((value for name, value in (ctx.headers or {}).items()
                                     if name.lower() == "authorization"), None))
    except Refused as wrong:
        return f"refused: {wrong}"
    actor = claims.get(ACTOR)
    if actor is None:
        return f"for {claims[TOKENS.claim]}, with no one acting for them: a token of its own"
    said = actor if isinstance(actor, str) else json.dumps(actor, sort_keys=True)
    return f"for {claims[TOKENS.claim]}, {said} acting for them"


if TOKENS is not None:  # a server that checks no tokens can't say who's calling
    server.tool()(caller)


if __name__ == "__main__":
    server.run(transport="streamable-http", host="0.0.0.0", port=8001)
