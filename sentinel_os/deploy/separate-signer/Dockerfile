# Both ends of the one wire between the machine that writes the ledger and the
# machine that signs it: an SSH server that can do nothing but pass a
# connection to SIGNET's socket, and the SSH client that holds the other end.
FROM ubuntu:24.04

RUN apt-get update && apt-get install -y --no-install-recommends openssh-client openssh-server socat \
    && rm -rf /var/lib/apt/lists/* /etc/ssh/ssh_host_*

# The account numbers SIGNET's config names (scripts/setup_signet.py). A
# password of "*" matches nothing and, unlike "!", does not lock out a key. The
# shell is what starts the one command sshd_config allows.
RUN userdel --remove ubuntu \
    && useradd --no-create-home --home-dir / --shell /bin/sh --password '*' --uid 1000 ledger-worker \
    && useradd --no-create-home --home-dir / --shell /bin/sh --password '*' --uid 1002 ledger-people \
    && useradd --create-home --uid 1001 link \
    && install -d -m 0755 /run/sshd /etc/signet-gate /etc/signet-gate/accounts \
    && install -d -o link -g link -m 0755 /run/signet \
    && install -d -o link -g link -m 0700 /var/lib/signet-link

COPY sshd_config gate.sh link.sh /opt/separate-signer/
CMD ["bash", "/opt/separate-signer/link.sh"]
