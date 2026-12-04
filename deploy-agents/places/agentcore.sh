# shellcheck shell=bash
# An agent on deploy-agentcore, its steps: each a function named as the step, run by ../agent.sh for an agent's
# deploy folder (deploy-agents/deploy-<agent>-agentcore/), its wiring (out/wiring.env) read before.
#
# What's made for the agent, its own pieces beside the platform's shared ones (places/agentcore/main.tf, its state in
# the agent's folder):
# - its image, for arm64, in the platform's registry (PLATFORM__REGISTRY), tagged <agent>-<its code's digest>;
# - its model's key in a secret of its own: written by up when the environment gives a key other than the one kept,
#   or none is kept (then asked, where there's a terminal); never in Terraform's state, never on a command line nor
#   printed;
# - its role: its image pulled, its logs and traces written, its secret read, its part of the bucket
#   (`<bucket>/<agent id>/*`) and nothing else of it, not its listing;
# - its runtime (AgentCore Runtime, public mode), AgentCore checking each caller's token (the people's client) before
#   the agent's own server checks it again.
#
# The values here by out/wiring.env: AGENT, PLATFORM, PLATFORM_FOLDER, REGION, REGISTRY, DISCOVERY, ALLOWED_CLIENTS,
# MODEL_KEY_SETTINGS, KEY_ENV, GRANTS, SESSIONS.
# shellcheck disable=SC2153  # wiring.env's names

ROOT="$(cd "$DEPLOY_AGENTS/.." && pwd)"
STACK="$DEPLOY_AGENTS/places/agentcore"
export TF_DATA_DIR="$HERE/.terraform" AWS_REGION="$REGION"
STATE="$HERE/terraform.tfstate"

need() { for one in "$@"; do command -v "$one" >/dev/null || { echo "$one is needed" >&2; exit 1; }; done; }
step() { printf '\n== %s\n' "$*"; }
tf() { terraform -chdir="$STACK" "$@"; }
initialized() { tf init -input=false -backend-config="path=$STATE" >/dev/null; }
made() { [ -f "$STATE" ] && [ -n "$(tf state list 2>/dev/null)" ]; }
json_list() { python3 -I -c 'import json, sys; print(json.dumps(sys.argv[1].replace(",", " ").split()))' "$1"; }

# Its image's tag: its code's digest (the server, its framework's adapter, its folder, the image's own Dockerfile), so
# a change is a new tag.
tag() {
  local digest
  digest="$(cd "$ROOT" && find agent-server/common "agent-server/adapters/$FRAMEWORK" agent-server/container \
      "agents/$AGENT" -type f -not -path '*/__pycache__/*' \
      | LC_ALL=C sort | xargs shasum -a 256 | shasum -a 256 | cut -c1-12)"
  echo "$AGENT-$digest"
}

variables() { # Terraform's, from deploy.env and agent.env (the agent's environment, literal)
  export TF_VAR_platform="$PLATFORM" TF_VAR_agent="$AGENT" TF_VAR_region="$REGION" TF_VAR_discovery_url="$DISCOVERY"
  TF_VAR_image="$REGISTRY:$(tag)"
  TF_VAR_environment="$(python3 -I -c '
import json, sys
said = {}
for line in open(sys.argv[1]).read().splitlines():
    if line and not line.startswith("#"):
        name, _, value = line.partition("=")
        said[name] = value
print(json.dumps(said))' "$HERE/agent.env")"
  TF_VAR_model_key_settings="$(json_list "$MODEL_KEY_SETTINGS")"
  TF_VAR_grants="$(json_list "$GRANTS")"
  TF_VAR_allowed_clients="$(json_list "$ALLOWED_CLIENTS")"
  export TF_VAR_image TF_VAR_environment TF_VAR_model_key_settings TF_VAR_grants TF_VAR_allowed_clients
}

# Its model's key in its secret: written where the environment gives one other than the one kept, or none is kept
# (then asked, where there's a terminal). The key goes to the AWS CLI in a file of its own (this CLI takes no
# --cli-input-json from a pipe), in a directory yours alone, removed on leaving; never printed.
key_kept() (
  arn="$(tf output -raw secret_arn)"
  if [ -n "${!KEY_ENV:-}" ]; then
    same="$(aws secretsmanager get-secret-value --secret-id "$arn" --query SecretString --output text 2>/dev/null \
      | python3 -I -c 'import os, sys; print("yes" if sys.stdin.read().rstrip("\n") == os.environ[sys.argv[1]] else "")' \
        "$KEY_ENV")"
    [ -z "$same" ] || { echo "kept: its secret has this key already"; exit 0; }
  elif [ "$(aws secretsmanager list-secret-version-ids --secret-id "$arn" --query 'length(Versions)' --output text)" \
      -gt 0 ]; then
    echo "kept: its secret has one ($KEY_ENV in the environment writes another)"
    exit 0
  fi
  typed="$(typed_key "$KEY_ENV")" || exit 1
  dir="$(mktemp -d)"
  trap 'rm -rf "${dir:?}"' EXIT
  printf '%s' "$typed" | python3 -I -c 'import json, sys
print(json.dumps({"SecretId": sys.argv[1], "SecretString": sys.stdin.read()}))' "$arn" > "$dir/key.json"
  aws secretsmanager put-secret-value --cli-input-json "file://$dir/key.json" >/dev/null
  echo "written to its secret"
)

up() {
  need aws terraform docker python3 shasum
  aws sts get-caller-identity >/dev/null || { echo "The AWS CLI isn't signed in" >&2; exit 1; }
  local start image
  start=$(date +%s)
  variables
  image="$TF_VAR_image"

  step "1/4 Its image, $AGENT for arm64, in the platform's registry"
  if aws ecr describe-images --repository-name "${REGISTRY#*/}" --image-ids "imageTag=${image##*:}" >/dev/null 2>&1; then
    echo "${image##*/} is pushed already"
  else
    aws ecr get-login-password | docker login --username AWS --password-stdin "${REGISTRY%%/*}" >/dev/null
    "$ROOT/agent-server/container/build.sh" "$AGENT" --platform linux/arm64 --tag "$image" >/dev/null
    docker push --quiet "$image" >/dev/null
    echo "pushed: ${image##*/}"
  fi

  step "2/4 Its secret, role and runtime (Terraform, its state in $HERE)"
  initialized
  tf apply -input=false -auto-approve -compact-warnings | grep -E '^(Apply|Plan|No changes)|Error' || true
  made || { echo "Nothing made" >&2; exit 1; }
  echo "its runtime: $(runtime_id) (Terraform waits till it's ready)"

  step "3/4 Its model's key ($KEY_ENV), in its secret"
  key_kept || exit 1

  step "4/4 Checked as a caller uses it (check.sh)"
  check
  echo
  echo "$AGENT is up on $PLATFORM ($(( $(date +%s) - start )) s): $(tf output -raw url)"
}

runtime_id() { tf output -raw runtime_arn | sed 's#.*runtime/##'; }

check() {
  need aws terraform curl
  initialized
  made || { echo "$AGENT isn't up on $PLATFORM" >&2; exit 1; }
  local url status session
  url="$(tf output -raw url)"
  echo "its runtime: $(runtime_id)"
  session="check-$(date +%s)-$(od -An -N8 -tx1 /dev/urandom | tr -d ' \n')"  # 33 characters or more
  status="$(curl -s -o /dev/null -w '%{http_code}' -X POST -H 'Content-Type: application/json' \
    -H "X-Amzn-Bedrock-AgentCore-Runtime-Session-Id: $session" -d '{"message": "hi"}' "$url")"
  [ "$status" = 401 ] || { echo "A call without a token answered $status, not 401" >&2; exit 1; }
  echo "no token: refused (401), by AgentCore"
  local token="${PERSON_TOKEN:-}" who="PERSON_TOKEN's person"
  [ -n "$token" ] || { token="$(person)"; who=pat; }
  if [ -n "$token" ]; then
    person_call "$url" "$session" "$token" "$who"
  else
    echo "a person's call: not checked (the platform's provider is your own, with no test person; PERSON_TOKEN, a" \
      "person's token, to check it)"
  fi
}

# The platform's test person pat's token, by its tests' client (deploy-agentcore's bin/lib.sh, person_token); none
# where the platform's provider is your own (IDENTITY=own). The platform's lib in a subshell: its names stay there.
person() {
  ( unset TF_DATA_DIR
    # shellcheck source=/dev/null
    . "$PLATFORM_FOLDER/bin/lib.sh"
    person_token )
}

# A call as a person (their token): answered with the stock tool's 4, its session kept in its part.
person_call() {
  local said
  said="$(printf 'header = "Authorization: Bearer %s"\n' "$3" | curl -sS -K - -X POST "$1" \
    -H 'Content-Type: application/json' -H "X-Amzn-Bedrock-AgentCore-Runtime-Session-Id: $2" \
    -d '{"message": "How many of S-1 are in stock? Say the number."}')"
  python3 -I -c '
import json, re, sys
said = json.loads(sys.argv[1])
if said.get("status") != "answered" or not re.search(r"\b(4|four)\b", said.get("answer") or "", re.I):
    sys.exit(f"not answered with the stock tool'"'"'s 4: {said}")
print(f"{sys.argv[2]} asked, answered with the stock tool'"'"'s 4 (session {said['"'"'session_id'"'"']})")' "$said" "$4"
  local bucket="${SESSIONS#s3://}" kept
  # The CLI pages the listing: its objects counted, not the pages' KeyCount.
  # shellcheck disable=SC2016  # JMESPath's literal, not the shell's
  kept="$(aws s3api list-objects-v2 --bucket "${bucket%%/*}" --prefix "${bucket#*/}/" \
    --query 'length(Contents || `[]`)' --output text)"
  [ "$kept" -gt 0 ] || { echo "Nothing kept under $SESSIONS" >&2; exit 1; }
  echo "sessions: $kept objects kept under $SESSIONS"
}

down() {
  need aws terraform
  local all="${1:-}"
  initialized
  variables
  if ! made; then
    echo "Nothing of $AGENT on $PLATFORM"
  elif [ "$all" = --all ]; then
    tf destroy -input=false -auto-approve -compact-warnings | grep -E '^Destroy|Error' || true
  else
    tf destroy -input=false -auto-approve -compact-warnings -target=aws_bedrockagentcore_agent_runtime.agent \
      | grep -E '^Destroy|Error' || true
    echo "Kept: its secret and role (--all removes them, and its images)"
  fi
  if [ "$all" = --all ]; then
    local tags
    tags="$(images)"
    if [ -n "$tags" ]; then
      # shellcheck disable=SC2046,SC2086  # one argument per image
      aws ecr batch-delete-image --repository-name "${REGISTRY#*/}" --image-ids $(printf 'imageTag=%s ' $tags) \
        >/dev/null && echo "Removed: its images"
    fi
  fi
  echo "Kept: what it kept in the platform's bucket (${SESSIONS%/sessions}/), the owner's to delete"
}

images() {
  aws ecr list-images --repository-name "${REGISTRY#*/}" --query "imageIds[?starts_with(imageTag, '$AGENT-')].imageTag" \
    --output text 2>/dev/null | tr '\t' '\n' | grep -v '^None$' || true
}

status() {
  need aws terraform
  initialized
  if ! made; then
    echo "Nothing of it made on $PLATFORM"
    return
  fi
  if tf state list | grep -q '^aws_bedrockagentcore_agent_runtime\.'; then
    echo "runtime      $(runtime_id), at $(tf output -raw url | sed -E 's/[0-9]{12}/<account>/g')"
  else
    echo "runtime      none (down; up.sh makes it again)"
  fi
  echo "secret       $(tf output -raw secret)"
  echo "role         $(tf output -raw role)"
  echo "images       $(images | wc -l | tr -d ' ') in ${REGISTRY#*/}"
}

removes() {
  local all="${1:-}" one
  initialized
  made || true
  if [ "$all" = --all ]; then
    tf state list 2>/dev/null | grep -v '^data\.' | sed 's/^/stack        /'
    for one in $(images); do echo "image        ${REGISTRY#*/}:$one"; done
  elif tf state list 2>/dev/null | grep -q '^aws_bedrockagentcore_agent_runtime\.'; then
    echo "runtime      $(tf output -raw runtime_arn | sed 's#.*runtime/##')"
  fi
}
