#!/usr/bin/env python3
"""signed_digests -- what this ledger says SIGNET signed, for `signet match-log`.

SIGNET keeps a log of every signature it makes, in a file the ledger's writer
cannot touch. This tool writes the other side of the comparison: one line for
each row that carries a SIGNET signature, in row order, holding the SHA-256 of
the exact bytes that were signed and the row's id.

    python3 tools/signed_digests.py --export ledger.json \\
        --signet-registry registry.json --signet-root-key <64 hex> > list.txt
    signet match-log --log signatures.log --purpose sentinel-ledger-row --list list.txt

Copy SIGNET's log first and export the ledger second. A signature whose row
was removed or rewritten, a row SIGNET never signed, and rows in another order
each come out by name. That is how a ledger that was rebuilt and signed again
is found: it passes verify_receipts.py and verify_chain, and the first set of
signatures is still in the log.

The bytes are rebuilt from the row's content, never read from it. This tool
checks nothing else: run verify_receipts.py on the same export as well. It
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


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--export", required=True, help="ledger export JSON (scripts/export_ledger.py)")
    ap.add_argument("--signet-registry", help="SIGNET's signed registry file")
    ap.add_argument("--signet-root-key", help="SIGNET's root public key, 64 hex, from outside that file")
    args = ap.parse_args(argv)
    for name, given in ((ENV_REGISTRY, args.signet_registry), (ENV_ROOT_KEY, args.signet_root_key)):
        if given:
            os.environ[name] = given
    try:
        verifier = verifier_from_env()
        if verifier is None:
            raise ValueError("no registry given: --signet-registry and --signet-root-key")
        lines = [f"{digest} {row_id}\n" for digest, row_id in digests(load_export(args.export), verifier.row_label)]
    except (RuntimeError, ValueError, OSError) as exc:
        print(f"cannot list the signed rows: {exc}", file=sys.stderr)
        return 2
    sys.stdout.writelines(lines)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
