#!/bin/sh
# The sandbox's ssh server. SSH_HOST_KEY: its own private key, which it proves it's itself by (a secret, that the
# agents know the public half of); SSH_AUTHORIZED_KEYS: the public keys it lets in, as `agent`. Neither stays in its
# environment. /workspace is agent's, a volume mounted there too (a claim on Kubernetes starts out root's); then sshd,
# in the foreground, its log on stderr.
set -eu
umask 077
printf '%s\n' "${SSH_HOST_KEY:?the host key of the sandbox}" > /etc/ssh/sandbox_host_key
install -d -o agent -g agent -m 700 /home/agent/.ssh
printf '%s\n' "${SSH_AUTHORIZED_KEYS:?the keys it lets in}" > /home/agent/.ssh/authorized_keys
chown agent:agent /home/agent/.ssh/authorized_keys
unset SSH_HOST_KEY SSH_AUTHORIZED_KEYS
chown agent:agent /workspace
exec /usr/sbin/sshd -D -e -h /etc/ssh/sandbox_host_key -o AllowUsers=agent -o PermitRootLogin=no \
    -o PasswordAuthentication=no -o KbdInteractiveAuthentication=no -o AuthenticationMethods=publickey \
    -o AllowTcpForwarding=no -o AllowStreamLocalForwarding=no -o X11Forwarding=no -o AllowAgentForwarding=no \
    -o PermitTunnel=no -o PermitUserEnvironment=no -o PermitUserRC=no
