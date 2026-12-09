#!/usr/bin/env python3
"""Record that a reviewer's key stops counting for a Binding Precedent lens.

Thin CLI over `PostgreSQLLedger.record_reviewer_revocation()`. It appends
one `reviewer_revocation` row to the ledger, naming who decided. From that
row forward the reviewer's sign-off acknowledges nothing under that lens
identity. Sign-offs made before the row stand, and the casebook is kept.

There is no un-revoke. A reviewer who should count again is declared in a
new lens version. Asking to revoke someone the chain already revokes
writes nothing.

    --lens      the lens identity, which names its counterparty, e.g.
                regulatory:acme_lending/mortgage_precedent:1.0
    --reviewer  the reviewer's name as the sealed roster declares it
    --by        who decided (required to revoke)
    --roster    the reviewer roster file the lens was built from; when given,
                a name it does not declare is refused before anything is
                written (the ledger seals the roster's hash, not its names)
    --show      list who is revoked for --lens and write nothing

Connection: POSTGRES_HOST / POSTGRES_PORT / POSTGRES_DB / POSTGRES_USER,
POSTGRES_PASSWORD (required, no default), and
ICEBERG_LEDGER_RUNTIME_USER / ICEBERG_LEDGER_RUNTIME_PASSWORD (both required
here, no default: this script writes).
"""
import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--lens", required=True, help="lens identity")
    ap.add_argument("--reviewer", help="reviewer name, as declared in the sealed roster")
    ap.add_argument("--by", help="who decided (required to revoke)")
    ap.add_argument("--show", action="store_true", help="list who is revoked; write nothing")
    ap.add_argument("--roster", help="reviewer roster file; refuse a name it does not declare")
    ap.add_argument("--db", help="database name (default: POSTGRES_DB or iceberg)")
    args = ap.parse_args(argv)

    if not args.lens.strip():
        ap.error("--lens is empty")
    from regulatory_cassettes.binding_precedent import counterparty_of
    if counterparty_of(args.lens) is None:
        ap.error(f"--lens {args.lens!r} names no counterparty: a Binding Precedent lens "
                 f"identity is regulatory:<counterparty_id>/<name>:<version>, and a "
                 f"revocation under any other identity revokes no one")
    if args.show == bool(args.reviewer):
        ap.error("give exactly one of --reviewer (to revoke) or --show")
    if args.reviewer and not args.reviewer.strip():
        ap.error("--reviewer is empty")
    if args.reviewer and args.reviewer != args.reviewer.strip():
        ap.error(f"--reviewer {args.reviewer!r} has leading or trailing spaces: give the "
                 f"name exactly as the sealed roster declares it")
    if args.reviewer and not (args.by or "").strip():
        ap.error("--by is required: a revocation made by no one revokes nothing")
    if args.reviewer and args.roster:
        import json
        try:
            with open(args.roster, encoding="utf-8") as handle:
                declared = json.load(handle)
        except (OSError, ValueError) as exc:
            ap.error(f"--roster {args.roster!r} cannot be read: {exc}")
        if not isinstance(declared, dict) or args.reviewer not in declared:
            ap.error(f"--reviewer {args.reviewer!r} is not declared in the roster "
                     f"{args.roster!r}: a revocation of a name no roster declares "
                     f"revokes no one")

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
            revoked = ledger.revoked_reviewers(args.lens)
            print(f"{args.lens}: " + (", ".join(revoked) if revoked else "no reviewer is revoked"))
            return 0
        made = ledger.record_reviewer_revocation(args.lens, args.reviewer, args.by.strip())
    finally:
        ledger.close()

    if made["status"] == "unchanged":
        print(f"{args.lens}: {args.reviewer} is already revoked; nothing written")
    else:
        print(f"{args.lens}: {args.reviewer} is revoked from this row, recorded by "
              f"{args.by.strip()} (row hash {made['current_hash']})"
              + ("" if args.roster else "; the name was not checked against a roster "
                 "(give --roster to check it)"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
