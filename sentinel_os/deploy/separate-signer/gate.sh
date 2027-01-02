#!/bin/sh
# On the signer machine. Makes this door's own key once, says what it is, and
# opens. That key goes to the writer machine by hand: it is how the writer
# knows it is talking to this signer and not to somebody in between.
set -eu
key=/etc/signet-gate/host_ed25519
[ -s "$key" ] || ssh-keygen -q -t ed25519 -N "" -C sentinel-signer -f "$key"
echo "this signer's key: $(cut -d' ' -f1,2 "$key.pub")"
exec /usr/sbin/sshd -D -e -f /opt/separate-signer/sshd_config
