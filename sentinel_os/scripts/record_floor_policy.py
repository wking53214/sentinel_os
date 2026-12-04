#!/usr/bin/env python3
"""Record that a verifier floor is enforced, or only reported, from now on.

Thin CLI over `PostgreSQLLedger.record_floor_policy()`. It appends one
`floor_policy` row to the ledger, naming who decided. From that row forward:

    --level enforced   a breach of the floor is a violation in verify_chain
    --level report     a breach is reported again and fails nothing

Rows written before the marker are untouched either way. A floor nobody has
enforced is at "report". Asking for the level the chain already says writes
nothing.

    python3 scripts/record_floor_policy.py --floor lens --level enforced \\
        --by "compliance:m.alvarez"
    python3 scripts/record_floor_policy.py --floor lens --show

This is a person's act, so --by is required and is recorded as the row's
authorized_by (signed like any other accountable claim when an attestation
key is configured). Nothing in the library calls this on its own.

Before enforcing, run scripts/verify_ledger.py and read its "?" lines: every
unscreened decision written AFTER the marker will fail verification, so a
deployment that still runs one node both with and without a lens deck should
fix that first.

Connection: POSTGRES_HOST/PORT/DB/USER (defaults localhost:5432
iceberg/iceberg) and POSTGRES_PASSWORD (required, no default); --db overrides
POSTGRES_DB. The ledger opens as the restricted runtime role --
ICEBERG_LEDGER_RUNTIME_USER / ICEBERG_LEDGER_RUNTIME_PASSWORD (both required
here, no default: this script writes).
"""
import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))


def main(argv=None) -> int:
    from governance.floor_policy import KNOWN_FLOORS, LEVELS

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--floor", required=True, choices=KNOWN_FLOORS)
    ap.add_argument("--level", choices=LEVELS)
    ap.add_argument("--by", help="who decided; recorded as the row's authorized_by")
    ap.add_argument("--show", action="store_true",
                    help="print the floor's current level and write nothing")
    ap.add_argument("--db", help="database name (overrides POSTGRES_DB)")
    args = ap.parse_args(argv)
    if args.show == bool(args.level):
        ap.error("give exactly one of --level or --show")
    if args.level and not (args.by and args.by.strip()):
        ap.error("--by is required: a floor moved by no one is the act this row rules out")

    password = os.environ.get("POSTGRES_PASSWORD")
    if not password:
        ap.error("POSTGRES_PASSWORD is not set")
    if not os.environ.get("ICEBERG_LEDGER_RUNTIME_USER"):
        ap.error("ICEBERG_LEDGER_RUNTIME_USER is not set")
    if not os.environ.get("ICEBERG_LEDGER_RUNTIME_PASSWORD"):
        ap.error("ICEBERG_LEDGER_RUNTIME_PASSWORD is not set")

    from governance.ledger_postgres import PostgreSQLLedger

    ledger = PostgreSQLLedger(
        host=os.environ.get("POSTGRES_HOST", "localhost"),
        port=int(os.environ.get("POSTGRES_PORT", "5432")),
        dbname=args.db or os.environ.get("POSTGRES_DB", "iceberg"),
        user=os.environ.get("POSTGRES_USER", "iceberg"),
        password=password,
        # --show must not append anything, not even the boot-time
        # attestation marker; a write appends it as any writer would.
        append_policy_marker=not args.show)
    try:
        if args.show:
            since = ledger.floor_enforced_since(args.floor)
            if since is None:
                print(f"{args.floor} floor: report (not enforced)")
            else:
                print(f"{args.floor} floor: enforced since entry {since}")
            return 0
        result = ledger.record_floor_policy(args.floor, args.level, args.by.strip())
    finally:
        ledger.pool.closeall()

    if result["status"] == "unchanged":
        print(f"{args.floor} floor: already at {args.level}; nothing written")
    else:
        print(f"{args.floor} floor: now at {args.level}, recorded by {args.by.strip()} "
              f"(row hash {result['current_hash']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
