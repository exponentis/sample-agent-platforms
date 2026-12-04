#!/usr/bin/env bash
# The platform up on this machine, from nothing: its secrets, its images, its services, the identity provider's scope
# and S3's bucket; then its settings for agents written (platform.env, the contract's platform side) and checked
# against what's there, and stock and a sandbox used as an agent uses them. Every step can be run again.
#
#   bin/up.sh
#
# Some 2 minutes the first time. See the README.
# shellcheck source=bin/lib.sh
. "$(dirname "$0")/lib.sh"
need docker curl openssl ssh-keygen sed
docker compose version >/dev/null 2>&1 || { echo "Docker Compose v2 is needed (and Docker running)" >&2; exit 1; }
start=$(date +%s)

step "1/8 The secrets, in $KEYS_DIR (made once)"
mkdir -p "$KEYS_DIR"
chmod 700 "$KEYS_DIR"
umask 077
if ! made; then
  {
    echo "POSTGRES_PASSWORD=$(openssl rand -hex 24)"
    echo "IDENTITY_ADMIN_PASSWORD=$(openssl rand -hex 24)"
    echo "AGENTS_SECRET=$(openssl rand -hex 24)"
    echo "USER_PASSWORD=$(openssl rand -hex 12)"
    echo "S3_KEY_ID=agents-$(openssl rand -hex 6)"
    echo "S3_SECRET=$(openssl rand -hex 24)"
    echo "SANDBOX_MAKER_KEY=$(openssl rand -hex 32)"
  } > "$SECRETS.new"
  mv "$SECRETS.new" "$SECRETS"
  echo "Made: the databases', the identity provider's admin's, the agents' client's, the test people's, S3's, the maker's"
fi
[ -f "$KEYS_DIR/sandbox_host" ] || ssh-keygen -q -t ed25519 -N '' -C sandbox -f "$KEYS_DIR/sandbox_host"
[ -f "$KEYS_DIR/sandbox_agents" ] || ssh-keygen -q -t ed25519 -N '' -C agents -f "$KEYS_DIR/sandbox_agents"
secrets
# The realm Keycloak imports at its first start, and S3's identity, written from the secrets (0600).
sed -e "s#__REALM__#$NAME#g" -e "s#__NAME__#$NAME#g" -e "s#__CLIENT_URL__#${CLIENT_URL%/}#g" \
    -e "s#__AGENTS_SECRET__#$AGENTS_SECRET#" -e "s#__USER_PASSWORD__#$USER_PASSWORD#" \
    "$ROOT/identity/realm.json.tmpl" > "$KEYS_DIR/realm.json"
printf '{"identities": [{"name": "agents", "actions": ["Read:%s", "Write:%s", "List:%s", "Tagging:%s"], "credentials": [{"accessKey": "%s", "secretKey": "%s"}]}]}\n' \
  "$BUCKET" "$BUCKET" "$BUCKET" "$BUCKET" "$S3_KEY_ID" "$S3_SECRET" > "$KEYS_DIR/s3.json"
umask 022

step "2/8 The images"
for image in stock sandbox sandbox-maker; do
  docker build --quiet --tag "$NAME-$image:local" "$ROOT/images/$image" >/dev/null
  echo "$NAME-$image:local"
done

step "3/8 The sandboxes' network, $NAME""_sandbox"
docker network inspect "${NAME}_sandbox" >/dev/null 2>&1 || docker network create "${NAME}_sandbox" >/dev/null
echo "there"

step "4/8 The services, each waited on till it's healthy"
compose up --detach --wait

step "5/8 The identity provider's scope, stock/call, for the agents' client; the test people"
# An import that names a scope drops Keycloak's built-in ones, so it's made after, by Keycloak's admin CLI in its
# container; the admin's password handed by name (KC_CLI_PASSWORD), on no command line.
kcadm() { KC_CLI_PASSWORD="$IDENTITY_ADMIN_PASSWORD" compose exec -T -e KC_CLI_PASSWORD identity /opt/keycloak/bin/kcadm.sh "$@"; }
kcadm config credentials --server "http://localhost:$IDENTITY_PORT" --realm master --user admin >/dev/null
scope="$(kcadm get client-scopes -r "$NAME" --fields id,name --format csv --noquotes | awk -F, '$2 == "stock/call" {print $1}')"
if [ -z "$scope" ]; then
  scope="$(kcadm create client-scopes -r "$NAME" -i -s name=stock/call -s protocol=openid-connect \
    -s 'attributes."include.in.token.scope"=true' -s 'attributes."display.on.consent.screen"=false')"
  printf '%s' '{"name": "stock audience", "protocol": "openid-connect", "protocolMapper": "oidc-audience-mapper",
    "config": {"included.client.audience": "stock", "access.token.claim": "true", "id.token.claim": "false",
    "introspection.token.claim": "true"}}' \
    | kcadm create "client-scopes/$scope/protocol-mappers/models" -r "$NAME" -f - >/dev/null
  echo "made"
else
  echo "there"
fi
agents="$(kcadm get clients -r "$NAME" -q "clientId=$NAME-agents" --fields id --format csv --noquotes)"
kcadm update "clients/$agents/optional-client-scopes/$scope" -r "$NAME" >/dev/null
# The test people, pat and sam (the tests' password, both): in the realm's import; one missing from a realm imported
# before it was there is made here, its password on kcadm's stdin, on no command line.
for person in pat sam; do
  if [ -n "$(kcadm get users -r "$NAME" -q "username=$person" -q exact=true --fields id --format csv --noquotes)" ]; then
    echo "$person: there"
  else
    printf '%s' "$USER_PASSWORD" | python3 -I -c 'import json, sys
name = sys.argv[1]
print(json.dumps({"username": name, "enabled": True, "emailVerified": True, "email": f"{name}@example.test",
                  "firstName": name.capitalize(), "lastName": "Tester",
                  "credentials": [{"type": "password", "value": sys.stdin.read(), "temporary": False}]}))' "$person" \
      | kcadm create users -r "$NAME" -f - >/dev/null
    echo "$person: made"
  fi
done

step "6/8 S3's bucket, $BUCKET"
if grep -q "^  ${BUCKET}[[:space:]]" <<<"$(compose exec -T objects weed shell <<<"s3.bucket.list")"; then
  echo "there"
else
  compose exec -T objects weed shell <<<"s3.bucket.create -name $BUCKET" >/dev/null
  echo "made"
fi

step "7/8 The platform's settings, $SETTINGS"
# What the platform offers agents, in the contract's names (../CONTRACT.md): written from deploy.env and what's
# made, every time. No secret in it: a secret is named where an agent finds it (env:NAME). A slot this platform
# doesn't fill has no setting, so an agent needing it is refused by the contract.
cat > "$SETTINGS.new" <<EOF
# deploy-local's platform settings, written by bin/up.sh: the contract's platform side (../CONTRACT.md).
PLATFORM__NAME=$NAME
PLATFORM__NETWORK=${NAME}_default

IDENTITY__ISSUER=$ISSUER
IDENTITY__JWKS=$ISSUER/protocol/openid-connect/certs
IDENTITY__AUDIENCE=$NAME-agents
IDENTITY__USER_CLAIM=sub

INGRESS__KIND=port
INGRESS__HOST=127.0.0.1
INGRESS__ORIGINS=$(origin "$CLIENT_URL")
AGENTS__PORT=8080
LIFECYCLE__GRACE_S=8

OBJECTS__ENDPOINT=http://objects.localhost:$OBJECTS_PORT
OBJECTS__REGION=us-east-1
OBJECTS__CREDENTIALS=keys
STORES__SESSIONS__S3=s3://$BUCKET
STORES__WORKSPACES__S3=s3://$BUCKET

MODELS__ANTHROPIC__PROVIDER=anthropic
MODELS__ANTHROPIC__CREDENTIALS=keys
MODELS__ANTHROPIC__ALLOWED=$MODELS_ALLOWED
MODELS__DEFAULT__ACCESS=anthropic
MODELS__DEFAULT__ID=$MODEL_DEFAULT

DATABASE__ENDPOINT=postgresql://postgres:5432
DATABASE__CREDENTIALS=keys

# Additions, beyond the contract (../CONTRACT.md, Additions): no need of an agent's is matched to them yet; an
# agent using one is given their secrets by its own deploy, by these names.
TOOLS__STOCK__URL=http://stock:8001/mcp
TOOLS__STOCK__SCOPE=stock/call
TOOLS__STOCK__CLIENT=$NAME-agents
TOOLS__STOCK__CREDENTIALS=env:AGENTS_SECRET
SANDBOXES__URL=http://sandbox:8080
SANDBOXES__NETWORK=${NAME}_sandbox
SANDBOXES__CREDENTIALS=env:SANDBOX_MAKER_KEY
SANDBOXES__SSH_KEY=env:SANDBOX_SSH_KEY
SANDBOXES__HOST_KEY=$(cut -d' ' -f1,2 "$KEYS_DIR/sandbox_host.pub")
EOF
mv "$SETTINGS.new" "$SETTINGS"
echo "written"

step "8/8 The platform checked: its settings against what's there, stock called as an agent calls it, a sandbox"
"$ROOT/bin/check.sh"

echo
echo "The platform is up ($(( $(date +%s) - start )) s)."
echo "Settings: $SETTINGS"
echo "Issuer:  $ISSUER"
echo "S3:      http://objects.localhost:$OBJECTS_PORT (bucket $BUCKET)"
echo "Agents join the networks ${NAME}_default (stock, postgres, objects, identity) and ${NAME}_sandbox (the maker)."
