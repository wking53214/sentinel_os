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
ICEBERG_LEDGER_ATTESTATION_KEY="$(secret)"; ICEBERG_API_KEYS="$(secret):check"
# In .env, as .env.example says to do it, so the build sees the file too.
(umask 077; printf '%s=%s\n' POSTGRES_PASSWORD "$POSTGRES_PASSWORD" \
  ICEBERG_LEDGER_RUNTIME_PASSWORD "$ICEBERG_LEDGER_RUNTIME_PASSWORD" \
  ICEBERG_LEDGER_ATTESTATION_KEY "$ICEBERG_LEDGER_ATTESTATION_KEY" \
  ICEBERG_API_KEYS "$ICEBERG_API_KEYS" > .env)
export COMPOSE_PROJECT_NAME=sentinel-boundary-check
dc() { docker compose -f docker-compose.yml ${EXTRA_COMPOSE_FILE:+-f "$EXTRA_COMPOSE_FILE"} "$@"; }
cleanup() {
  code=$?
  [ "$code" = 0 ] || dc logs --tail 30 worker ledger || true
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

echo "== 1. A worker on a database nobody set up stops and says what to run"
dc --profile bootstrap build --quiet worker ledger-bootstrap  # never a stale image
dc up -d --wait ledger redis
out="$(dc run --rm --no-deps worker 2>&1)" && fail "the worker ran on an unprovisioned database"
grep -q "bootstrap_ledger.py" <<<"$out" || { echo "$out"; fail "the refusal does not name the bootstrap"; }

echo "== 2. 'up' does not run the bootstrap; a person does, and may do it twice"
[ -z "$(dc config --services | grep -x ledger-bootstrap)" ] || fail "'up' would start the bootstrap"
dc run --rm ledger-bootstrap | tee /tmp/bootstrap.$$ | grep '"result": "ready"'
dc run --rm ledger-bootstrap > /tmp/bootstrap.$$
grep -q '"added": \[\]' /tmp/bootstrap.$$ && grep -q '"removed": \[\]' /tmp/bootstrap.$$ \
  || { cat /tmp/bootstrap.$$; fail "a second bootstrap changed something"; }
rm -f /tmp/bootstrap.$$

echo "== 3. The worker starts with the restricted account only"
dc up -d worker
worker_runs 1 || fail "the worker did not start"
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

echo "== 5. The running worker survives a bootstrap rerun, and the audit passes"
dc run --rm ledger-bootstrap | grep -q '"result": "ready"' || fail "bootstrap rerun"
dc restart worker && worker_runs 2 || fail "the worker did not restart"
dc exec -T worker python3 scripts/verify_ledger.py || fail "the ledger does not verify"
echo "PASS"
