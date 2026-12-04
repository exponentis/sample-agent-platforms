#!/usr/bin/env bash
# The platform up on this machine, from nothing: its secrets, its images, its services, the identity provider's scope
# and S3's bucket; then stock called as an agent calls it. Every step can be run again.
#
#   bin/up.sh
#
# Some 2 minutes the first time. See the README.
# shellcheck source=bin/lib.sh
. "$(dirname "$0")/lib.sh"
need docker curl openssl ssh-keygen sed
docker compose version >/dev/null 2>&1 || { echo "Docker Compose v2 is needed (and Docker running)" >&2; exit 1; }
start=$(date +%s)

step "1/7 The secrets, in $KEYS_DIR (made once)"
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
  echo "Made: the databases', the identity provider's admin's, the agents' client's, pat's, S3's, the maker's"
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

step "2/7 The images"
for image in stock sandbox sandbox-maker; do
  docker build --quiet --tag "$NAME-$image:local" "$ROOT/images/$image" >/dev/null
  echo "$NAME-$image:local"
done

step "3/7 The sandboxes' network, $NAME""_sandbox"
docker network inspect "${NAME}_sandbox" >/dev/null 2>&1 || docker network create "${NAME}_sandbox" >/dev/null
echo "there"

step "4/7 The services, each waited on till it's healthy"
compose up --detach --wait

step "5/7 The identity provider's scope, stock/call, for the agents' client"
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

step "6/7 S3's bucket, $BUCKET"
if compose exec -T objects weed shell <<<"s3.bucket.list" | grep -q "^  ${BUCKET}[[:space:]]"; then
  echo "there"
else
  compose exec -T objects weed shell <<<"s3.bucket.create -name $BUCKET" >/dev/null
  echo "made"
fi

step "7/7 stock called as an agent calls it"
"$ROOT/bin/check.sh"

echo
echo "The platform is up ($(( $(date +%s) - start )) s)."
echo "Issuer:  $ISSUER"
echo "S3:      http://objects.localhost:$OBJECTS_PORT (bucket $BUCKET)"
echo "Agents join the networks ${NAME}_default (stock, postgres, objects, identity) and ${NAME}_sandbox (the maker)."
