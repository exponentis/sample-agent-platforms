#!/usr/bin/env bash
# The EKS platform up, from nothing: the foundation, the identity provider, the images, the cluster, and what runs
# in it. Every step can be run again: an up that stopped part way is finished by running it again.
#
#   bin/up.sh
#
# Some 20-25 minutes the first time (the cluster alone some 15). See the README.
# shellcheck source=bin/lib.sh
. "$(dirname "$0")/lib.sh"
need aws terraform kubectl docker ssh-keygen
docker buildx version >/dev/null 2>&1 || { echo "Docker's buildx is needed (and Docker running)" >&2; exit 1; }
aws sts get-caller-identity >/dev/null || { echo "The AWS CLI isn't signed in" >&2; exit 1; }
start=$(date +%s)

step "1/11 The foundation: repositories, network, the Postgres group"
tf foundation init -input=false >/dev/null
tf foundation apply -input=false -auto-approve

step "2/11 The identity provider"
if [ "$IDENTITY" = cognito ]; then
  tf identity init -input=false >/dev/null
  tf identity apply -input=false -auto-approve
  chmod 600 "$ROOT"/identity/terraform.tfstate* # it holds the agents' client secret
else
  echo "Your own: $ISSUER"
fi

step "3/11 The images, for amd64 and arm64"
stock_repository="$(tf foundation output -raw stock_repository)"
registry="${stock_repository%%/*}"
aws ecr get-login-password | docker login --username AWS --password-stdin "$registry" >/dev/null
docker buildx inspect deploy-eks >/dev/null 2>&1 \
  || docker buildx create --name deploy-eks --driver docker-container >/dev/null
build() { # an image, built and pushed unless its tag is there already
  local image=$1 tag=$2 repository
  repository="$(tf foundation output -raw "${image}_repository")"
  if aws ecr describe-images --repository-name "$NAME-$image" --image-ids imageTag="$tag" >/dev/null 2>&1; then
    echo "$NAME-$image:$tag is pushed already"
  else
    docker buildx build --builder deploy-eks --platform linux/amd64,linux/arm64 -t "$repository:$tag" --push \
      "$ROOT/images/$image"
  fi
}
build stock "$STOCK_TAG"
build sandbox "$SANDBOX_TAG"

step "4/11 The sandbox's ssh keys, in $KEYS"
mkdir -p "$KEYS"
chmod 700 "$KEYS"
[ -f "$KEYS/sandbox_host" ] || ssh-keygen -q -t ed25519 -N '' -C sandbox -f "$KEYS/sandbox_host"
[ -f "$KEYS/sandbox_agents" ] || ssh-keygen -q -t ed25519 -N '' -C agents -f "$KEYS/sandbox_agents"
echo "The sandbox's own (sandbox_host) and the agents' (sandbox_agents)"

step "5/11 The cluster and what's around it (some 15 minutes the first time)"
platform_vars
tf platform init -input=false >/dev/null
tf platform apply -input=false -auto-approve

step "6/11 kubectl's configuration, out/kubeconfig"
kubeconfig || { echo "No cluster $PREFIX" >&2; exit 1; }
kubectl get namespace default >/dev/null

step "7/11 Storage classes, and network policies enforced"
kubectl apply -f "$OUT/k8s/storage.yaml" -f "$OUT/k8s/network-policy.yaml"

step "8/11 KEDA and agent-sandbox, from k8s/vendor (checked against SHA256SUMS)"
(
  cd "$ROOT/k8s/vendor" || exit 1
  if command -v sha256sum >/dev/null; then sha256sum --check --quiet SHA256SUMS; else shasum -a 256 --check --quiet SHA256SUMS; fi
)
kubectl apply --server-side --force-conflicts -f "$ROOT/k8s/vendor/keda-2.21.0.yaml" >/dev/null
kubectl wait --for=condition=established --timeout=600s crd/scaledobjects.keda.sh crd/triggerauthentications.keda.sh
for deployment in keda-operator keda-metrics-apiserver keda-admission; do
  kubectl -n keda rollout status "deployment/$deployment" --timeout=600s
done
kubectl apply --server-side --force-conflicts -f "$ROOT/k8s/vendor/agent-sandbox-1.0.11.yaml" \
  -f "$ROOT/k8s/vendor/agent-sandbox-extensions-1.0.11.yaml" >/dev/null
kubectl wait --for=condition=established --timeout=600s crd/sandboxes.agents.x-k8s.io \
  crd/sandboxtemplates.extensions.agents.x-k8s.io
kubectl -n agent-sandbox-system rollout status deployment/agent-sandbox-controller --timeout=600s

step "9/11 The sandbox's template, its Secret, and the services"
kubectl apply -f "$OUT/k8s/sessions.yaml"
kubectl create secret generic "$PREFIX-env" --namespace "$PREFIX-sandbox" \
    --from-file=SANDBOX_HOST_KEY="$KEYS/sandbox_host" \
    --from-file=SANDBOX_AUTHORIZED_KEYS="$KEYS/sandbox_agents.pub" --dry-run=client --output yaml \
  | kubectl label --local --filename - "app.kubernetes.io/part-of=$PREFIX" --output yaml \
  | kubectl apply --filename - >/dev/null
echo "secret/$PREFIX-env in $PREFIX-sandbox"
kubectl apply -f "$OUT/k8s/services.yaml"
for deployment in stock traces; do
  kubectl rollout status "deployment/$deployment" --timeout=600s
done

step "10/11 Each pod given its role by Pod Identity"
# A pod made in the seconds before its Pod Identity association took effect has no credentials: restarted, once.
bare() { # the services with a running pod that has no credentials
  local deployment
  for deployment in stock traces; do
    kubectl get pods --selector "app.kubernetes.io/name=$deployment,app.kubernetes.io/part-of=$PREFIX" --output \
      jsonpath='{range .items[*]}{.metadata.deletionTimestamp}{"|"}{.spec.containers[*].env[*].name}{"\n"}{end}' \
      | awk -F'|' '$0 != "" && $1 == "" && $2 !~ /AWS_CONTAINER_CREDENTIALS_FULL_URI/ {bare = 1} END {exit !bare}' \
      && echo "$deployment" # awk reads all it's given, so kubectl is never cut off mid-write (grep -q could)
  done
  return 0
}
missing="$(bare)"
if [ -n "$missing" ]; then
  for deployment in $missing; do
    echo "$deployment: no credentials, restarted"
    kubectl rollout restart "deployment/$deployment"
    kubectl rollout status "deployment/$deployment" --timeout=600s
  done
  missing="$(bare)"
  [ -z "$missing" ] || { echo "Still no credentials: $missing (Pod Identity's association)" >&2; exit 1; }
fi
echo "stock and traces have their role's credentials"

step "11/11 Checked as an agent uses it: stock with a token, a session's sandbox (bin/check.sh)"
"$ROOT/bin/check.sh"

echo
echo "The platform is up ($(( $(date +%s) - start )) s)."
echo "The way in: $(tf platform output -raw way_in)"
echo "kubectl:    export KUBECONFIG=$KUBECONFIG"
