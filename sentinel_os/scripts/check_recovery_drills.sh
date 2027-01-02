#!/usr/bin/env bash
# Carry out DEPLOYMENT.md's recovery steps on the compose file, and try to use each one to bring a cancelled key back.
#
#   scripts/check_recovery_drills.sh     (needs Docker with compose v2)
#
# For CI and a developer's machine, like check_compose_boundary.sh. It proves the steps work here, with a small ledger.
# It says nothing about how long they take on a large one, or about a person doing them under pressure.
set -euo pipefail
cd "$(dirname "$0")/.."

for real in ../ledger_data .env; do
  [ -e "$real" ] && { echo "refused: $real exists; this check is for a clean checkout"; exit 2; }
done
secret() { od -An -N24 -tx1 /dev/urandom | tr -d ' \n'; }
(umask 077; printf '%s=%s\n' POSTGRES_PASSWORD "$(secret)" ICEBERG_LEDGER_RUNTIME_PASSWORD "$(secret)" \
  ICEBERG_API_KEYS "$(secret):check" > .env)
export COMPOSE_PROJECT_NAME=sentinel-recovery-drills
kept="$(mktemp -d)"   # stands for the places outside this machine
dc() { docker compose -f docker-compose.yml ${EXTRA_COMPOSE_FILE:+-f "$EXTRA_COMPOSE_FILE"} "$@"; }
cleanup() {
  code=$?
  [ "$code" = 0 ] || dc logs --tail 15 worker signet ledger || true
  dc --profile bootstrap down --volumes --remove-orphans >/dev/null 2>&1 || true
  docker run --rm -v "$(cd .. && pwd):/parent" postgres:15-alpine rm -rf /parent/ledger_data || true
  rm -rf .env "$kept"
  exit "$code"
}
trap cleanup EXIT
fail() { echo "FAIL: $1"; exit 1; }
psql() { dc exec -T ledger psql -v ON_ERROR_STOP=1 -U iceberg -d "${DB:-iceberg_ledger}" -qAt -c "$1"; }
setting() { { grep -v "^$1=" .env || true; echo "$1=$2"; } > .env.new; cat .env.new > .env; rm .env.new; }
worker_py() { dc run --rm -T --no-deps worker python3 "$@"; }
ingest() { # one signed row, with what the worker holds
  worker_py -c "
import os
from governance.ledger_postgres import PostgreSQLLedger
PostgreSQLLedger(host='ledger', dbname='iceberg_ledger', user='ledger_reader',
                 password=os.environ['ICEBERG_LEDGER_RUNTIME_PASSWORD']).record_contract_ingest(
    'c:1', 'acme', '$1', 'records', '2027-01-01T00:00:00+00:00')"; }
verifies() { worker_py scripts/verify_ledger.py || fail "the ledger does not verify $1"; }
refused() { # what, what it must say, then the command
  local what="$1" says="$2" out; shift 2
  if out="$("$@" 2>&1)"; then echo "$out" | tail -5; fail "$what was not refused"; fi
  grep -qE "$says" <<<"$out" || { echo "$out" | tail -8; fail "$what failed for another reason than expected"; }
  echo "refused: $what"
}
key_of() { psql "SELECT split_part(authorized_by_sig, '.', 2) FROM ledger_entries WHERE data->>'ingest_id' = '$1'"; }
change_key() { # the root key is put back for this one command and taken away again
  dc run --rm -T --entrypoint sh signet-setup -c 'umask 077; cat > /var/lib/signet-root/root-1.key' < "$kept/root-1.key"
  local out; out="$(dc run --rm -T --entrypoint python3 signet-setup scripts/signet_keys.py "$@")" || { echo "$out"; fail "key change"; }
  dc run --rm --entrypoint rm signet-setup /var/lib/signet-root/root-1.key
  setting ICEBERG_LEDGER_SIGNET_MIN_VERSION "$(sed -nE 's/.*MIN_VERSION": "([0-9]+)".*/\1/p' <<<"$out")"
}
restart_signet() { dc stop signet >/dev/null 2>&1; dc up -d --wait signet >/dev/null 2>&1 || fail "SIGNET does not start"; }
registry() { dc run --rm -T --entrypoint cat signet-setup /var/lib/signet-public/registry.json; }
put_registry() { dc run --rm -T --entrypoint sh signet-setup -c 'cat > /var/lib/signet-public/registry.json' < "$1"; }

dc --profile bootstrap build --quiet worker ledger-bootstrap signet signet-setup
setup="$(dc run --rm signet-setup --ledger drills)"
sed -nE 's/^ *"(ICEBERG_LEDGER_SIGNET_[A-Z_]+)": "([0-9a-f]+)",?$/\1=\2/p' <<<"$setup" >> .env
dc run --rm -T --entrypoint cat signet-setup /var/lib/signet-root/root-1.key > "$kept/root-1.key"
# A source is registered while the root key is at hand. Its own key would be made on its own machine; here it is thrown away.
register='set -e; python3 scripts/evidence_source.py keygen --keys-dir /tmp/source --key-id bank-1 > /tmp/made
  python3 scripts/evidence_source.py register --registry /var/lib/signet-public/registry.json --root-dir /var/lib/signet-root \
    --source core_banking --role observer --key-id bank-1 --current-version 1 \
    --public-key "$(sed -nE "s/.*\"public_key\": \"([0-9a-f]+)\".*/\1/p" /tmp/made)"'
dc run --rm -T --entrypoint sh signet-setup -c "$register" >/dev/null || fail "a source could not be registered"
setting ICEBERG_LEDGER_SIGNET_MIN_VERSION 2
dc run --rm --entrypoint rm signet-setup /var/lib/signet-root/root-1.key
dc up -d --wait ledger redis signet
dc run --rm ledger-bootstrap | grep '"result": "ready"' || fail "bootstrap"

echo "== 1. A key is replaced; what the old one signed still counts"
ingest A-1; registry > "$kept/registry-1"
change_key --name row --to row-2; restart_signet
ingest A-2
[ "$(key_of A-1) $(key_of A-2)" = "row-1 row-2" ] || fail "the new key did not take over"
verifies "after a key change"

echo "== 2. A key is stolen; the newest row known to be honest is named, and the key cancelled after it"
until="$(psql "SELECT id || ':' || current_hash FROM ledger_entries ORDER BY id DESC LIMIT 1")"
change_key --name row --to row-3 --revoke-old --held-until "$until"; restart_signet
verifies "after a cancelled key"
ingest A-3; [ "$(key_of A-3)" = row-3 ] || fail "the third key did not take over"
verifies "with rows after the cut"

echo "== 3. The registry from before the theft is put back"
registry > "$kept/registry-3"; put_registry "$kept/registry-1"
refused "a writer with the old registry" "version|older" ingest X-1
refused "a check with the old registry" "version|older" worker_py scripts/verify_ledger.py
put_registry "$kept/registry-3"; verifies "with the right registry back"

echo "== 4. The database goes away while the worker runs, and comes back"
dc run --rm -T --no-deps --user operator worker python3 scripts/record_floor_policy.py --floor source --level enforced --by Dana \
  || fail "a person could not require signed cases"
dc up -d worker; sleep 3
dc stop ledger >/dev/null 2>&1
refused "a row with no database" "connect|refused|translate" ingest X-2
dc up -d --wait ledger >/dev/null 2>&1
for _ in $(seq 30); do dc ps worker --status running -q | grep -q . && break; sleep 1; done
dc ps worker --status running -q | grep -q . || fail "the worker did not survive the outage"
ingest A-4; verifies "after an outage"
dc stop worker >/dev/null 2>&1

echo "== 5. A backup is made and proved; then a row is added and the database is lost"
dc exec -T ledger pg_dump -U iceberg -Fc --no-owner --no-privileges iceberg_ledger > "$kept/ledger.dump"
newest_saved="$(psql "SELECT max(id) FROM ledger_entries")"
ingest A-5
DB=postgres psql "DROP DATABASE iceberg_ledger WITH (FORCE)"; DB=postgres psql "CREATE DATABASE iceberg_ledger"
dc exec -T ledger pg_restore -U iceberg -d iceberg_ledger --no-owner --no-privileges < "$kept/ledger.dump"
refused "a writer before the bootstrap ran on the copy" "bootstrap_ledger.py" ingest X-3
dc run --rm ledger-bootstrap | grep '"result": "ready"' || fail "bootstrap on the restored copy"

echo "== 6. The restored copy is one row short, and says so until a person accepts it"
refused "a writer on the shorter chain" "sealed|anchor" ingest X-4
refused "a check of the shorter chain" "TRUNCATED" worker_py scripts/verify_ledger.py
accept=(python3 scripts/accept_and_reseal_anchor.py --by "ops:Dana" --reason "drill: restored from backup, A-5 lost")
refused "the worker accepting it by itself" "not-allowed|no signature" dc run --rm -T --no-deps worker "${accept[@]}"
dc run --rm -T --no-deps --user operator worker "${accept[@]}" || fail "a person could not accept the restored copy"
ingest A-6
worker_py scripts/verify_ledger.py | tee "$kept/out" || fail "the ledger does not verify after the restore"
grep -q RESEALED "$kept/out" || fail "the check forgot that rows were lost"

echo "== 7. The restore did not bring the cancelled key back"
[ "$(psql "SELECT max(id) >= $newest_saved FROM ledger_entries")" = t ] || fail "rows are missing"
dc run --rm -T --no-deps worker python3 - <<'PY' || fail "a cancelled key counts again"
from governance.authorized_by_attestation import attestation_keyset
signet = attestation_keyset().signet
print({k: signet.registry.entry(k).status for k in ("row-1", "row-2", "row-3")}, "held until", signet.held_until)
raise SystemExit(signet.registry.entry("row-2").status != "revoked" or "row-2" not in signet.held_until)
PY

echo "== 8. SIGNET's volume is lost: the root key and its config, which holds no secret, are enough to go on"
dc run --rm -T --entrypoint cat signet-setup /var/lib/signet/config.json > "$kept/config.json"
if grep -q "signet-key/1" "$kept/config.json"; then fail "the config holds a key"; fi
dc stop signet >/dev/null 2>&1
dc run --rm -T --entrypoint sh signet-setup -c 'rm -rf /var/lib/signet/* /var/lib/signet/.[!.]*' 2>/dev/null || true
refused "a first setup over a registry that has cancelled keys" "registry" dc run --rm -T signet-setup --ledger drills
dc run --rm -T --entrypoint sh signet-setup -c 'umask 077; cat > /var/lib/signet/config.json && mkdir -p /var/lib/signet/keys' < "$kept/config.json"
for name in row person head log; do change_key --name "$name" --to "$name-9"; done
restart_signet   # all four first: it does not start with one missing
ingest A-7; [ "$(key_of A-7)" = row-9 ] || fail "the new keys did not take over"
verifies "with every key made anew"
echo "PASS"
