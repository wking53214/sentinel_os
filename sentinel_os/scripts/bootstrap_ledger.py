#!/usr/bin/env python3
"""Set a ledger database up for the restricted runtime account, then exit.

Thin CLI over `PostgreSQLLedger.provision()`: schema and migrations, the
append-only triggers, the runtime account's grants and its password, and, when
ICEBERG_LEDGER_READONLY_PASSWORD is set, the read-only account the twin shipper
uses (ICEBERG_LEDGER_READONLY_USER, ledger_readonly by default), and, when
SEALED_CHANNEL_RUNTIME_PASSWORD is set, the sealed demographic table and its own
account (SEALED_CHANNEL_RUNTIME_USER, sealed_channel_writer by default). It ends by
connecting as the runtime account to prove a writer would start. It is the only step that needs the database owner's login, so it is the only process that
gets it. A person or a deploy pipeline runs it, before the first start and
before the first start of a new version. No writer runs it, and a writer that
finds the database not ready stops and says so.

    python3 scripts/bootstrap_ledger.py
    python3 scripts/bootstrap_ledger.py --db ledger_verify_123

Safe to run again: it changes only what is missing. An append-only trigger that
is there but switched off or altered is refused, not repaired. It writes no
ledger row, signs nothing and does not touch the head anchor.

It prints one JSON record: who ran it against what, and the difference between
the database's own catalogs before and after. "review" lists what it did not
create and did not judge: other superusers, extra triggers, functions that run
with their owner's rights. Look at each one, above all after an upgrade from a
version whose writer held the owner login. Keep the record with the deployment's
records. It is this program's report, not evidence an auditor should rely on
alone: whoever holds the owner login can make the same changes without it.

Connection: POSTGRES_HOST/PORT/DB/USER (defaults localhost:5432
iceberg/iceberg), POSTGRES_PASSWORD (the owner's), ICEBERG_LEDGER_RUNTIME_USER
and ICEBERG_LEDGER_RUNTIME_PASSWORD (all three required, no default). In a
production profile (FORTRESS_ENV=production) it refuses to run where the
attestation key or SIGNET's socket is set: one process holding both could rewrite
the ledger and sign the result.

Exit codes: 0 ready, 1 refused or failed, 2 wrong usage.
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

# The current key, the older ones a verifier still accepts, and the way to ask SIGNET for a signature.
SIGNING_KEY_VARS = tuple(f"ICEBERG_LEDGER_ATTESTATION_{name}{suffix}"
                         for name in ("KEY", "KEYS_PREVIOUS", "KEYS_RETIRED")
                         for suffix in ("", "_FILE")) + ("ICEBERG_LEDGER_SIGNET_SOCKET",)

# What provisioning can change, read from the catalogs as a set of sentences.
_STATE = """
    SELECT 'column ' || attname || ' ' || format_type(atttypid, atttypmod)
      FROM pg_attribute WHERE attrelid = to_regclass('public.ledger_entries')
       AND attnum > 0 AND NOT attisdropped
    UNION ALL
    SELECT 'index ' || indexname FROM pg_indexes
     WHERE schemaname = 'public' AND tablename = 'ledger_entries'
    UNION ALL
    SELECT 'trigger ' || t.tgname || ' (' || t.tgenabled::text || ') ' || md5(p.prosrc)
      FROM pg_trigger t JOIN pg_proc p ON p.oid = t.tgfoid
     WHERE t.tgrelid = to_regclass('public.ledger_entries') AND NOT t.tgisinternal
    UNION ALL
    SELECT 'grant ' || a.privilege_type || ' on ' || c.relname || ' to '
           || CASE WHEN a.grantee = 0 THEN 'everyone' ELSE a.grantee::regrole::text END
      FROM pg_class c, aclexplode(c.relacl) a
     WHERE c.oid IN (to_regclass('public.ledger_entries'),
                     to_regclass('public.ledger_entries_id_seq'),
                     to_regclass('public.protected_characteristic_estimates'),
                     to_regclass('public.protected_characteristic_estimates_id_seq'))
    UNION ALL
    SELECT 'trigger ' || t.tgname || ' (' || t.tgenabled::text || ') ' || md5(p.prosrc)
      FROM pg_trigger t JOIN pg_proc p ON p.oid = t.tgfoid
     WHERE t.tgrelid = to_regclass('public.protected_characteristic_estimates')
       AND NOT t.tgisinternal
    UNION ALL
    SELECT 'grant ' || a.privilege_type || ' on ledger_entries ('
           || string_agg(t.attname, ', ' ORDER BY t.attnum) || ') to '
           || CASE WHEN a.grantee = 0 THEN 'everyone' ELSE a.grantee::regrole::text END
      FROM pg_attribute t, aclexplode(t.attacl) a
     WHERE t.attrelid = to_regclass('public.ledger_entries') AND NOT t.attisdropped
     GROUP BY a.privilege_type, a.grantee
    UNION ALL
    SELECT 'grant ' || a.privilege_type || ' on schema public to '
           || CASE WHEN a.grantee = 0 THEN 'everyone' ELSE a.grantee::regrole::text END
      FROM pg_namespace n, aclexplode(n.nspacl) a WHERE n.nspname = 'public'
    UNION ALL
    SELECT 'account ' || rolname FROM pg_roles WHERE rolname = ANY(%s)
"""

# What this step did not create and does not judge: a person should know it.
_REVIEW = """
    SELECT 'account ' || r.rolname || ' can act as a superuser' FROM pg_roles r
     WHERE r.rolname NOT IN (current_user, 'postgres') AND EXISTS (
           SELECT 1 FROM pg_roles p WHERE p.rolsuper AND (p.oid = r.oid OR (
                  p.rolname <> r.rolname AND NOT r.rolsuper AND pg_has_role(r.oid, p.oid, 'MEMBER'))))
    UNION ALL
    SELECT 'account ' || rolname || ' can create accounts or copy the server' FROM pg_roles
     WHERE NOT rolsuper AND (rolcreaterole OR rolreplication)
    UNION ALL
    SELECT 'trigger ' || tgname || ' on ledger_entries' FROM pg_trigger
     WHERE tgrelid = to_regclass('public.ledger_entries') AND NOT tgisinternal
       AND tgname <> ALL (%s)
    UNION ALL
    SELECT 'rule ' || rulename || ' on ledger_entries' FROM pg_rewrite
     WHERE ev_class = to_regclass('public.ledger_entries')
    UNION ALL
    SELECT 'event trigger ' || evtname FROM pg_event_trigger
    UNION ALL
    SELECT 'function ' || p.oid::regprocedure || ' runs with its owner''s rights'
      FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
     WHERE p.prosecdef AND n.nspname NOT IN ('pg_catalog', 'information_schema')
    ORDER BY 1
"""


def _review(target):
    import psycopg2
    from governance.ledger_locks import LOCKS
    conn = psycopg2.connect(options="-c search_path=pg_catalog", **target)
    try:
        cur = conn.cursor()
        cur.execute(_REVIEW, (list(LOCKS),))
        return [row[0] for row in cur.fetchall()]
    finally:
        conn.close()


def _state(target, accounts):
    import psycopg2
    conn = psycopg2.connect(options="-c search_path=pg_catalog", **target)
    try:
        cur = conn.cursor()
        cur.execute(_STATE, (["ledger_reader", *accounts],))
        found = {row[0] for row in cur.fetchall()}
        cur.execute("SELECT current_user, current_setting('server_version')")
        return found, cur.fetchone()
    finally:
        conn.close()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", help="database name (overrides POSTGRES_DB)")
    args = ap.parse_args(argv)
    for name in ("POSTGRES_PASSWORD", "ICEBERG_LEDGER_RUNTIME_USER",
                 "ICEBERG_LEDGER_RUNTIME_PASSWORD"):
        if not os.environ.get(name):
            ap.error(f"{name} is not set")
    held = [name for name in SIGNING_KEY_VARS if os.environ.get(name)]
    if os.environ.get("FORTRESS_ENV") == "production" and held:
        ap.error(f"{' and '.join(held)} is set. In production the owner login and the "
                 f"means to sign never share a process; unset it and run this again")

    from governance.ledger_locks import IMMUTABILITY_SQL
    from governance import readonly_account
    from governance.ledger_postgres import PostgreSQLLedger
    from sealed_demographic_channel import DEFAULT_RUNTIME_USER, SealedDemographicChannel

    runtime_user = os.environ["ICEBERG_LEDGER_RUNTIME_USER"]
    readonly_user = readonly_account.account_name()
    readonly_password = os.environ.get(readonly_account.ENV_PASSWORD)
    sealed_user = os.environ.get("SEALED_CHANNEL_RUNTIME_USER") or DEFAULT_RUNTIME_USER
    sealed_password = os.environ.get("SEALED_CHANNEL_RUNTIME_PASSWORD")
    if sealed_password and sealed_password in (
            os.environ["POSTGRES_PASSWORD"], os.environ["ICEBERG_LEDGER_RUNTIME_PASSWORD"],
            readonly_password):
        ap.error("SEALED_CHANNEL_RUNTIME_PASSWORD is another account's password. Its holder "
                 "could log in as that account; give it one of its own")
    accounts = [runtime_user, readonly_user, sealed_user]
    target = dict(host=os.environ.get("POSTGRES_HOST", "localhost"),
                  port=int(os.environ.get("POSTGRES_PORT", "5432")),
                  dbname=args.db or os.environ.get("POSTGRES_DB", "iceberg"),
                  user=os.environ.get("POSTGRES_USER", "iceberg"),
                  password=os.environ["POSTGRES_PASSWORD"])
    record = {"action": "ledger_bootstrap",
              "at": dt.datetime.now(dt.timezone.utc).isoformat(),
              "server": f"{target['host']}:{target['port']}", "database": target["dbname"],
              "runtime_account": runtime_user,
              "readonly_account": readonly_user if readonly_password else
              f"not set up: {readonly_account.ENV_PASSWORD} is not set",
              "sealed_channel_account": sealed_user if sealed_password else
              "not set up: SEALED_CHANNEL_RUNTIME_PASSWORD is not set",
              "immutability_sql_sha256": hashlib.sha256(IMMUTABILITY_SQL.read_bytes()).hexdigest()}
    before = None
    try:
        before, (record["run_as"], record["server_version"]) = _state(target, accounts)
        PostgreSQLLedger.provision(
            runtime_user=runtime_user,
            runtime_password=os.environ["ICEBERG_LEDGER_RUNTIME_PASSWORD"], **target)
        if readonly_password:
            readonly_account.provision(
                readonly_user=readonly_user, readonly_password=readonly_password,
                runtime_user=runtime_user,
                runtime_password=os.environ["ICEBERG_LEDGER_RUNTIME_PASSWORD"], **target)
        if sealed_password:
            SealedDemographicChannel.provision(
                runtime_user=sealed_user, runtime_password=sealed_password, **target)
        after, _ = _state(target, accounts)
        review = _review(target)
    except Exception as exc:  # reported, never half-silent: the exit code says it
        record.update(result="refused", reason=f"{type(exc).__name__}: {exc}".strip())
        if before is not None:  # a refusal can come after a change
            try:
                after, _ = _state(target, accounts)
                record.update(added=sorted(after - before), removed=sorted(before - after))
            except Exception as again:  # noqa: BLE001 -- the first reason stands
                record["changes"] = f"not known ({type(again).__name__})"
        print(json.dumps(record, indent=1))
        return 1
    record.update(result="ready", added=sorted(after - before), removed=sorted(before - after),
                  review=review,
                  runtime_password="set to the value given")  # nosec B106 -- a sentence, not a password
    print(json.dumps(record, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
