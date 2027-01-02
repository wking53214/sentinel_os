#!/usr/bin/env python3
"""Run the ledger's own integrity check against a database and report.

Thin CLI over `PostgreSQLLedger.verify_chain()` -- the same recomputation an
auditor runs (AUDIT_PLAYBOOK.md section 1) and the one
`scripts/ledger_backup_verify.sh` runs against a restored copy. Reports every
violation rather than stopping at the first, and exits non-zero if any.

    python3 scripts/verify_ledger.py                 # POSTGRES_* env
    python3 scripts/verify_ledger.py --db ledger_verify_123

Connection: POSTGRES_HOST/PORT/DB (defaults localhost:5432 iceberg); --db
overrides POSTGRES_DB. The ledger opens as the restricted runtime role --
ICEBERG_LEDGER_RUNTIME_USER (default `ledger_reader`) /
ICEBERG_LEDGER_RUNTIME_PASSWORD (required). No owner login is read or needed,
and nothing in the database is changed.
"""
import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", help="database name (overrides POSTGRES_DB)")
    args = ap.parse_args()

    host = os.environ.get("POSTGRES_HOST", "localhost")
    port = int(os.environ.get("POSTGRES_PORT", "5432"))
    dbname = args.db or os.environ.get("POSTGRES_DB", "iceberg")
    os.environ.setdefault("ICEBERG_LEDGER_RUNTIME_USER", "ledger_reader")
    if not os.environ.get("ICEBERG_LEDGER_RUNTIME_PASSWORD"):
        ap.error("ICEBERG_LEDGER_RUNTIME_PASSWORD is not set")

    from governance.ledger_postgres import PostgreSQLLedger

    ledger = PostgreSQLLedger(host=host, port=port, dbname=dbname,
                              append_policy_marker=False, read_only=True)
    try:
        # non-strict: collect every violation instead of raising on the first
        result = ledger.verify_chain(mode="audit")
    finally:
        ledger.pool.closeall()

    print(f"database ......... {host}:{port}/{dbname}")
    print(f"entries .......... {result['entries']}")
    print(f"verify_chain ..... {'OK' if result['ok'] else 'FAILED'}")
    for v in result["violations"]:
        print(f"  ! {v}")
    # Decisions that lost a live regulatory lens with no recorded removal.
    # Reported, not a chain violation: the exit code is unchanged.
    for u in result.get("unscreened", []):
        print(f"  ? {u}")
    # Decisions written with no observed events on a node whose earlier
    # decisions carried them. Reported the same way.
    for u in result.get("unevidenced", []):
        print(f"  ? {u}")
    # Decisions sealed under a weaker epistemic mode than their node had
    # been held to, with no named release between. Reported the same way.
    for u in result.get("downgraded", []):
        print(f"  ? {u}")
    # Decisions whose sealed policy enables outcome obligations but which
    # owe none. Reported the same way.
    for u in result.get("unobligated", []):
        print(f"  ? {u}")
    # Observed events no signed decision lists: rows added outside a
    # decision. Reported the same way.
    for u in result.get("unlisted", []):
        print(f"  ? {u}")
    # Statements a source numbered that this chain does not hold. Reported the
    # same way: one may have been refused, or is still waiting.
    for u in result.get("unaccounted", []):
        print(f"  ? {u}")

    # Times a person accepted a chain that did not match its head anchor
    # (scripts/accept_and_reseal_anchor.py). Reported the same way.
    for u in result.get("resealed", []):
        print(f"  ? {u}")

    if not result["ok"]:
        print("\nA violation means the stored chain does not match a fresh "
              "recomputation of its contents. See AUDIT_PLAYBOOK.md and "
              "DEPLOYMENT.md ('Ledger integrity incidents').")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
