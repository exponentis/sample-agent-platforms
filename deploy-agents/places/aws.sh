# shellcheck shell=bash
# What the places on AWS (agentcore.sh, eks.sh) share, sourced by each: the helpers; its image's tag; its model's key
# in its secret (the place's stack has the output secret_arn, its `tf` reaching it); its images in the platform's
# registry; the platform's test person's token. Run with the agent's wiring read (AGENT, FRAMEWORK, REGISTRY,
# KEY_ENV, PLATFORM_FOLDER) and ROOT, the repository's.
# shellcheck disable=SC2153  # wiring.env's names

need() { for one in "$@"; do command -v "$one" >/dev/null || { echo "$one is needed" >&2; exit 1; }; done; }
step() { printf '\n== %s\n' "$*"; }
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

images() {
  aws ecr list-images --repository-name "${REGISTRY#*/}" --query "imageIds[?starts_with(imageTag, '$AGENT-')].imageTag" \
    --output text 2>/dev/null | tr '\t' '\n' | grep -v '^None$' || true
}

# A test person's token ($1: pat by default, or sam), by the platform's tests' client (its bin/lib.sh, person_token);
# none where the platform's provider is your own (IDENTITY=own). The platform's lib in a subshell: its names stay there.
person() {
  ( unset TF_DATA_DIR
    # shellcheck source=/dev/null
    . "$PLATFORM_FOLDER/bin/lib.sh"
    person_token "${1:-pat}" )
}
