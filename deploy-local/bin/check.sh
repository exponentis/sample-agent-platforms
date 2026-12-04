#!/usr/bin/env bash
# stock called as an agent calls it: a token of the agents' client from the identity provider (client credentials,
# scope stock/call), then, inside the platform's network, a call with no token refused, stock_level S-1 called and
# caller asked (bin/mcp_check.py, in stock's container, the token on its stdin); then a session's sandbox made by the
# maker, reached by ssh (its host key checked) and removed (bin/sandbox_check.sh). Neither secret nor token is printed
# or put on a command line.
#
#   bin/check.sh
# shellcheck source=bin/lib.sh
. "$(dirname "$0")/lib.sh"
need docker curl
made || { echo "Not up: no secrets in $KEYS_DIR" >&2; exit 1; }
secrets

token="$(printf 'user = "%s:%s"\n' "$NAME-agents" "$AGENTS_SECRET" \
  | curl -fsS -K - -d grant_type=client_credentials -d scope=stock/call \
      "$ISSUER/protocol/openid-connect/token" \
  | grep -o '"access_token" *: *"[^"]*"' | sed 's/.*"\([^"]*\)"$/\1/')"
[ -n "$token" ] || { echo "No token for the agents' client" >&2; exit 1; }
echo "A token for the agents' client, from $ISSUER"

printf '%s\n' "$token" | compose exec -T stock python -c "$(cat "$ROOT/bin/mcp_check.py")"

docker run --rm --network "${NAME}_sandbox" --env SANDBOX_MAKER_KEY --env "SESSION=s-$(openssl rand -hex 16)" \
  --volume "$KEYS_DIR/sandbox_agents:/key:ro" --volume "$KEYS_DIR/sandbox_host.pub:/host.pub:ro" \
  --volume "$ROOT/bin/sandbox_check.sh:/check.sh:ro" --entrypoint sh "$NAME-sandbox:local" /check.sh
