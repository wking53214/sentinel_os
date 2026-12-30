#!/usr/bin/env python3
"""Accept a ledger that does not match its head anchor, and seal it again.

Thin CLI over `PostgreSQLLedger.accept_and_reseal_anchor()`. The writer refuses
to seal over an anchor that disagrees with the chain, and refuses to start on
one. That is right when rows were lost or changed, and it also happens after a
failover to a standby that was behind, after a restore from backup, and the
first time an existing ledger is given an anchor location.

    python3 scripts/accept_and_reseal_anchor.py --show
    python3 scripts/accept_and_reseal_anchor.py --by "ops:m.alvarez" \\
        --reason "failover 2026-12-30, 6 rows recovered from the twin copy"

Before using it, stop the writers, run scripts/verify_ledger.py, and look for
the missing rows on the old primary and in the twin copy: see DEPLOYMENT.md,
"When the ledger and its anchor disagree".

It appends one `anchor_reseal` row naming who accepted it and why, with what
the old anchor said and how many rows the ledger held. The old anchor file is
kept next to the new one as a dated copy. When the two already agree it writes
nothing.

Connection: POSTGRES_HOST/PORT/DB/USER (defaults localhost:5432
iceberg/iceberg) and POSTGRES_PASSWORD (required, no default); --db overrides
POSTGRES_DB. ICEBERG_LEDGER_RUNTIME_USER / ICEBERG_LEDGER_RUNTIME_PASSWORD,
the attestation key and ICEBERG_LEDGER_ANCHOR_PATH must be the writer's own.
"""
import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--by", help="who accepted it; recorded as the row's authorized_by")
    ap.add_argument("--reason", help="why; recorded in the row")
    ap.add_argument("--show", action="store_true",
                    help="print whether the ledger matches its anchor and write nothing")
    ap.add_argument("--db", help="database name (overrides POSTGRES_DB)")
    args = ap.parse_args(argv)
    if not args.show and not (args.by and args.by.strip() and args.reason and args.reason.strip()):
        ap.error("give --show, or both --by and --reason")
    for name in ("POSTGRES_PASSWORD", "ICEBERG_LEDGER_RUNTIME_USER",
                 "ICEBERG_LEDGER_RUNTIME_PASSWORD", "ICEBERG_LEDGER_ANCHOR_PATH"):
        if not os.environ.get(name):
            ap.error(f"{name} is not set")

    from governance.ledger_postgres import PostgreSQLLedger

    ledger = PostgreSQLLedger(
        host=os.environ.get("POSTGRES_HOST", "localhost"),
        port=int(os.environ.get("POSTGRES_PORT", "5432")),
        dbname=args.db or os.environ.get("POSTGRES_DB", "iceberg"),
        user=os.environ.get("POSTGRES_USER", "iceberg"),
        password=os.environ["POSTGRES_PASSWORD"],
        # No boot-time marker: it would be sealed before anyone accepted.
        append_policy_marker=False, defer_anchor_check=True)
    try:
        if args.show:
            problem = ledger.anchor_problem()
            print(f"head anchor ...... {problem or 'matches the ledger'}")
            return 1 if problem else 0
        result = ledger.accept_and_reseal_anchor(args.by, args.reason)
    finally:
        ledger.pool.closeall()

    if result["status"] == "unchanged":
        print("The ledger already matches its head anchor; nothing written")
        return 0
    print(f"accepted ......... {result['found']}")
    print(f"recorded by ...... {args.by.strip()} (row hash {result['current_hash']})")
    print(f"old anchor kept .. {result['kept_anchor'] or 'there was none'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
