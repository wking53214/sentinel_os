#!/usr/bin/env python3
"""signed_digests -- what this ledger says SIGNET signed, for `signet match-log`.

SIGNET keeps a log of every signature it makes, in a file the ledger's writer
cannot touch. This tool writes the other side of the comparison: one line for
each row that carries a SIGNET signature, in row order, holding the SHA-256 of
the exact bytes that were signed and the row's id.

    python3 tools/signed_digests.py --export ledger.json \\
        --signet-registry registry.json --signet-root-key <64 hex> > list.txt
    signet match-log --log signatures.log --purpose sentinel-ledger-row --list list.txt

Where the registry has a purpose of its own for what a person did, run both
commands again with `--purpose sentinel-ledger-person`. A list holds the rows of
one purpose, and stderr says how many rows the other has.

Copy SIGNET's log first and export the ledger second. A signature whose row
was removed or rewritten, a row SIGNET never signed, and rows in another order
each come out by name. That is how a ledger that was rebuilt and signed again
is found: it passes verify_receipts.py and verify_chain, and the first set of
signatures is still in the log.

The bytes are rebuilt from the row's content, never read from it. A row whose
signature does not hold is named on stderr and left out, the rest of the list
is still written, and the exit code is 1. This tool checks nothing else: run
verify_receipts.py on the same export as well. It
opens no database connection and needs no secret.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
for _path in (_HERE, os.path.join(os.path.dirname(_HERE), "sentinel_os")):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import twin_custody as tc  # noqa: E402
from governance import authorized_by_attestation as att  # noqa: E402
from governance.signet_attestation import ENV_REGISTRY, ENV_ROOT_KEY, verifier_from_env  # noqa: E402
from verify_receipts import load_export  # noqa: E402


def digests(rows, label: bytes):
    """(digest, row id) for each row that carries a SIGNET signature."""
    for row in rows:
        if att.signed_by_signet(row.get(att.SIGNATURE_FIELD)):
            signed = att.signet_row_payload(label, row.get("authorized_by"), row.get("previous_hash"),
                                            row.get("record_kind"), tc.content_prehash_of(row))
            yield hashlib.sha256(signed).hexdigest(), row["id"]


def _signet_signed(row, verifier) -> bool:
    """The signature holds under a listed key, and the row's hash is the hash of its content. Anybody who may insert
    can add a row that only says so, or copy a signed one, and `signet match-log` refuses a whole list for one."""
    try:
        return (tc.signet_row_key(row, att.KeySet(None, signet=verifier)) is not None
                and tc.recompute_current_hash(row) == row.get("current_hash"))
    except Exception:  # a row of any shape
        return False


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--export", required=True, help="ledger export JSON (scripts/export_ledger.py)")
    ap.add_argument("--signet-registry", help="SIGNET's signed registry file")
    ap.add_argument("--signet-root-key", help="SIGNET's root public key, 64 hex, from outside that file")
    ap.add_argument("--purpose", help="list the rows signed for this purpose (default: the ordinary rows)")
    args = ap.parse_args(argv)
    for name, given in ((ENV_REGISTRY, args.signet_registry), (ENV_ROOT_KEY, args.signet_root_key)):
        if given:
            os.environ[name] = given
    try:
        verifier = verifier_from_env()
        if verifier is None:
            raise ValueError("no registry given: --signet-registry and --signet-root-key")
        rows = load_export(args.export)
        held = [row for row in rows if _signet_signed(row, verifier)]
        purpose = args.purpose or verifier.row_purpose
        if purpose not in (verifier.row_purpose, verifier.person_purpose):
            raise ValueError(f"no row of this ledger is signed for {purpose!r}")
        mine = [row for row in held if verifier.purpose_of(row.get("record_kind")) == purpose]
        lines = [f"{digest} {row_id}\n" for digest, row_id in digests(mine, verifier.registry.purposes[purpose])]
    except (RuntimeError, ValueError, OSError) as exc:
        print(f"cannot list the signed rows: {exc}", file=sys.stderr)
        return 2
    sys.stdout.writelines(lines)
    if len(mine) < len(held):
        other = verifier.person_purpose if purpose == verifier.row_purpose else verifier.row_purpose
        print(f"{len(held) - len(mine)} row(s) are signed for {other}: list them with --purpose {other}",
              file=sys.stderr)
    listed = {row["id"] for row in held}
    left_out = [row["id"] for row in rows
                if att.signed_by_signet(row.get(att.SIGNATURE_FIELD)) and row["id"] not in listed]
    for row_id in left_out:
        print(f"row {row_id} says SIGNET signed it and that does not hold; it is not in the list", file=sys.stderr)
    return 1 if left_out else 0


if __name__ == "__main__":
    raise SystemExit(main())
