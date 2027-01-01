# governance/

Core governance and ledger logic: the tamper-evident audit trail and the
checks that decide whether the ledger records a decision. It refuses its
own writes when a check fails; it does not approve or block the governed
action itself (see "Role, authority and trust" in the root README).

## Key files

- `ledger_postgres.py` — the Postgres-backed, hash-chained ledger.
  Every governance decision is appended here as an immutable row, linked
  to the previous row's hash. See `../ledger_immutability.sql` for the
  trigger-level protections (blocks UPDATE/DELETE/TRUNCATE).
- `../ledger_immutability.sql` (in `sentinel_os/`, not this directory): creates the append-only triggers and the
  restricted `ledger_reader` role used as the app's runtime identity.
- `drift_core_v1.py` / `self_heal_v1.py` — drift detection and
  self-healing policy logic.

## Runtime credential (as of July 22, 2026)

`PostgreSQLLedger` refuses to start unless `ICEBERG_LEDGER_RUNTIME_USER`
is set to a non-owner, non-superuser role. There is no privileged
fallback — an unset variable is a hard startup failure, not a warning.

This exists because the application's own database credential was
previously privileged by default, meaning the app itself could rewrite
or wipe the ledger with no more warning than a startup log line. Two
independent checks now close that path:

1. **Unset → refuse to boot.** No fallback to the schema-owner
   credentials, ever.
2. **Set-but-privileged → refuse to boot.** Even when the variable is
   set, a startup check independently confirms (via `pg_roles.rolsuper`
   and the table's actual owner) that the resolved identity isn't
   privileged, and refuses to start if it is. This catches
   misconfiguration, not just omission.

The restricted role (`ledger_reader` by default: SELECT + INSERT only, and not
the choice of a row's number or time; no ALTER/TRIGGER) is created automatically by `ledger_immutability.sql`.
`scripts/bootstrap_ledger.py` runs that file and sets the role's password, as
the database owner, once, and exits (`PostgreSQLLedger.provision`). Opening the
ledger sets nothing up: it connects as the restricted role, proves the database
is ready, and refuses to start when it is not.
`set_ledger_reader_password.py` still exists for rotating the password alone.

**What this closes:** with the restricted role as the runtime identity, the
application's own SQL credential cannot rewrite or wipe the ledger rows.

In `docker-compose.yml` the writer service no longer holds the owner password
either, and in production the ledger refuses to open where it is set.

**What it does not close:** the writer still holds the attestation key and the
anchor path. A compromised writer can add false rows, sign them, and re-seal the
anchor. Outside production a program that passes an owner login itself still
provisions in-process.

**Nor does it close:** a human operator with direct, independent
database-owner or superuser access (e.g. a DBA) can still disable the
protective triggers. That threat is detected, not prevented — see the
customer-held witness twin (`twin_custody.py` et al.) and
`COMPLIANCE.md`'s Recordkeeping & Audit Trail section.
