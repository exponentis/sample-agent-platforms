# shellcheck shell=bash
# An agent on deploy-local, its steps: each a function named as the step, run by ../agent.sh for an agent's deploy
# folder (deploy-agents/deploy-<agent>-local/), its wiring (out/wiring.env) read before.
#
# What's made for the agent, its own pieces beside the platform's shared ones:
# - its secrets, in ~/.deploy-agents/<platform>/<agent>.env (0600, made once): its keys to S3, and its model's key
#   (from the environment where it's set, else asked, never on a command line nor printed);
# - its identity in the platform's S3 (SeaweedFS's, by its shell), its grants each `<bucket>/<agent id>/*`, nothing
#   else of the bucket, not its listing;
# - its image (agent-server/container/build.sh) and its container, on the platform's network (a known gap: the
#   contract has each agent on a network of its own), published on the loopback alone at its port.
#
# Known to the platform's settings by out/agent.env (given to the container as its environment, literal); the values
# here by out/wiring.env: AGENT, PLATFORM, PLATFORM_FOLDER, IDENTITY, GRANTS, SESSIONS, HOST, PORT, IMAGE, CONTAINER,
# KEY_ENV.
# shellcheck disable=SC2153  # wiring.env's names, and NAME the platform's lib.sh's

ROOT="$(cd "$DEPLOY_AGENTS/.." && pwd)"
SECRETS_DIR="$HOME/.deploy-agents/$PLATFORM"
SECRETS="$SECRETS_DIR/$AGENT.env"

need() { for one in "$@"; do command -v "$one" >/dev/null || { echo "$one is needed" >&2; exit 1; }; done; }
setting() { sed -n "s/^$1=//p" "$HERE/agent.env" | tail -1; }
step() { printf '\n== %s\n' "$*"; }

# The platform's S3 shell (SeaweedFS's, in its container): a command on stdin, its output kept, never printed.
objects() {
  local container
  container="$(docker ps --quiet --filter "label=com.docker.compose.project=$PLATFORM" \
    --filter label=com.docker.compose.service=objects)"
  [ -n "$container" ] || { echo "The platform's S3 isn't running ($PLATFORM's objects)" >&2; return 1; }
  docker exec -i "$container" weed shell
}

# A secret's value from the agent's secrets file.
secret() { sed -n "s/^$1=//p" "$SECRETS" | tail -1; }

secrets_made() {
  mkdir -p "$SECRETS_DIR"
  chmod 700 "$HOME/.deploy-agents" "$SECRETS_DIR"
  umask 077
  if [ ! -f "$SECRETS" ]; then
    {
      echo "AWS_ACCESS_KEY_ID=$IDENTITY-$(openssl rand -hex 4)"
      echo "AWS_SECRET_ACCESS_KEY=$(openssl rand -hex 24)"
    } > "$SECRETS.new"
    mv "$SECRETS.new" "$SECRETS"
    echo "Made: its keys to S3"
  fi
  local name typed
  for name in $KEY_ENV; do
    [ -z "$(secret "$name")" ] || continue
    typed="$(typed_key "$name")" || exit 1
    printf '%s=%s\n' "$name" "$typed" >> "$SECRETS"
    echo "Kept: its model key ($name)"
  done
}

up() {
  need docker curl openssl
  local network start actions grant
  start=$(date +%s)
  network="$(setting PLATFORM__NETWORK)"
  docker network inspect "$network" >/dev/null 2>&1 || { echo "The platform isn't up: no network $network" >&2; exit 1; }

  step "1/5 Its secrets, in $SECRETS (made once)"
  secrets_made

  step "2/5 Its identity in the platform's S3, $IDENTITY: its part alone"
  actions=""
  for grant in $GRANTS; do
    actions="$actions${actions:+,}Read:$grant/*,Write:$grant/*,List:$grant/*,Tagging:$grant/*"
  done
  printf 's3.configure -user=%s -access_key=%s -secret_key=%s -actions=%s -apply\n' "$IDENTITY" \
      "$(secret AWS_ACCESS_KEY_ID)" "$(secret AWS_SECRET_ACCESS_KEY)" "$actions" | objects >/dev/null
  echo "$IDENTITY: ${actions//,/, }"

  step "3/5 Its image, $IMAGE"
  "$ROOT/agent-server/container/build.sh" "$AGENT" --tag "$IMAGE"

  step "4/5 Its container, $CONTAINER, at http://$HOST:$PORT"
  docker rm --force "$CONTAINER" >/dev/null 2>&1 || true
  docker run --detach --name "$CONTAINER" --network "$network" --restart unless-stopped \
    --publish "$HOST:$PORT:$(setting AGENTS__PORT)" --env-file "$HERE/agent.env" --env-file "$SECRETS" \
    --label "deploy-agents.platform=$PLATFORM" --label "deploy-agents.agent=$AGENT" "$IMAGE" >/dev/null
  for _ in $(seq 60); do
    curl -fsS "http://$HOST:$PORT/" >/dev/null 2>&1 && break
    sleep 1
  done
  curl -fsS "http://$HOST:$PORT/" >/dev/null || { docker logs --tail 30 "$CONTAINER" >&2; exit 1; }
  echo "answering"

  step "5/5 Checked as a caller uses it (check.sh)"
  check
  echo
  echo "$AGENT is up on $PLATFORM ($(( $(date +%s) - start )) s): http://$HOST:$PORT"
}

# A person's token: a scripted person of the platform's ($1: pat by default, or sam), by its tests' client, as
# deploy-local's own check has one.
person() {
  ( # shellcheck source=/dev/null
    . "$PLATFORM_FOLDER/bin/lib.sh"
    secrets
    printf 'data = "password=%s"\n' "$USER_PASSWORD" \
      | curl -fsS -K - -d grant_type=password -d "client_id=$NAME-tests" -d "username=${1:-pat}" \
          "$ISSUER/protocol/openid-connect/token" \
      | grep -o '"access_token" *: *"[^"]*"' | sed 's/.*"\([^"]*\)"$/\1/' )
}

check() {
  need docker curl
  local address="http://$HOST:$PORT" token said session
  curl -fsS "$address/" | grep -q '"ok": *true' || { echo "$address: no health" >&2; exit 1; }
  echo "health: $address answers"
  [ "$(curl -s -o /dev/null -w '%{http_code}' -X POST -H 'Content-Type: application/json' -d '{"message": "hi"}' \
      "$address/")" = 401 ] || { echo "$address: a call without a token isn't refused (401)" >&2; exit 1; }
  echo "no token: refused (401)"
  token="$(person)"
  [ -n "$token" ] || { echo "No token for pat" >&2; exit 1; }
  said="$(printf 'header = "Authorization: Bearer %s"\n' "$token" | curl -sS -K - -X POST \
    -H 'Content-Type: application/json' -d '{"message": "How many of S-1 are in stock? Say the number."}' \
    "$address/")"
  session="$(python3 -I -c '
import json, re, sys
said = json.loads(sys.argv[1])
if said.get("status") != "answered" or not re.search(r"\b(4|four)\b", said.get("answer") or "", re.I):
    sys.exit(f"not answered with the stock tool'"'"'s 4: {said}")
print(said["session_id"])' "$said")" || exit 1
  echo "pat asked, answered with the stock tool's 4 (session $session, model $MODEL)"
  { printf '%s\n' "$token"; person sam; echo; } | python3 -I "$DEPLOY_AGENTS/agent_check.py" "$address/" || exit 1
  unset token

  # Its session kept in its part of the sessions store; its keys refused elsewhere in the bucket, its listing too.
  docker run --rm --network "$(setting PLATFORM__NETWORK)" --env-file "$HERE/agent.env" --env-file "$SECRETS" \
      --entrypoint python "$IMAGE" -I -c '
import sys, boto3, botocore.exceptions as e
bucket, _, prefix = sys.argv[1].removeprefix("s3://").partition("/")
s3 = boto3.client("s3")
kept = s3.list_objects_v2(Bucket=bucket, Prefix=prefix + "/").get("KeyCount", 0)
assert kept, f"nothing kept under {sys.argv[1]}"
print(f"sessions: {kept} objects kept under {sys.argv[1]}")
for elsewhere in ("", "another-agent/"):
    try:
        s3.list_objects_v2(Bucket=bucket, Prefix=elsewhere)
        sys.exit(f"its keys listed {bucket}/{elsewhere}: not refused")
    except e.ClientError as refused:
        assert refused.response["Error"]["Code"] == "AccessDenied", refused
print(f"its keys: refused the bucket'"'"'s listing and another agent'"'"'s part")' "$SESSIONS"
}

down() {
  need docker
  local all="${1:-}"
  docker rm --force "$CONTAINER" >/dev/null 2>&1 && echo "Removed: its container, $CONTAINER" || echo "No container $CONTAINER"
  [ "$all" = --all ] || { echo "Kept: its identity, its secrets, its image; what it kept in the platform's S3"; return; }
  printf 's3.configure -user=%s -delete -apply\n' "$IDENTITY" | objects >/dev/null && echo "Removed: its identity, $IDENTITY"
  rm -f "${SECRETS:?}" && echo "Removed: its secrets, $SECRETS"
  docker image rm "$IMAGE" >/dev/null 2>&1 && echo "Removed: its image, $IMAGE" || true
  echo "Kept: what it kept in the platform's S3 (${SESSIONS%/sessions}/), the owner's to delete"
}

status() {
  local state
  state="$(docker ps --all --filter "name=^$CONTAINER\$" --format '{{.State}}')"
  echo "container    $CONTAINER: ${state:-none}${state:+, at http://$HOST:$PORT}"
  if grep -q "\"name\": *\"$IDENTITY\"" <<<"$(echo s3.configure | objects 2>/dev/null)"; then
    echo "identity     $IDENTITY, in the platform's S3"
  else
    echo "identity     none (or the platform's S3 isn't running)"
  fi
  [ -f "$SECRETS" ] && echo "secrets      $SECRETS" || echo "secrets      none"
  [ -n "$(docker image ls --quiet "$IMAGE")" ] && echo "image        $IMAGE" || echo "image        none"
}

removes() {
  local all="${1:-}"
  [ -z "$(docker ps --all --quiet --filter "name=^$CONTAINER\$")" ] || echo "container    $CONTAINER"
  [ "$all" = --all ] || return 0
  ! grep -q "\"name\": *\"$IDENTITY\"" <<<"$(echo s3.configure | objects 2>/dev/null)" \
    || echo "identity     $IDENTITY (the platform's S3)"
  [ ! -f "$SECRETS" ] || echo "file         $SECRETS"
  [ -z "$(docker image ls --quiet "$IMAGE")" ] || echo "image        $IMAGE"
}
