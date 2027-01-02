#!/usr/bin/env bash
# Run the two-machine arrangement (deploy/separate-signer) for real, with root on the writer machine as the attacker.
#
#   scripts/check_separate_signer.sh     (needs Docker with compose v2.24 or later)
#
# For CI and a developer's machine. Here both "machines" are sets of containers on one host that share no file and meet
# only at the gate's port. That proves what crosses the wire and what does not. It cannot prove that two real machines
# have two administrators; only whoever sets them up can.
set -euo pipefail
cd "$(dirname "$0")/.."

for real in ../ledger_data .env; do
  [ -e "$real" ] && { echo "refused: $real exists; this check is for a clean checkout"; exit 2; }
done
secret() { od -An -N24 -tx1 /dev/urandom | tr -d ' \n'; }
fail() { echo "FAIL: $1"; exit 1; }
refused() { # what it is, what it must say, then the command
  local what="$1" says="$2" out; shift 2
  if out="$("$@" 2>&1)"; then echo "$out"; fail "$what was not refused"; fi
  grep -qE "$says" <<<"$out" || { echo "$out" | tail -5; fail "$what failed for another reason than expected"; }
  echo "refused: $what"
}
export SIGNER_LISTEN=127.0.0.1:22220 SIGNER_PORT=22220 SIGNER_HOST=signer.test SIGNER_HOST_KEY=none
POSTGRES_PASSWORD="$(secret)"; RUNTIME="$(secret)"
(umask 077; printf '%s=%s\n' POSTGRES_PASSWORD "$POSTGRES_PASSWORD" ICEBERG_LEDGER_RUNTIME_PASSWORD "$RUNTIME" \
  ICEBERG_API_KEYS "$(secret):check" > .env)
# Here the two meet on this host's own network; on two machines SIGNER_HOST is simply the other one.
only_here="$(mktemp)"; cat > "$only_here" <<'Y'
services:
  signet: {network_mode: host, extra_hosts: ["signer.test:127.0.0.1"]}
Y
signer() { docker compose -p signer-check -f deploy/separate-signer/signer.yml ${EXTRA_SIGNER_FILE:+-f "$EXTRA_SIGNER_FILE"} "$@"; }
writer() { docker compose -p writer-check -f docker-compose.yml -f deploy/separate-signer/writer.yml \
  ${EXTRA_COMPOSE_FILE:+-f "$EXTRA_COMPOSE_FILE"} -f "$only_here" "$@"; }
cleanup() {
  code=$?
  [ "$code" = 0 ] || { writer logs --tail 20 worker signet || true; signer logs --tail 30 || true; }
  docker rm -f people-link >/dev/null 2>&1 || true
  writer --profile bootstrap down --volumes --remove-orphans >/dev/null 2>&1 || true
  signer --profile bootstrap down --volumes --remove-orphans >/dev/null 2>&1 || true
  docker volume rm people-check-link people-check-socket >/dev/null 2>&1 || true
  docker run --rm -v "$(cd .. && pwd):/parent" postgres:15-alpine rm -rf /parent/ledger_data || true
  rm -f .env "$only_here"
  exit "$code"
}
trap cleanup EXIT
owner() { writer exec -T ledger psql -v ON_ERROR_STOP=1 -U iceberg -d iceberg_ledger -qAt -c "$1"; }
ledger_py() { # a few lines against the ledger, with what the worker holds
  writer exec -T worker python3 -c "
import os
from governance.ledger_postgres import PostgreSQLLedger
ledger = PostgreSQLLedger(host='ledger', dbname='iceberg_ledger', user='ledger_reader',
                          password=os.environ['ICEBERG_LEDGER_RUNTIME_PASSWORD'])
$1"; }
ingest() { ledger_py "ledger.record_contract_ingest('c:1', 'acme', '$1', 'records', '2027-01-01T00:00:00+00:00')"; }
worker_runs() {
  for _ in $(seq 30); do writer logs worker 2>&1 | grep -q "Worker starting" && return 0; sleep 1; done; return 1
}

signer --profile bootstrap build --quiet & one=$!
writer --profile bootstrap build --quiet worker ledger-bootstrap signet & two=$!
wait "$one"; wait "$two"

echo "== 0. The signer machine sets itself up; the writer machine gets three public things from it"
setup="$(signer run --rm signet-setup --ledger two-machines)" || { echo "$setup"; fail "signet-setup"; }
sed -nE 's/^ *"(ICEBERG_LEDGER_SIGNET_[A-Z_]+)": "([0-9a-f]+)",?$/\1=\2/p' <<<"$setup" >> .env
# A source is registered while the root key is at hand. Its own key would be made on its own machine; here it is thrown away.
register='set -e; python3 scripts/evidence_source.py keygen --keys-dir /tmp/source --key-id bank-1 > /tmp/made
  python3 scripts/evidence_source.py register --registry /var/lib/signet-public/registry.json --root-dir /var/lib/signet-root \
    --source core_banking --role observer --key-id bank-1 --current-version 1 \
    --public-key "$(sed -nE "s/.*\"public_key\": \"([0-9a-f]+)\".*/\1/p" /tmp/made)"'
signer run --rm -T --entrypoint sh signet-setup -c "$register" >/dev/null || fail "a source could not be registered"
sed -i 's/^ICEBERG_LEDGER_SIGNET_MIN_VERSION=.*/ICEBERG_LEDGER_SIGNET_MIN_VERSION=2/' .env
signer run --rm --entrypoint rm signet-setup /var/lib/signet-root/root-1.key
signer up -d --wait signet gate
SIGNER_HOST_KEY="$(signer exec -T gate cut -d' ' -f1,2 /etc/signet-gate/host_ed25519.pub)"; export SIGNER_HOST_KEY
admit() { signer exec -T gate sh -c "umask 022; cat > /etc/signet-gate/accounts/$1"; }
writer run --rm -T --no-deps --entrypoint bash signet /opt/separate-signer/link.sh keygen | admit ledger-worker
registry="$(signer run --rm -T --entrypoint cat signet-setup /var/lib/signet-public/registry.json)"
writer run --rm -T --no-deps --user 0 --entrypoint sh -v writer-check_signet_public:/p worker -c "cat > /p/registry.json" <<<"$registry"

echo "== 1. The worker runs and signs, over the link, once a person has required signed cases from a machine of their own"
writer up -d --wait ledger redis signet
writer run --rm ledger-bootstrap | grep '"result": "ready"' || fail "bootstrap"
refused "a worker before anybody required signed cases" "nobody has required" writer run --rm -T --no-deps worker
docker run --rm --user 1001 -v people-check-link:/var/lib/signet-link -e SIGNER_ACCOUNT=ledger-people writer-check-signet \
  bash /opt/separate-signer/link.sh keygen | admit ledger-people
docker run -d --name people-link --network host --add-host signer.test:127.0.0.1 --user 1001 \
  -v people-check-link:/var/lib/signet-link -v people-check-socket:/run/signet -e SIGNER_ACCOUNT=ledger-people \
  -e SIGNER_HOST -e SIGNER_PORT -e SIGNER_HOST_KEY writer-check-signet >/dev/null
for _ in $(seq 20); do docker exec people-link test -S /run/signet/signet.sock && break; sleep 0.5; done
writer run --rm --no-deps --user operator -v people-check-socket:/run/signet worker \
  python3 scripts/record_floor_policy.py --floor source --level enforced --by Dana || fail "a person could not require signed cases"
writer up -d worker; worker_runs || fail "the worker did not start"
ingest I-1
writer exec -T worker python3 scripts/verify_ledger.py || fail "the ledger does not verify"

echo "== 2. Root on the writer machine, with every file there, has no way to a key"
volumes="$(docker volume ls -q --filter label=com.docker.compose.project=writer-check)"
mounts=(); for v in $volumes; do mounts+=(-v "$v:/m/$v:ro"); done
if docker run --rm --user 0 "${mounts[@]}" --entrypoint grep writer-check-worker -rlqs "^signet-key/1$" /m; then
  fail "a signing key is on the writer machine"
fi
echo "no signing key in: $(tr '\n' ' ' <<<"$volumes")"
link() { docker run --rm --user 0 --network host --add-host signer.test:127.0.0.1 -v writer-check_signet_link:/var/lib/signet-link \
  --entrypoint timeout writer-check-signet 15 "$@"; }
via=(ssh -F none -i /var/lib/signet-link/id_ed25519 -p 22220 -o BatchMode=yes -o ExitOnForwardFailure=yes
     -o UserKnownHostsFile=/var/lib/signet-link/known_hosts -o StrictHostKeyChecking=yes -o IdentitiesOnly=yes)
at=ledger-worker@signer.test
# Any command becomes the one the gate allows, so what has to be absent is its effect.
if link "${via[@]}" "$at" "id; cat /etc/passwd" </dev/null 2>&1 | grep -aE "uid=|root:"; then fail "a command ran on the signer machine"; fi
echo "no effect: a command on the signer machine"
refused "a file copy" "refused|failed|closed|too long" link sftp -F none -i /var/lib/signet-link/id_ed25519 -P 22220 \
  -o BatchMode=yes -o UserKnownHostsFile=/var/lib/signet-link/known_hosts "$at"
refused "a port back into the writer's machine" "forwarding failed|refused|prohibited" link "${via[@]}" -N -R 9999:127.0.0.1:22 "$at"
refused "a way through to another host" "administratively prohibited|refused|failed" link "${via[@]}" -W 127.0.0.1:2222 "$at"
refused "the same key in a person's name" "Permission denied" link "${via[@]}" -N ledger-people@signer.test
refused "the same key as root" "Permission denied" link "${via[@]}" -N root@signer.test
refused "a key nobody admitted" "Permission denied" link sh -c "ssh-keygen -q -t ed25519 -N '' -f /tmp/k &&
  ssh -F none -i /tmp/k -p 22220 -o BatchMode=yes -o IdentitiesOnly=yes -o UserKnownHostsFile=/var/lib/signet-link/known_hosts -N $at"
refused "a signer that is not the one it was told of" "Host key verification failed" link sh -c "
  echo '[signer.test]:22220 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAB' > /tmp/h &&
  ssh -F none -i /var/lib/signet-link/id_ed25519 -p 22220 -o BatchMode=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile=/tmp/h -N $at"

echo "== 3. Nor to a person's signature, though it can ask for as many of its own as it likes"
writer exec -T --user 0 worker python3 - <<'PY' || fail "SIGNET signed for the wrong account"
from signet.client import SignetRefused, request
sock = "/run/signet/signet.sock"
print("signed for the worker:", len(request(sock, "sentinel-ledger-row", b"sentinel-ledger-row/1 two-machines\n{}")[0]), "bytes")
for purpose, label in (("sentinel-ledger-person", b"sentinel-ledger-person/1 two-machines\n{}"),
                       ("sentinel-ledger-row", b"sentinel-ledger-row/1 another-ledger\n{}")):
    try:
        request(sock, purpose, label)
    except SignetRefused as exc:
        print("refused:", exc)
    else:
        raise SystemExit(f"it signed {label!r}")
PY

echo "== 4. History cut short on the writer machine, with its anchor: nothing there can tell, the signer's log can"
writer cp worker:/var/lib/sentinel/anchor/ledger.anchor "$only_here.anchor" >/dev/null 2>&1
ingest I-2
owner "ALTER TABLE ledger_entries DISABLE TRIGGER ALL; DELETE FROM ledger_entries WHERE data->>'ingest_id' = 'I-2';
       ALTER TABLE ledger_entries ENABLE TRIGGER ALL"
[ "$(owner "SELECT count(*) FROM ledger_entries WHERE data->>'ingest_id' = 'I-2'")" = 0 ] || fail "the attack did not run"
writer exec -T --user 0 worker sh -c "cat > /var/lib/sentinel/anchor/ledger.anchor" < "$only_here.anchor"; rm -f "$only_here.anchor"
writer exec -T worker python3 scripts/verify_ledger.py && echo "as expected, the writer machine alone sees nothing wrong" \
  || echo "the writer machine's own check noticed as well"
writer exec -T worker sh -c "cd /tmp && python3 /app/scripts/export_ledger.py --out /tmp/e.json >/dev/null 2>&1; cat /tmp/e.json" > "$only_here.json"
list="$(docker run --rm -i --network none -v "$PWD/../tools:/tools:ro" -v "$PWD:/sentinel_os:ro" -v "$only_here.json:/e.json:ro" \
  -v writer-check_signet_public:/p:ro --user 0 \
  -e "ICEBERG_LEDGER_SIGNET_MIN_VERSION=$(sed -n 's/^ICEBERG_LEDGER_SIGNET_MIN_VERSION=//p' .env)" --entrypoint python3 writer-check-worker /tools/signed_digests.py --export /e.json \
  --signet-registry /p/registry.json --signet-root-key "$(sed -n 's/^ICEBERG_LEDGER_SIGNET_ROOT_KEY=//p' .env)")"
rm -f "$only_here.json"
[ -n "$list" ] || fail "no list of signed rows"
if out="$(docker run --rm -i -v signer-check_signet_private:/var/lib/signet:ro --user 1001 --network none --entrypoint sh signer-check-signet \
     -c "cat > /tmp/list; python3 -m signet match-log --log /var/lib/signet/signatures.log --purpose sentinel-ledger-row --list /tmp/list" \
     <<<"$list" 2>&1)"; then
  echo "$out"; fail "the signer's log did not show the row that was cut"
fi
echo "$out" | tail -3

echo "== 5. A person signs from a machine of their own, with a key the writer machine never had"
floor=(python3 scripts/record_floor_policy.py --floor lens --level enforced --by Dana)
refused "what a person did, from the writer machine" "not-allowed|no signature" writer exec -T worker "${floor[@]}"
writer run --rm --no-deps --user operator -v people-check-socket:/run/signet worker "${floor[@]}" \
  || fail "a person could not record"
[ "$(owner "SELECT split_part(authorized_by_sig, '.', 2) FROM ledger_entries WHERE data->>'floor' = 'lens'")" \
  = person-1 ] || fail "what a person did is not signed for a person"

echo "== 6. The signer's administrator alone shuts the writer out; then nothing is written"
before="$(owner "SELECT count(*) FROM ledger_entries")"
kept="$(signer exec -T gate cat /etc/signet-gate/accounts/ledger-worker)"
signer exec -T gate rm /etc/signet-gate/accounts/ledger-worker
signer restart gate >/dev/null
refused "a row with the door shut" "no signature, so nothing was written" ingest I-3
[ "$before" = "$(owner "SELECT count(*) FROM ledger_entries")" ] || fail "the ledger grew with no signer"
admit ledger-worker <<<"$kept"
for _ in $(seq 30); do ingest I-4 >/dev/null 2>&1 && break; sleep 1; done
[ "$(owner "SELECT count(*) FROM ledger_entries WHERE data->>'ingest_id' = 'I-4'")" = 1 ] || fail "it did not come back by itself"
echo "PASS"
