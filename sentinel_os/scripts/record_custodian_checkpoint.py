#!/usr/bin/env python3
"""Keep a copy of one custodian checkpoint, in the twin or on the ledger.

Asks the neutral custodian (twin_custodian.py) for a signed checkpoint of
one replica's chain of its audit log, refuses it unless the custodian log
key recorded at setup signed it, and keeps the copy in one place:

    --into twin     the customer's own custody log on the twin receiver,
                    signed with the customer's key (the customer runs this)
    --into ledger   a custodian_checkpoint row on Sentinel's ledger, naming
                    who ran it (Sentinel's operator runs this)

The probe (twin_probe.py) holds the custodian's log, as served at probe
time, to every copy kept either way: a log shorter than a copy, or one that
differs from it, means the custodian removed or rewrote history it had
signed for, and copies in the two places that disagree mean it showed two
histories. Run it on a schedule from both sides; nothing in the library
runs it on its own.

    python3 scripts/record_custodian_checkpoint.py --into twin \\
        --custodian-url https://custodian.example --replica-id site-a \\
        --custodian-log-key KEY --receiver-url https://twin.example \\
        --ship-token-file ship.tok --sign-key-file customer.key

    python3 scripts/record_custodian_checkpoint.py --into ledger \\
        --custodian-url https://custodian.example --replica-id site-a \\
        --custodian-log-key KEY --by "sentinel-ops:checkpoint-job"

Ledger connection: POSTGRES_HOST/PORT/DB/USER (defaults localhost:5432
iceberg/iceberg) and POSTGRES_PASSWORD (required, no default); the ledger
opens as the restricted runtime role ICEBERG_LEDGER_RUNTIME_USER /
ICEBERG_LEDGER_RUNTIME_PASSWORD (both required, no default: this writes).
"""
import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))


def _read(path: str) -> str:
    with open(path, encoding="utf-8") as fh:
        return fh.read().strip()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--into", required=True, choices=("twin", "ledger"))
    ap.add_argument("--custodian-url", required=True)
    ap.add_argument("--replica-id", required=True)
    ap.add_argument("--custodian-log-key", required=True,
                    help="the custodian's log signing key, recorded at setup")
    ap.add_argument("--receiver-url", help="twin receiver (--into twin)")
    ap.add_argument("--ship-token-file", help="file holding the replica's ship token (--into twin)")
    ap.add_argument("--sign-key-file", help="the customer's signing key (--into twin)")
    ap.add_argument("--actor", default="customer", help="custody-log actor (--into twin)")
    ap.add_argument("--by", help="who ran it; the ledger row's authorized_by (--into ledger)")
    ap.add_argument("--db", help="database name (overrides POSTGRES_DB)")
    args = ap.parse_args(argv)

    if args.into == "twin":
        missing = [f for f in ("receiver_url", "ship_token_file", "sign_key_file")
                   if not getattr(args, f)]
        if missing:
            ap.error("--into twin needs " + ", ".join("--" + m.replace("_", "-") for m in missing))
    else:
        if not (args.by and args.by.strip()):
            ap.error("--by is required: a copy kept by no one names no one to ask")
        for var in ("POSTGRES_PASSWORD", "ICEBERG_LEDGER_RUNTIME_USER",
                    "ICEBERG_LEDGER_RUNTIME_PASSWORD"):
            if not os.environ.get(var):
                ap.error(f"{var} is not set")

    from twin_probe import fetch_checkpoint, keep_checkpoint_in_twin

    try:
        checkpoint = fetch_checkpoint(args.custodian_url, args.replica_id,
                                      args.custodian_log_key)
    except ValueError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2

    if args.into == "twin":
        result = keep_checkpoint_in_twin(args.receiver_url, args.replica_id,
                                         _read(args.ship_token_file),
                                         _read(args.sign_key_file), checkpoint,
                                         actor=args.actor)
        print(f"kept in twin custody log at seq {result.get('seq')}: chain "
              f"{checkpoint['chain']} at seq {checkpoint['seq']}")
        return 0

    from governance.ledger_postgres import PostgreSQLLedger

    ledger = PostgreSQLLedger(
        host=os.environ.get("POSTGRES_HOST", "localhost"),
        port=int(os.environ.get("POSTGRES_PORT", "5432")),
        dbname=args.db or os.environ.get("POSTGRES_DB", "iceberg"),
        user=os.environ.get("POSTGRES_USER", "iceberg"),
        password=os.environ["POSTGRES_PASSWORD"])
    try:
        result = ledger.record_custodian_checkpoint(checkpoint, args.custodian_log_key,
                                                    args.by.strip())
    finally:
        ledger.pool.closeall()
    print(f"{result['status']}: chain {checkpoint['chain']} at seq {checkpoint['seq']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
