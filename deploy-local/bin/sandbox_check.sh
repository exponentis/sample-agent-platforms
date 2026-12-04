#!/bin/sh
# A session's sandbox made, reached and removed, as an agent's run does (run by check.sh in a throwaway container of
# the sandbox image on the sandboxes' network): the maker asked for one (at SANDBOX_URL, its key SANDBOX_MAKER_KEY,
# both from the environment), ssh'd into with the agents' key (/key), its host key checked against the platform's
# (/host.pub), then deleted with its volume. NAME: the sandbox's session name, s- and 32 hex digits.
set -eu
asked() { # method, path: the maker's answer
  python3 - "$1" "$2" <<'PY'
import json, os, sys, urllib.request
asked = urllib.request.Request(os.environ["SANDBOX_URL"] + sys.argv[2], method=sys.argv[1], data=b"",
                               headers={"Authorization": "Bearer " + os.environ["SANDBOX_MAKER_KEY"]})
with urllib.request.urlopen(asked, timeout=330) as said:
    print(json.load(said).get("host", ""))
PY
}
address="$(asked POST "/sandboxes/$SESSION")"
host="${address#*@}"
umask 077
mkdir -p /tmp/ssh
cp /key /tmp/ssh/key
printf '%s %s\n' "$host" "$(cut -d' ' -f1,2 /host.pub)" > /tmp/ssh/known_hosts
ssh -i /tmp/ssh/key -o UserKnownHostsFile=/tmp/ssh/known_hosts -o StrictHostKeyChecking=yes -o BatchMode=yes \
  "$address" 'echo "sandbox: $(whoami) in $(pwd), /workspace $(stat -c %U /workspace)"'
asked DELETE "/sandboxes/$SESSION" >/dev/null
echo "sandbox: removed"
