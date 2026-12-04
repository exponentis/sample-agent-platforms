#!/usr/bin/env bash
# shellcheck disable=SC2016  # the sed scripts' $ is sed's (the last line), not the shell's
# bin/platform_check.py tested: each case a wrong change to the platform's settings, each to be refused, saying why.
# Run with the platform up (bin/up.sh); the changed settings go to the checker on its stdin, written nowhere. Exits
# 1 if any case isn't refused as it should be. A store's bucket not made isn't the checker's: an anonymous call is
# refused alike whether it's there or not; bin/check.sh asks SeaweedFS's shell.
#
#   bin/platform_check_test.sh
# shellcheck source=bin/lib.sh
. "$(dirname "$0")/lib.sh"
need docker curl
made || { echo "Not up: no secrets in $KEYS_DIR" >&2; exit 1; }
[ -f "$SETTINGS" ] || { echo "No settings: $SETTINGS is written by bin/up.sh" >&2; exit 1; }
secrets
person="$(printf 'data = "password=%s"\n' "$USER_PASSWORD" \
  | curl -fsS -K - -d grant_type=password -d "client_id=$NAME-tests" -d username=pat \
      "$ISSUER/protocol/openid-connect/token" \
  | grep -o '"access_token" *: *"[^"]*"' | sed 's/.*"\([^"]*\)"$/\1/')"
[ -n "$person" ] || { echo "No token for pat from the tests' client" >&2; exit 1; }
failed=0

# A case: its name, the sed script changing the settings, and what the refusal must say.
case_() {
  local said
  if said="$( { printf '%s\n' "$person"; sed -E "$2" "$SETTINGS"; } \
      | docker run --rm -i --network "$(setting PLATFORM__NETWORK)" \
          --volume "$ROOT/bin/platform_check.py:/check.py:ro" --entrypoint python "$NAME-stock:local" \
          -I /check.py 2>&1)"; then
    echo "NOT REFUSED: $1"; failed=1
  elif grep -qF -- "$3" <<<"$said"; then
    echo "refused: $1"
  else
    printf 'REFUSED OTHERWISE: %s, not saying "%s":\n%s\n' "$1" "$3" "$said"; failed=1
  fi
}

case_ "a setting no one knows" '$a\
COLOR__MAIN=blue' "COLOR__MAIN: not a setting of the contract's"
case_ "a value to expand" 's#^IDENTITY__JWKS=.*/realms/[^/]*(/.*)#IDENTITY__JWKS=${IDENTITY__ISSUER}\1#' \
  "IDENTITY__JWKS: values are literal"
case_ "no issuer" '/^IDENTITY__ISSUER=/d' "IDENTITY__ISSUER isn't set"
case_ "a way in of no kind" 's/^INGRESS__KIND=.*/INGRESS__KIND=door/' "INGRESS__KIND is port, path or runtime"
case_ "a port that isn't a number" 's/^AGENTS__PORT=.*/AGENTS__PORT=http/' "AGENTS__PORT is a number"
case_ "credentials neither keys nor role" 's/^OBJECTS__CREDENTIALS=.*/OBJECTS__CREDENTIALS=password/' \
  "OBJECTS__CREDENTIALS is keys or role"
case_ "a store the contract doesn't name" 's/^STORES__SESSIONS__S3=/STORES__SESSIONS__URI=/' \
  "STORES__SESSIONS__URI: a store is"
case_ "an S3 store with a prefix" 's#^(STORES__SESSIONS__S3=.*)#\1/agent#' "STORES__SESSIONS__S3: s3://<bucket>"
case_ "an S3 store, no object storage" '/^OBJECTS__/d' "an S3 store, and no object storage"
case_ "a database store, no database credentials" '/^DATABASE__CREDENTIALS=/d;$a\
STORES__SESSIONS__POSTGRESQL=postgresql://postgres/sessions' "a database, and DATABASE__CREDENTIALS isn't keys or role"
case_ "a database not at an address" 's#^DATABASE__ENDPOINT=.*#DATABASE__ENDPOINT=postgres:5432#' \
  "DATABASE__ENDPOINT: postgresql://<host>:<port>"
case_ "database credentials for no database" '/^DATABASE__ENDPOINT=/d' \
  "DATABASE__CREDENTIALS: credentials for no database"
case_ "a default model of no access" 's/^MODELS__DEFAULT__ACCESS=.*/MODELS__DEFAULT__ACCESS=openai/' \
  "MODELS__DEFAULT__ACCESS: no MODELS__OPENAI__PROVIDER"
case_ "a default model not allowed" 's/^MODELS__DEFAULT__ID=.*/MODELS__DEFAULT__ID=claude-none/' \
  "MODELS__DEFAULT__ID: claude-none isn't among ANTHROPIC's allowed"
case_ "a model's key given as a value" 's/^MODELS__ANTHROPIC__CREDENTIALS=.*/MODELS__ANTHROPIC__CREDENTIALS=abc123/' \
  "MODELS__ANTHROPIC__CREDENTIALS: a secret is named"
case_ "expiry not in days" '$a\
OBJECTS__EXPIRES=a week' "OBJECTS__EXPIRES: days, comma-separated"
case_ "a registry not an address" '$a\
PLATFORM__REGISTRY=the shelf' "PLATFORM__REGISTRY: <host>/<repository>"
case_ "a secret's value, not where it is" 's/^TOOLS__STOCK__CREDENTIALS=.*/TOOLS__STOCK__CREDENTIALS=hunter2/' \
  "TOOLS__STOCK__CREDENTIALS: a secret is named"
case_ "keys elsewhere than the issuer says" 's#^(IDENTITY__JWKS=.*)/certs$#\1/keys#' \
  "IDENTITY__JWKS: the provider's keys are at"
case_ "an audience the tokens don't carry" 's/^IDENTITY__AUDIENCE=.*/IDENTITY__AUDIENCE=someone-else/' \
  "IDENTITY__AUDIENCE: a person's token is for"
case_ "a person's claim the tokens don't carry" 's/^IDENTITY__USER_CLAIM=.*/IDENTITY__USER_CLAIM=oid/' \
  "IDENTITY__USER_CLAIM: a person's token has no oid"
case_ "a database that isn't there" 's#^DATABASE__ENDPOINT=.*#DATABASE__ENDPOINT=postgresql://postgres:5499#' \
  "DATABASE__ENDPOINT: postgres:5499"
case_ "a tool that isn't there" 's#^TOOLS__STOCK__URL=.*#TOOLS__STOCK__URL=http://stock:8009/mcp#' \
  "TOOLS__STOCK__URL: http://stock:8009/mcp answered 0"

[ "$failed" = 0 ] && echo "Every case refused, saying why." || exit 1
