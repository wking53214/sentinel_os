#!/usr/bin/env python3
"""verify_receipts -- offline verification of a sentinel_os ledger export.

The artifact shown to a buyer or an auditor. Takes a ledger export file, the
head anchor file and a list of trusted key fingerprints, opens no database
connection, and prints exactly one of

    VERIFIED
    TAMPERED      the row's bytes are not what was hashed, or the chain is broken
    TRANSPLANTED  a verdict was moved onto content it was not issued for
    SEED_FORGED   the agent, not the server, chose the gate order
    TRUNCATED     the chain is shorter than, or diverges from, its anchor
    UNATTESTED    an accountable claim without a signature after enforcement
                  began, a decision with no service name or signature after
                  a decision_attestation row, a row naming no one of a
                  kind that always does, a key that is not trusted, or a case
                  its source did not sign
    UNSCREENED, UNEVIDENCED, DOWNGRADED
                  a decision below a floor a person had enforced: no regulatory
                  lens, no observed event, or a weaker reasoning mode than its
                  node was held to

followed, for a failure, by the first failing row id and the reason. Exit code
zero only on VERIFIED. A VERIFIED chain holding decisions written before
verdicts were bound to their input says so on a second line,
`  decision_rows_without_subject_digest: N row(s) ...`: their rows are
verified, their verdicts are not bound, and they are never counted as bound.
A VERIFIED chain with rows after the anchor's count says so on the next line,
`  rows_after_last_anchor_unkeyed: N row(s) ...`: an older anchor vouches
only for the rows it sealed, and the rows after them are held by the unkeyed
chain alone. Neither line changes the verdict or the exit code.

    python3 tools/verify_receipts.py --export ledger.json --anchor ledger.anchor \\
        --trusted-fingerprints 0123456789abcdef --key-file keys.txt

Key material: the attestation is HMAC-SHA256, so checking it needs the key,
not only its fingerprint. Keys come from --key-file (one per line) and from
the same ICEBERG_LEDGER_ATTESTATION_KEY* environment the ledger reads. A key
counts only if its fingerprint (governance/authorized_by_attestation
.key_fingerprint) is in --trusted-fingerprints; every other key is ignored.
Rows signed by SIGNET need no secret: --signet-registry names its signed
registry file and --signet-root-key the root public key it is checked with (or
the ICEBERG_LEDGER_SIGNET_REGISTRY and _ROOT_KEY environment). A ledger that
switched to SIGNET part way needs both kinds.
With no trusted key material the tool refuses to run rather than print a
verdict it could not have checked.

Every check is the witness's own (sentinel_os/twin_custody.py): the same code
the twin runs, over the same shipped columns, so this tool adds no second
implementation that could drift from the ledger.

The export is the JSON written by sentinel_os/scripts/export_ledger.py:
{"format": "sentinel_os.ledger_export.v1", "columns": [...], "rows": [...]}
with every shipped column per row, in id order.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any, Dict, List

_HERE = os.path.dirname(os.path.abspath(__file__))
_KERNEL = os.path.join(os.path.dirname(_HERE), "sentinel_os")
if _KERNEL not in sys.path:
    sys.path.insert(0, _KERNEL)

import twin_custody as tc  # noqa: E402
from governance import authorized_by_attestation as att  # noqa: E402
from governance.evidence_floor import UNEVIDENCED  # noqa: E402
from governance.lens_floor import UNSCREENED  # noqa: E402
from governance.signet_attestation import ENV_REGISTRY, ENV_ROOT_KEY  # noqa: E402
from governance.strictness_floor import DOWNGRADED  # noqa: E402
from witness_checks import floor_findings  # noqa: E402

EXPORT_FORMAT = "sentinel_os.ledger_export.v1"
UNKEYED_TAIL = "rows_after_last_anchor_unkeyed"
VERDICTS = ("VERIFIED", tc.VIOLATION_TAMPERED, tc.VIOLATION_TRANSPLANTED,
            tc.VIOLATION_SEED_FORGED, tc.VIOLATION_TRUNCATED, tc.VIOLATION_UNATTESTED,
            UNSCREENED, UNEVIDENCED, DOWNGRADED)
FLOOR_WORDS = {"lens": UNSCREENED, "evidence": UNEVIDENCED, "strictness": DOWNGRADED}


def _once_each(pairs: List[Any]) -> Dict[str, Any]:
    """A JSON object that names nothing twice. A reader sees the first value and the check would use the last."""
    found = dict(pairs)
    if len(found) != len(pairs):
        raise ValueError("an object in it names one field twice")
    return found


def load_export(path: str) -> List[Dict[str, Any]]:
    """The export's rows in id order. Anything that is not an export of rows
    with ids raises ValueError, so each command prints a verdict and never a
    traceback (round 6, R6-6)."""
    with open(path, "r", encoding="utf-8") as fh:
        export = json.load(fh, object_pairs_hook=_once_each)
    if not isinstance(export, dict) or export.get("format") != EXPORT_FORMAT:
        raise ValueError(f"{path}: not a {EXPORT_FORMAT} export")
    rows = export.get("rows")
    if not isinstance(rows, list):
        raise ValueError(f"{path}: export carries no rows list")
    if not all(isinstance(r, dict) for r in rows):
        raise ValueError(f"{path}: a row is not an object")
    try:
        return sorted(({**r, "id": int(r["id"])} for r in rows), key=lambda r: r["id"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(f"{path}: a row has no usable id ({type(exc).__name__})") from exc


def trusted_keys(key_file: str | None, fingerprints: List[str]) -> att.KeySet:
    """Every key we hold whose fingerprint the auditor trusts, and no other."""
    held: List[bytes] = []
    if key_file:
        with open(key_file, "r", encoding="utf-8") as fh:
            held.extend(line.strip().encode("utf-8") for line in fh if line.strip())
    env = att.attestation_keyset()
    held.extend(env.trusted)
    held.extend(env.retired)
    wanted = {fp.strip() for fp in fingerprints if fp.strip()}
    return att.KeySet(None, previous=[k for k in held if att.key_fingerprint(k) in wanted],
                      signet=env.signet)


def below_floor(rows: List[Dict[str, Any]]):
    """(row_id, verdict, reason) of the first decision below a floor enforced
    before it, or None. For rows that verify: a false one sets no floor."""
    found = [(row_id, FLOOR_WORDS[name], f"{detail}; the {name} floor has been enforced since row {since}")
             for name, findings in floor_findings(rows).items() for row_id, detail, since in findings["enforced"]]
    return min(found, key=lambda f: f[0], default=None)


def verify(rows: List[Dict[str, Any]], anchor: Dict[str, Any], keys: att.KeySet):
    """(verdict, row_id, reason, note). note is a second finding worth
    printing beside the verdict (the anchor, when a row failed first)."""
    failing = tc.verify_rows(rows, keys, whole=True) or below_floor(rows)
    anchored = tc.check_head_anchor(rows, anchor, keys, tc.signet_switch_row(rows, keys))
    if failing is not None:
        row_id, kind, detail = failing
        note = None
        if anchored is not None:
            note = f"anchor mismatch as well: {anchored[2]}"
        return kind, row_id, detail, note
    if anchored is not None:
        row_id, kind, detail = anchored
        return kind, row_id, detail, None
    return "VERIFIED", None, None, None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--export", required=True, help="ledger export JSON (scripts/export_ledger.py)")
    ap.add_argument("--anchor", required=True, help="head anchor file (ICEBERG_LEDGER_ANCHOR_PATH)")
    ap.add_argument("--trusted-fingerprints", default="",
                    help="comma-separated key fingerprints the auditor trusts; needed unless "
                         "every row was signed by SIGNET")
    ap.add_argument("--key-file", help="attestation keys, one per line; the environment is read too")
    ap.add_argument("--signet-registry", help="SIGNET's signed registry file")
    ap.add_argument("--signet-root-key", help="SIGNET's root public key, 64 hex, from outside that file")
    args = ap.parse_args(argv)
    for name, given in ((ENV_REGISTRY, args.signet_registry), (ENV_ROOT_KEY, args.signet_root_key)):
        if given:
            os.environ[name] = given

    keys = trusted_keys(args.key_file, args.trusted_fingerprints.split(","))
    if keys.is_empty():
        print("no trusted key material: none of the held keys matches --trusted-fingerprints "
              "(supply --key-file or ICEBERG_LEDGER_ATTESTATION_KEY); refusing to print a "
              "verdict that could not be checked", file=sys.stderr)
        return 2
    try:
        rows = load_export(args.export)
        anchor = tc.read_head_anchor(args.anchor)
    except tc.CustodyError as exc:
        print(f"{tc.VIOLATION_TRUNCATED} row=- {exc}")
        return 1
    except (ValueError, RecursionError) as exc:   # a malformed export holds no verifiable chain
        print(f"{tc.VIOLATION_TAMPERED} row=- {exc}")
        return 1
    except OSError as exc:
        print(f"cannot read the export or the anchor ({type(exc).__name__}: {exc})", file=sys.stderr)
        return 1

    verdict, row_id, reason, note = verify(rows, anchor, keys)
    assert verdict in VERDICTS
    if verdict == "VERIFIED":
        print("VERIFIED")
        unbound = tc.unbound_decisions(rows)
        if unbound:
            print(f"  {tc.UNBOUND_DECISIONS}: {len(unbound)} row(s), ids {unbound[0]}.."
                  f"{unbound[-1]}: written before verdicts were bound to their input; "
                  f"the rows are verified, their verdicts are not bound")
        # The anchor vouches for its first `entries` rows. Rows after them are
        # held only by the unkeyed chain, which anyone who can write the export
        # can recompute, so say so rather than let VERIFIED cover them too.
        # The name is the limitation code stack-sentinel reports for the same rows.
        sealed = int(anchor.get("entries") or 0)
        if sealed < len(rows):
            print(f"  {UNKEYED_TAIL}: {len(rows) - sealed} row(s), ids {rows[sealed].get('id')}.."
                  f"{rows[-1].get('id')}: written after the anchor was sealed; the rows "
                  f"verify against the unkeyed chain only, which anyone who can write the "
                  f"export can recompute")
        return 0
    print(f"{verdict} row={row_id if row_id is not None else '-'} {reason}")
    if note:
        print(f"  also: {note}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
