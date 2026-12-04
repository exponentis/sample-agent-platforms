#!/usr/bin/env bash
# bin/platform_check.py tested here, in a local build of stock's image (AgentCore's addresses are public): each case
# a wrong change to the platform's settings that only this place can show wrong (what's there), each to be refused,
# saying why. The contract's rules are the same file at every place, each tested by deploy-local's
# bin/platform_check_test.sh. Run with the platform up (bin/up.sh); the changed settings go to the checker on its
# stdin, written nowhere. Exits 1 if any case isn't refused as it should be. (Bucket names are global: the missing
# one's name is chosen unlikely to be anyone's.)
#
#   bin/platform_check_test.sh
# shellcheck source=bin/lib.sh
. "$(dirname "$0")/lib.sh"
need terraform docker
[ -f "$SETTINGS" ] || { echo "No settings: $SETTINGS is written by bin/up.sh" >&2; exit 1; }
docker build --quiet --tag "$NAME-stock:check" "$ROOT/images/stock" >/dev/null
failed=0

# A case: its name, the sed script changing the settings, and what the refusal must say.
case_() {
  local said
  if said="$( { echo; sed -E "$2" "$SETTINGS"; } \
      | docker run --rm -i --volume "$ROOT/bin/platform_check.py:/check.py:ro" --env NOT_REACHED=DATABASE__ENDPOINT \
          --entrypoint python "$NAME-stock:check" -I /check.py 2>&1)"; then
    echo "NOT REFUSED: $1"; failed=1
  elif grep -qF -- "$3" <<<"$said"; then
    echo "refused: $1"
  else
    printf 'REFUSED OTHERWISE: %s, not saying "%s":\n%s\n' "$1" "$3" "$said"; failed=1
  fi
}

case_ "keys elsewhere than the issuer says" 's#^(IDENTITY__JWKS=.*)/jwks.json$#\1/keys.json#' \
  "IDENTITY__JWKS: the provider's keys are at"
case_ "an issuer that isn't there" \
  's#^IDENTITY__ISSUER=(https://[^/]*)/.*#IDENTITY__ISSUER=\1/us-east-1_none#' \
  "IDENTITY__ISSUER: its discovery document isn't there"
case_ "a bucket that isn't there" \
  's#^STORES__SESSIONS__S3=.*#STORES__SESSIONS__S3=s3://nothing-here-of-ours-7f3a91c2#' \
  "an anonymous listing of nothing-here-of-ours-7f3a91c2"
case_ "a tool that isn't there" 's#^(TOOLS__STOCK__URL=.*runtimes/)[^/]*(/.*)#\1none\2#' \
  "TOOLS__STOCK__URL: "

[ "$failed" = 0 ] && echo "Every case refused, saying why." || exit 1
