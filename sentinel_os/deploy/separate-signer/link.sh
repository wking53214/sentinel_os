#!/usr/bin/env bash
# On the writer machine. Holds the other end: a local socket at the usual place
# that leads to SIGNET's on the signer machine. The worker notices no
# difference, and still checks every signature against the registry itself, so
# this link can lose a signature and cannot make one.
#
#   link.sh keygen    make this machine's key and print the half to hand over
#   link.sh           connect; needs SIGNER_HOST and SIGNER_HOST_KEY
set -eu
home=/var/lib/signet-link
if [ "${1:-}" = keygen ]; then
  [ -s "$home/id_ed25519" ] || ssh-keygen -q -t ed25519 -N "" -C "${SIGNER_ACCOUNT:-ledger-worker}" -f "$home/id_ed25519"
  cat "$home/id_ed25519.pub"
  exit 0
fi
: "${SIGNER_HOST:?the signer machine}" "${SIGNER_HOST_KEY:?the key its gate printed, for example: ssh-ed25519 AAAA...}"
port="${SIGNER_PORT:-2222}"
umask 077
printf '[%s]:%s %s\n' "$SIGNER_HOST" "$port" "$SIGNER_HOST_KEY" > "$home/known_hosts"
there=(-F none -i "$home/id_ed25519" -p "$port" -l "${SIGNER_ACCOUNT:-ledger-worker}" -T
  -o UserKnownHostsFile="$home/known_hosts" -o GlobalKnownHostsFile=/dev/null -o StrictHostKeyChecking=yes
  -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=5 -o ServerAliveCountMax=2)
rm -f /run/signet/signet.sock "$home/wire"
# One connection, kept open; each request to SIGNET is a session on it.
ssh "${there[@]}" -M -S "$home/wire" -N "$SIGNER_HOST" & wire=$!
trap 'rm -f /run/signet/signet.sock; kill $(jobs -p) 2>/dev/null' EXIT
trap 'exit 0' TERM INT
until [ -S "$home/wire" ]; do kill -0 "$wire"; sleep 0.2; done
socat UNIX-LISTEN:/run/signet/signet.sock,fork,unlink-early,mode=0666,max-children=16 \
  EXEC:"ssh -F none -S $home/wire -o ProxyCommand=false -T $SIGNER_HOST" &
wait -n   # either end gone: the socket goes too, and whoever started this starts it again
exit 1
