# shellcheck shell=bash
# An agent on deploy-eks, its steps: each a function named as the step, run by ../agent.sh for an agent's deploy
# folder (deploy-agents/deploy-<agent>-eks/), its wiring (out/wiring.env) read before.
#
# What's made for the agent, its own pieces beside the platform's shared ones:
# - its image, for amd64, in the platform's registry (PLATFORM__REGISTRY), tagged <agent>-<its code's digest>; its
#   pods asked onto amd64 nodes, Auto Mode's general-purpose ones (amd64 alone);
# - by Terraform (places/eks/main.tf, its state in the agent's folder): its model's key in a secret of its own; its
#   role, given to its own ServiceAccount by Pod Identity: its traces written, its secret read, its part of the
#   bucket (`<bucket>/<agent id>/*`) and nothing else of it, not its listing; its target group and a rule at
#   /<agent id> on the platform's listener;
# - its model's key written in its secret by up, as on AgentCore (aws.sh, key_kept);
# - in the cluster, in the platform's agents namespace (its network policy lets in the load balancer alone): its
#   ServiceAccount, its Deployment (one replica: a session's calls are kept one at a time by its server's process),
#   its Service, and the TargetGroupBinding registering its pods in its target group (Auto Mode's).
# Down takes its rule away first, so the listener sends nothing to a target going away, then its binding.
#
# The platform's pieces it's put among (its cluster, namespace, VPC, listener) are deploy-eks's Terraform outputs,
# read by its bin/lib.sh; kept in out/cluster.env, so status, removes and down work with the platform gone.
#
# The values here by out/wiring.env: AGENT, FRAMEWORK, PLATFORM, PLATFORM_FOLDER, REGION, REGISTRY, ADDRESS, PORT,
# GRACE, MODEL, MODEL_KEY_SETTINGS, KEY_ENV, GRANTS, SESSIONS.
# shellcheck disable=SC2153  # wiring.env's names

ROOT="$(cd "$DEPLOY_AGENTS/.." && pwd)"
# shellcheck source=places/aws.sh
. "$DEPLOY_AGENTS/places/aws.sh"
STACK="$DEPLOY_AGENTS/places/eks"
export TF_DATA_DIR="$HERE/.terraform" AWS_REGION="$REGION" KUBECONFIG="$HERE/kubeconfig"
STATE="$HERE/terraform.tfstate"
CLUSTER_ENV="$HERE/cluster.env"
LABEL="deploy-agents.agent=$AGENT"

tf() { terraform -chdir="$STACK" "$@"; }
initialized() { tf init -input=false -backend-config="path=$STATE" >/dev/null; }
made() { [ -f "$STATE" ] && [ -n "$(tf state list 2>/dev/null)" ]; }
# Whether its state holds $1. awk reads all it's given, so Terraform is never cut off mid-write (grep -q could).
held() { tf state list 2>/dev/null | awk -v one="$1" '$0 == one { found = 1 } END { exit !found }'; }

# The platform's pieces, from deploy-eks's Terraform outputs (its lib in a subshell: its names stay there), written
# to out/cluster.env.
cluster_read() {
  ( unset TF_DATA_DIR KUBECONFIG
    # shellcheck source=/dev/null
    . "$PLATFORM_FOLDER/bin/lib.sh"
    tf foundation init -input=false >/dev/null
    tf platform init -input=false >/dev/null
    namespace="$(tf platform output -raw agents_namespace 2>/dev/null)" \
      || { echo "$PLATFORM_FOLDER has no agents namespace: its up.sh, run again, makes it" >&2; exit 1; }
    echo "CLUSTER=$(tf platform output -raw cluster)"
    echo "NAMESPACE=$namespace"
    echo "LISTENER=$(tf platform output -raw listener_arn)"
    echo "VPC=$(tf foundation output -raw vpc_id)" ) > "$CLUSTER_ENV.new" || { rm -f "$CLUSTER_ENV.new"; return 1; }
  mv "$CLUSTER_ENV.new" "$CLUSTER_ENV"
}

cluster_known() {
  [ -f "$CLUSTER_ENV" ] || return 1
  # shellcheck source=/dev/null
  . "$CLUSTER_ENV"
}

# kubectl's configuration for the platform's cluster, the agent's own (out/kubeconfig, 0600). False where there's no
# cluster.
kubeconfig() {
  aws eks describe-cluster --name "$CLUSTER" --query cluster.status --output text >/dev/null 2>&1 || return 1
  aws eks update-kubeconfig --name "$CLUSTER" --kubeconfig "$KUBECONFIG" >/dev/null
  chmod 600 "$KUBECONFIG"
}

variables() {
  export TF_VAR_platform="$PLATFORM" TF_VAR_agent="$AGENT" TF_VAR_region="$REGION" TF_VAR_cluster="$CLUSTER" \
    TF_VAR_namespace="$NAMESPACE" TF_VAR_vpc_id="$VPC" TF_VAR_listener_arn="$LISTENER" TF_VAR_port="$PORT" \
    TF_VAR_grace="$GRACE"
  TF_VAR_grants="$(json_list "$GRANTS")"
  export TF_VAR_grants
}

# Its objects in the cluster, as one List: its ServiceAccount, Deployment, Service and TargetGroupBinding. Its
# environment: out/agent.env, its model's key named as its secret (aws-secret:<ARN>).
objects() {
  python3 -I - "$HERE/agent.env" "$AGENT" "$NAMESPACE" "$1" "$PORT" "$GRACE" "$2" "$3" "$MODEL_KEY_SETTINGS" <<'EOF'
import json, sys
env_file, agent, namespace, image, port, grace, secret, target_group, key_settings = sys.argv[1:]
port, grace = int(port), int(grace)
env = []
for line in open(env_file).read().splitlines():
    if line and not line.startswith("#"):
        name, _, value = line.partition("=")
        env.append({"name": name, "value": value})
env += [{"name": name, "value": f"aws-secret:{secret}"} for name in key_settings.split()]
labels = {"app.kubernetes.io/name": agent, "deploy-agents.agent": agent}
meta = {"name": agent, "namespace": namespace, "labels": labels}
pod = {
    "serviceAccountName": agent,
    "terminationGracePeriodSeconds": grace + 5,
    "nodeSelector": {"kubernetes.io/arch": "amd64"},
    "securityContext": {"runAsNonRoot": True, "runAsUser": 10001, "seccompProfile": {"type": "RuntimeDefault"}},
    "containers": [{
        "name": "agent", "image": image, "env": env, "ports": [{"containerPort": port}],
        "readinessProbe": {"httpGet": {"path": f"/{agent}", "port": port}, "periodSeconds": 2},
        "resources": {"requests": {"cpu": "250m", "memory": "1Gi"}, "limits": {"memory": "2Gi"}},
        "securityContext": {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}},
    }],
}
items = [
    {"apiVersion": "v1", "kind": "ServiceAccount", "metadata": meta},
    {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": meta, "spec": {
        "replicas": 1, "selector": {"matchLabels": labels},
        "template": {"metadata": {"labels": labels}, "spec": pod}}},
    {"apiVersion": "v1", "kind": "Service", "metadata": meta, "spec": {
        "selector": labels, "ports": [{"port": port, "targetPort": port}]}},
    {"apiVersion": "eks.amazonaws.com/v1", "kind": "TargetGroupBinding", "metadata": meta, "spec": {
        "targetGroupARN": target_group, "targetType": "ip", "serviceRef": {"name": agent, "port": port}}},
]
print(json.dumps({"apiVersion": "v1", "kind": "List", "items": items}))
EOF
}

up() {
  need aws terraform kubectl docker python3 shasum curl
  aws sts get-caller-identity >/dev/null || { echo "The AWS CLI isn't signed in" >&2; exit 1; }
  local start image healthy
  start=$(date +%s)
  cluster_read
  cluster_known
  image="$REGISTRY:$(tag)-amd64"  # its architecture in its tag: an image for another is another tag

  step "1/6 Its image, $AGENT for amd64, in the platform's registry"
  if aws ecr describe-images --repository-name "${REGISTRY#*/}" --image-ids "imageTag=${image##*:}" >/dev/null 2>&1; then
    echo "${image##*/} is pushed already"
  else
    aws ecr get-login-password | docker login --username AWS --password-stdin "${REGISTRY%%/*}" >/dev/null
    "$ROOT/agent-server/container/build.sh" "$AGENT" --platform linux/amd64 --tag "$image" >/dev/null
    docker push --quiet "$image" >/dev/null
    echo "pushed: ${image##*/}"
  fi

  step "2/6 Its secret, role (Pod Identity, $NAMESPACE/$AGENT), target group and rule (Terraform, its state in $HERE)"
  variables
  initialized
  tf apply -input=false -auto-approve -compact-warnings | grep -E '^(Apply|Plan|No changes)|Error' || true
  held aws_lb_listener_rule.agent || { echo "Not made" >&2; exit 1; }
  echo "its role: $(tf output -raw role)"

  step "3/6 Its model's key ($KEY_ENV), in its secret"
  key_kept || exit 1

  step "4/6 In the cluster, $CLUSTER: its ServiceAccount, Deployment, Service and binding, in $NAMESPACE"
  kubeconfig || { echo "No cluster $CLUSTER" >&2; exit 1; }
  objects "$image" "$(tf output -raw secret_arn)" "$(tf output -raw target_group_arn)" | kubectl apply -f -
  kubectl -n "$NAMESPACE" rollout status "deployment/$AGENT" --timeout=600s

  step "5/6 Reached by the load balancer: its target healthy"
  healthy=""
  for _ in $(seq 60); do
    healthy="$(aws elbv2 describe-target-health --target-group-arn "$(tf output -raw target_group_arn)" \
      --query "length(TargetHealthDescriptions[?TargetHealth.State=='healthy'])" --output text 2>/dev/null || true)"
    [ "${healthy:-0}" -gt 0 ] 2>/dev/null && break
    sleep 5
  done
  [ "${healthy:-0}" -gt 0 ] 2>/dev/null || { echo "No healthy target after 5 minutes" >&2; exit 1; }
  echo "healthy: $healthy"

  step "6/6 Checked as a caller uses it (check.sh)"
  check
  echo
  echo "$AGENT is up on $PLATFORM ($(( $(date +%s) - start )) s): $ADDRESS"
}

check() {
  need aws terraform kubectl curl python3
  cluster_read
  cluster_known
  initialized
  held aws_lb_listener_rule.agent || { echo "$AGENT isn't up on $PLATFORM" >&2; exit 1; }
  local token said session
  curl -fsS "$ADDRESS" | grep -q '"ok": *true' || { echo "$ADDRESS: no health" >&2; exit 1; }
  echo "health: $ADDRESS answers"
  [ "$(curl -s -o /dev/null -w '%{http_code}' -X POST -H 'Content-Type: application/json' -d '{"message": "hi"}' \
      "$ADDRESS")" = 401 ] || { echo "$ADDRESS: a call without a token isn't refused (401)" >&2; exit 1; }
  echo "no token: refused (401), by its server"
  token="${PERSON_TOKEN:-}"
  local who="PERSON_TOKEN's person"
  [ -n "$token" ] || { token="$(person)"; who=pat; }
  if [ -n "$token" ]; then
    said="$(printf 'header = "Authorization: Bearer %s"\n' "$token" | curl -sS -K - -X POST \
      -H 'Content-Type: application/json' -d '{"message": "How many of S-1 are in stock? Say the number."}' \
      "$ADDRESS")"
    session="$(python3 -I -c '
import json, re, sys
said = json.loads(sys.argv[1])
if said.get("status") != "answered" or not re.search(r"\b(4|four)\b", said.get("answer") or "", re.I):
    sys.exit(f"not answered with the stock tool'"'"'s 4: {said}")
print(said["session_id"])' "$said")" || exit 1
    echo "$who asked, answered with the stock tool's 4 (session $session, model $MODEL)"
    { printf '%s\n' "$token"; [ -n "${PERSON_TOKEN:-}" ] || person sam; echo; } \
      | python3 -I "$DEPLOY_AGENTS/agent_check.py" "$ADDRESS" || exit 1
    unset token
  else
    echo "a person's call: not checked (the platform's provider is your own, with no test person; PERSON_TOKEN, a" \
      "person's token, to check it)"
  fi
  role_checked
}

# Its role, from inside: a pod of its image, as its ServiceAccount, finds its sessions kept in its part, and is
# refused the bucket's listing and another agent's part. Removed once done.
role_checked() {
  kubeconfig || { echo "No cluster $CLUSTER" >&2; exit 1; }
  local image overrides
  image="$(kubectl -n "$NAMESPACE" get "deployment/$AGENT" -o jsonpath='{.spec.template.spec.containers[0].image}')"
  overrides="$(python3 -I -c 'import json, sys; print(json.dumps({"spec": {
    "serviceAccountName": sys.argv[1], "nodeSelector": {"kubernetes.io/arch": "amd64"},
    "securityContext": {"runAsNonRoot": True, "runAsUser": 10001, "seccompProfile": {"type": "RuntimeDefault"}},
    "containers": [{"name": sys.argv[1] + "-check",
                    "securityContext": {"allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}}}]}}))' \
    "$AGENT")"
  kubectl -n "$NAMESPACE" delete pod "$AGENT-check" --ignore-not-found --wait >/dev/null
  kubectl -n "$NAMESPACE" run "$AGENT-check" --quiet --rm -i --restart=Never --image "$image" --labels "$LABEL" \
    --env "AWS_REGION=$REGION" --env "AWS_DEFAULT_REGION=$REGION" --override-type strategic \
    --overrides "$overrides" --command -- python -I -c '
import sys, boto3, botocore.exceptions as e
bucket, _, prefix = sys.argv[1].removeprefix("s3://").partition("/")
s3 = boto3.client("s3")
kept = s3.list_objects_v2(Bucket=bucket, Prefix=prefix + "/").get("KeyCount", 0)
assert kept, f"nothing kept under {sys.argv[1]}"
print(f"sessions: {kept} objects kept under {sys.argv[1]}")
for elsewhere in ("", "another-agent/"):
    try:
        s3.list_objects_v2(Bucket=bucket, Prefix=elsewhere)
        sys.exit(f"its role listed {bucket}/{elsewhere}: not refused")
    except e.ClientError as refused:
        assert refused.response["Error"]["Code"] == "AccessDenied", refused
try:
    s3.put_object(Bucket=bucket, Key="another-agent/probe", Body=b"")
    sys.exit(f"its role wrote {bucket}/another-agent/: not refused")
except e.ClientError as refused:
    assert refused.response["Error"]["Code"] == "AccessDenied", refused
print("its role, from its pod: refused the bucket'"'"'s listing, and another agent'"'"'s part to list and write")' \
    "$SESSIONS"
}

# Stopped: its rule taken away first, then its binding (Auto Mode deletes the target group with it; Terraform's
# destroy then finds it gone), its target group, Deployment and Service. --all: its secret, role, Pod Identity and
# ServiceAccount too, and its images.
down() {
  need aws terraform kubectl
  local all="${1:-}"
  initialized
  if ! made; then
    echo "Nothing of $AGENT on $PLATFORM"
    return
  fi
  cluster_read 2>/dev/null || true
  cluster_known || { echo "No out/cluster.env: where it runs isn't known" >&2; exit 1; }
  variables
  tf destroy -input=false -auto-approve -compact-warnings -target=aws_lb_listener_rule.agent \
    | grep -E '^Destroy|Error' || true
  echo "Removed: its rule (nothing more is sent to it)"
  if kubeconfig; then
    kubectl -n "$NAMESPACE" delete targetgroupbinding,deployment,service,pod --selector "$LABEL" --ignore-not-found \
      --wait
  else
    echo "No cluster $CLUSTER: nothing of it there"
  fi
  if [ "$all" = --all ]; then
    tf destroy -input=false -auto-approve -compact-warnings | grep -E '^Destroy|Error' || true
    kubeconfig 2>/dev/null && kubectl -n "$NAMESPACE" delete serviceaccount --selector "$LABEL" --ignore-not-found
    local tags
    tags="$(images)"
    if [ -n "$tags" ]; then
      # shellcheck disable=SC2046,SC2086  # one argument per image
      aws ecr batch-delete-image --repository-name "${REGISTRY#*/}" --image-ids $(printf 'imageTag=%s ' $tags) \
        >/dev/null && echo "Removed: its images"
    fi
  else
    tf destroy -input=false -auto-approve -compact-warnings -target=aws_lb_target_group.agent \
      | grep -E '^Destroy|Error' || true
    echo "Kept: its secret, role and ServiceAccount (--all removes them, and its images)"
  fi
  echo "Kept: what it kept in the platform's bucket (${SESSIONS%/sessions}/), the owner's to delete"
}

status() {
  need aws terraform
  initialized
  if ! made; then
    echo "Nothing of it made on $PLATFORM"
    return
  fi
  cluster_known || true
  if held aws_lb_listener_rule.agent; then
    echo "way in       $ADDRESS"
  else
    echo "way in       none (down; up.sh makes it again)"
  fi
  if [ -n "${CLUSTER:-}" ] && kubeconfig 2>/dev/null; then
    echo "pods         $(kubectl -n "$NAMESPACE" get pods --selector "$LABEL" --no-headers 2>/dev/null \
      | awk '{print $1" "$3}' | paste -sd, - | sed 's/^$/none/')"
  else
    echo "pods         none (no cluster)"
  fi
  echo "secret       $(tf output -raw secret)"
  echo "role         $(tf output -raw role)"
  echo "images       $(images | wc -l | tr -d ' ') in ${REGISTRY#*/}"
}

removes() {
  local all="${1:-}" one
  initialized
  made || return 0
  cluster_known || true
  held aws_lb_listener_rule.agent && echo "rule         /$AGENT on the platform's listener"
  held aws_lb_target_group.agent && echo "target group $(tf output -raw target_group_arn | sed 's#.*:targetgroup/##')"
  [ -z "${NAMESPACE:-}" ] || echo "in cluster   its binding, Deployment, Service in ${NAMESPACE}"
  if [ "$all" = --all ]; then
    tf state list 2>/dev/null | grep -v '^data\.' | grep -v -e '^aws_lb_listener_rule\.' -e '^aws_lb_target_group\.' \
      | sed 's/^/stack        /'
    [ -z "${NAMESPACE:-}" ] || echo "in cluster   its ServiceAccount in $NAMESPACE"
    for one in $(images); do echo "image        ${REGISTRY#*/}:$one"; done
  fi
}
