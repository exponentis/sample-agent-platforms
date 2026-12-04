# A sandbox reached by ssh (the README): Debian's OpenSSH server, letting in one user, `agent`, by key alone,
# who works in /workspace. It holds no key: they're given in its environment and written as it starts (sshd.sh).
# Its shell sees nothing of the agents' (their model's key, their role): only what's sent to it.
#
#   built and pushed by bin/up.sh (images/sandbox)
FROM python:3.11-slim-trixie@sha256:673719e071ecf27434fd2635bbd8d00f49f4fdd81f243143438a42ced8bedf60
RUN apt-get update && apt-get install -y --no-install-recommends openssh-server && rm -rf /var/lib/apt/lists/* \
    && rm -f /etc/ssh/ssh_host_* \
    && useradd --create-home --shell /bin/bash agent && usermod --password '*' agent \
    && install -d -o agent -g agent /workspace && install -d /run/sshd
COPY sshd.sh /usr/local/bin/sshd.sh
EXPOSE 22
CMD ["sshd.sh"]
