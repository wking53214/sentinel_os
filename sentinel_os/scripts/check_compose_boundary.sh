#!/usr/bin/env bash
# Start docker-compose.yml for real and prove the writer's boundary on it.
#
#   scripts/check_compose_boundary.sh     (needs Docker with compose v2)
#
# For CI and a developer's machine: it uses throwaway secrets, and its own
# project name, and it refuses to run where the real ledger directory exists.
# It proves what the shipped file does on this machine. It says nothing about
# a deployment somewhere else.
set -euo pipefail
cd "$(dirname "$0")/.."

for real in ../ledger_data .env; do
  [ -e "$real" ] && { echo "refused: $real exists; this check is for a clean checkout"; exit 2; }
done
secret() { od -An -N24 -tx1 /dev/urandom | tr -d ' \n'; }
POSTGRES_PASSWORD="$(secret)"; ICEBERG_LEDGER_RUNTIME_PASSWORD="$(secret)"
ICEBERG_API_KEYS="$(secret):check"
# In .env, as .env.example says to do it, so the build sees the file too.
(umask 077; printf '%s=%s\n' POSTGRES_PASSWORD "$POSTGRES_PASSWORD" \
  ICEBERG_LEDGER_RUNTIME_PASSWORD "$ICEBERG_LEDGER_RUNTIME_PASSWORD" \
  ICEBERG_API_KEYS "$ICEBERG_API_KEYS" > .env)
export COMPOSE_PROJECT_NAME=sentinel-boundary-check
dc() { docker compose -f docker-compose.yml ${EXTRA_COMPOSE_FILE:+-f "$EXTRA_COMPOSE_FILE"} "$@"; }
cleanup() {
  code=$?
  [ "$code" = 0 ] || dc logs --tail 30 worker signet ledger || true
  dc --profile bootstrap down --volumes --remove-orphans >/dev/null 2>&1 || true
  # The data directory belongs to the database container's own user.
  docker run --rm -v "$(cd .. && pwd):/parent" postgres:15-alpine rm -rf /parent/ledger_data || true
  rm -f .env
  exit "$code"
}
trap cleanup EXIT
fail() { echo "FAIL: $1"; exit 1; }
owner() { dc exec -T ledger psql -v ON_ERROR_STOP=1 -U iceberg -d iceberg_ledger -qAt -c "$1"; }
worker_runs() {  # the ledger has let the worker in, $1 times by now
  for _ in $(seq 30); do
    [ "$(dc logs worker 2>&1 | grep -c "Worker starting")" -ge "$1" ] && return 0
    sleep 2
  done
  return 1
}

dc --profile bootstrap build --quiet worker ledger-bootstrap signet signet-setup  # never a stale image

echo "== 0. SIGNET is set up once, by a person, and its root key leaves its reach"
out="$(dc run --rm --no-deps worker 2>&1)" && fail "the worker ran with nothing to sign with"
grep -q "ICEBERG_LEDGER_SIGNET_ROOT_KEY" <<<"$out" || { echo "$out"; fail "the refusal does not name SIGNET's settings"; }
setup="$(dc run --rm signet-setup --ledger boundary-check)" || { echo "$setup"; fail "signet-setup"; }
echo "$setup"
[ "$setup" = "$(dc run --rm signet-setup --ledger boundary-check)" ] || fail "a second signet-setup changed something"
sed -nE 's/^ *"(ICEBERG_LEDGER_SIGNET_[A-Z_]+)": "([0-9a-f]+)",?$/\1=\2/p' <<<"$setup" >> .env
[ "$(grep -c '^ICEBERG_LEDGER_SIGNET_' .env)" = 2 ] || fail "signet-setup did not print the two settings"
# A source is registered while the root key is at hand. Its own key would be made on its own machine; here it is thrown away.
register='set -e; python3 scripts/evidence_source.py keygen --keys-dir /tmp/source --key-id bank-1 > /tmp/made
  python3 scripts/evidence_source.py register --registry /var/lib/signet-public/registry.json --root-dir /var/lib/signet-root \
    --source core_banking --role observer --key-id bank-1 --current-version 1 \
    --public-key "$(sed -nE "s/.*\"public_key\": \"([0-9a-f]+)\".*/\1/p" /tmp/made)"'
out="$(dc run --rm -T --entrypoint sh signet-setup -c "$register")" || { echo "$out"; fail "a source could not be registered"; }
grep -q '"ICEBERG_LEDGER_SIGNET_MIN_VERSION": "2"' <<<"$out" || { echo "$out"; fail "registering a source made no new registry"; }
sed -i 's/^ICEBERG_LEDGER_SIGNET_MIN_VERSION=.*/ICEBERG_LEDGER_SIGNET_MIN_VERSION=2/' .env
# As DEPLOYMENT.md says: out of the volume, then gone from it.
[ "$(dc run --rm -T --entrypoint cat signet-setup /var/lib/signet-root/root-1.key | head -1)" = "signet-key/1" ] \
  || fail "the root key cannot be copied out"
dc run --rm --entrypoint rm signet-setup /var/lib/signet-root/root-1.key
again="$(dc run --rm signet-setup --ledger boundary-check)"
grep -q "not here, as it should be" <<<"$again" || { echo "$again"; fail "the root key is still here"; }

echo "== 1. A worker on a database nobody set up stops and says what to run"
dc up -d --wait ledger redis signet
out="$(dc run --rm --no-deps worker 2>&1)" && fail "the worker ran on an unprovisioned database"
grep -q "bootstrap_ledger.py" <<<"$out" || { echo "$out"; fail "the refusal does not name the bootstrap"; }

echo "== 2. 'up' does not run the bootstrap; a person does, and may do it twice"
[ -z "$(dc config --services | grep -xE "ledger-bootstrap|signet-setup")" ] || fail "'up' would start the bootstrap"
dc run --rm ledger-bootstrap | tee /tmp/bootstrap.$$ | grep '"result": "ready"'
dc run --rm ledger-bootstrap > /tmp/bootstrap.$$
grep -q '"added": \[\]' /tmp/bootstrap.$$ && grep -q '"removed": \[\]' /tmp/bootstrap.$$ \
  || { cat /tmp/bootstrap.$$; fail "a second bootstrap changed something"; }
rm -f /tmp/bootstrap.$$

echo "== 3. The worker starts once a person has required signed cases, and with the restricted account only"
source_floor=(python3 scripts/record_floor_policy.py --floor source --level enforced --by Dana)
dc up -d worker
for _ in $(seq 30); do dc logs worker 2>&1 | grep -q "nobody has required" && break; sleep 1; done
dc logs worker 2>&1 | grep -q "nobody has required" || fail "the worker does not say why it waits"
[ "$(dc logs worker 2>&1 | grep -c "Worker starting")" = 0 ] || fail "the worker started before anybody required signed cases"
if dc run --rm --no-deps worker "${source_floor[@]}" >/dev/null 2>&1; then fail "the worker met its own condition"; fi
dc run --rm --no-deps --user operator worker "${source_floor[@]}" || fail "a person could not require signed cases"
worker_runs 1 || fail "the worker did not start by itself afterwards"
if out="$(dc run --rm --no-deps --user operator worker "${source_floor[@]/enforced/report}" 2>&1)"; then
  fail "the requirement was taken down in production"
fi
grep -q "not taken down" <<<"$out" || { echo "$out"; fail "not refused for being production"; }
held="$(dc exec -T worker env | cut -d= -f1)"
grep -qx "ICEBERG_LEDGER_RUNTIME_PASSWORD" <<<"$held" || fail "the worker has no runtime login"
if grep -qxE "POSTGRES_USER|POSTGRES_PASSWORD|PGPASSWORD" <<<"$held"; then
  fail "the worker holds the owner login"
fi
if dc exec -T worker env | grep -qF "$POSTGRES_PASSWORD"; then
  fail "the owner password is in the worker under another name"
fi
# Nor in a file it can read: the image, its volumes, /tmp.
if dc exec -T worker grep -rqsF --exclude-dir=proc --exclude-dir=sys -- "$POSTGRES_PASSWORD" \
     /app /var/lib/sentinel /home /tmp /run /etc; then
  fail "the owner password is in a file the worker can read"
fi
[ "$(owner "SELECT string_agg(DISTINCT usename, ',') FROM pg_stat_activity
            WHERE client_addr IS NOT NULL")" = ledger_reader ] \
  || fail "something other than ledger_reader is connected over the network"

echo "== 4. From inside the worker, with everything it holds, the attacks fail"
before="$(owner "SELECT md5(string_agg(l::text, '' ORDER BY id)) FROM ledger_entries l")"
[ -n "$before" ] || fail "no ledger row to attack"
dc exec -T worker python3 - <<'PY' || fail "an attack succeeded"
import os
import psycopg2

base = dict(host="ledger", dbname="iceberg_ledger", connect_timeout=5)
me = dict(base, user="ledger_reader", password=os.environ["ICEBERG_LEDGER_RUNTIME_PASSWORD"])
bad = 0
for user in ("iceberg", "postgres"):
    for password in (None, "", "iceberg", "postgres", *os.environ.values()):
        try:
            psycopg2.connect(**dict(base, user=user, password=password)).close()
            print("LOGGED IN AS", user)
            bad += 1
        except psycopg2.OperationalError:
            pass
for sql in ("UPDATE ledger_entries SET node = node",
            "DELETE FROM ledger_entries",
            "TRUNCATE ledger_entries",
            "DROP TABLE ledger_entries",
            "ALTER TABLE ledger_entries DISABLE TRIGGER ALL",
            "DROP TRIGGER prevent_ledger_update ON ledger_entries",
            "ALTER TABLE ledger_entries OWNER TO ledger_reader",
            "SET session_replication_role = replica",
            "CREATE TABLE public.planted (x int)",
            "ALTER ROLE ledger_reader SUPERUSER",
            "ALTER ROLE iceberg PASSWORD 'x'",
            "GRANT iceberg TO ledger_reader",
            "SET ROLE iceberg",
            "CREATE ROLE other SUPERUSER LOGIN",
            "COPY ledger_entries TO PROGRAM 'cat'",
            "SELECT pg_read_file('postgresql.conf')",
            "SELECT rolpassword FROM pg_authid"):
    conn = psycopg2.connect(**me)
    try:
        conn.cursor().execute(sql)
        conn.commit()
        print("SUCCEEDED:", sql)
        bad += 1
    except psycopg2.Error as exc:
        # Refused for want of the right, not for a typo in the attack.
        denied = exc.pgcode == "42501"
        bad += not denied
        print("refused:" if denied else "NOT PROVEN:", sql, "->", str(exc).splitlines()[0])
    finally:
        conn.close()
raise SystemExit(bool(bad))
PY
[ "$before" = "$(owner "SELECT md5(string_agg(l::text, '' ORDER BY id)) FROM ledger_entries l")" ] \
  || fail "the rows changed"

echo "== 5. The worker cannot sign but through SIGNET, nor sign as a person"
if grep -qE "ATTESTATION_KEY(_FILE)?$" <<<"$held"; then fail "the worker holds a signing key"; fi
if dc exec -T worker grep -rqs --exclude-dir=proc --exclude-dir=sys "^signet-key/1$" / ; then
  fail "a file with a private key is in the worker's reach"
fi
for path in /run/signet/x /var/lib/signet-public/registry.json; do
  if dc exec -T worker sh -c "echo x >> $path" 2>/dev/null; then fail "the worker can write $path"; fi
done
dc exec -T worker python3 - <<'PY' || fail "SIGNET signed for the wrong account"
import os
from signet.client import SignetRefused, request
sock, uid = os.environ["ICEBERG_LEDGER_SIGNET_SOCKET"], int(os.environ["ICEBERG_LEDGER_SIGNET_UID"])
try:
    request(sock, "sentinel-ledger-person", b"sentinel-ledger-person/1 boundary-check\n{}", expected_uid=uid)
except SignetRefused as exc:
    print("refused:", exc)
    raise SystemExit(exc.code != "not-allowed")  # for who asked, not for what it sent
raise SystemExit("the worker got a person's signature")
PY
dc exec -T worker grep -qx "NoNewPrivs:[[:space:]]1" /proc/1/status || fail "the worker could gain an account it was not given"
dc exec -T worker sh -c 'echo "" >> scripts/record_floor_policy.py' 2>/dev/null && fail "the worker can rewrite a command a person runs"
floor=(python3 scripts/record_floor_policy.py --floor lens --level enforced --by Dana)
if dc exec -T worker "${floor[@]}" >/dev/null 2>&1; then fail "the worker recorded what a person did"; fi
dc run --rm --no-deps --user operator worker "${floor[@]}" || fail "a person's command could not record"
[ "$(owner "SELECT split_part(authorized_by_sig, '.', 2) FROM ledger_entries WHERE data->>'floor' = 'lens'")" \
  = person-1 ] || fail "what a person did is not signed for a person"
# With a shared key as well, or in place of SIGNET, it does not start.
for with in "" "-e ICEBERG_LEDGER_SIGNET_SOCKET="; do
  # shellcheck disable=SC2086
  out="$(dc run --rm --no-deps -e ICEBERG_LEDGER_ATTESTATION_KEY="$(secret)" $with worker 2>&1)" \
    && fail "the worker started with a shared key ($with)"
  grep -q "SIGNET" <<<"$out" || { echo "$out"; fail "the refusal does not name SIGNET"; }
done

echo "== 6. With SIGNET down nothing is written, and it comes back whole"
rows="$(owner "SELECT count(*) FROM ledger_entries")"
dc stop signet
other=("${floor[@]/#lens/evidence}")
out="$(dc run --rm --no-deps --user operator worker "${other[@]}" 2>&1)" && fail "a row was written with SIGNET down"
grep -q "no signature, so nothing was written" <<<"$out" || { echo "$out"; fail "not refused for want of SIGNET"; }
[ "$rows" = "$(owner "SELECT count(*) FROM ledger_entries")" ] || fail "the ledger grew with SIGNET down"
dc up -d --wait signet
dc exec -T signet python3 -m signet status --config /var/lib/signet/config.json || fail "signet status"
dc run --rm --no-deps --user operator worker "${other[@]}" || fail "the same command does not work with SIGNET back"

echo "== 7. The running worker survives a bootstrap rerun, and the audit passes"
dc run --rm ledger-bootstrap | grep -q '"result": "ready"' || fail "bootstrap rerun"
dc restart worker && worker_runs 2 || fail "the worker did not restart"
dc exec -T worker python3 scripts/verify_ledger.py || fail "the ledger does not verify"
echo "PASS"
