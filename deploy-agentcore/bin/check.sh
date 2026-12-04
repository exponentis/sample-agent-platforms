#!/usr/bin/env bash
# stock called as an agent calls it: a token of the agents' client (the client credentials grant, scope stock/call),
# then stock's tools listed and one called (stock_level S-1: "S-1: 4 in stock"), through AgentCore Runtime. Neither
# the secret nor the token is printed or put on a command line.
#
#   bin/check.sh
# shellcheck source=bin/lib.sh
. "$(dirname "$0")/lib.sh"
need terraform curl
identity_vars
url="$(tf platform output -raw stock_url)"

token_endpoint="$(curl -fsS "${ISSUER%/}/.well-known/openid-configuration" \
  | grep -o '"token_endpoint" *: *"[^"]*"' | sed 's/.*"\([^"]*\)"$/\1/')"
[ -n "$token_endpoint" ] || { echo "The issuer's metadata has no token_endpoint" >&2; exit 1; }

secret="$(agents_secret)"
token="$(printf 'user = "%s:%s"\n' "$AGENTS_CLIENT_ID" "$secret" \
  | curl -fsS -K - -d grant_type=client_credentials -d scope=stock/call "$token_endpoint" \
  | grep -o '"access_token" *: *"[^"]*"' | sed 's/.*"\([^"]*\)"$/\1/')"
unset secret
[ -n "$token" ] || { echo "No token for the agents' client" >&2; exit 1; }

session="check-$(date +%s)-$(od -An -N8 -tx1 /dev/urandom | tr -d ' \n')" # AgentCore asks for 33 characters or more
call() { # one MCP request to stock, its answer printed
  printf 'header = "Authorization: Bearer %s"\n' "$token" \
    | curl -sS -K - -X POST "$url" -H 'Content-Type: application/json' \
        -H 'Accept: application/json, text/event-stream' \
        -H "X-Amzn-Bedrock-AgentCore-Runtime-Session-Id: $session" -d "$1"
}

listed="$(call '{"jsonrpc": "2.0", "id": 1, "method": "tools/list"}')"
if ! grep -q '"stock_level"' <<<"$listed"; then
  echo "stock listed no stock_level; it answered:" >&2
  echo "$listed" | head -c 600 >&2
  echo >&2
  exit 1
fi
echo "Tools listed: $(grep -o '"name" *: *"[a-z_]*"' <<<"$listed" | sed 's/.*"\([a-z_]*\)"$/\1/' | sort -u | tr '\n' ' ')"

called="$(call '{"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "stock_level", "arguments": {"sku": "S-1"}}}')"
if ! grep -q 'S-1: 4 in stock' <<<"$called"; then
  echo "stock_level S-1 didn't answer \"S-1: 4 in stock\"; it answered:" >&2
  echo "$called" | head -c 600 >&2
  echo >&2
  exit 1
fi
echo "stock_level S-1: S-1: 4 in stock"
