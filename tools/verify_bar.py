#!/usr/bin/env python3
"""verify_bar -- offline witness check of one counterparty's Precedent Transparency bar.

For the customer's twin, an examiner, or anyone the signer's witness bundle
was handed to. Opens no database connection. Takes the bundle the signer
service writes (bar_signer.witness_bundle: the chain and every opening) and
the signer's public key, pinned by the caller, and answers:

    chain      is every entry signed under the pinned key, numbered from
               zero, linked to the one before, and for one counterparty
    openings   do the openings match the roots the chain commits to
    bar        did coverage of any cell fall without a notice signed by a
               quorum of the roster in force (BAR_RAISED_WITHOUT_NOTICE), and
               does every commitment cover each case at least as strong as one
               it covers (BAR_NOT_UPWARD_CLOSED)
    ledger     (optional, with --export) is the chain exactly the bar rows
               the ledger holds for that counterparty, and does each of
               those rows' hashes recompute
    slip       (optional, with --slip) one person's slip: CLEAN, or the
               finding (BREAK, OMITTED, BAR_RAISED_WITHOUT_NOTICE, VOID)

It prints one line per question and ends with exactly one of

    CONSISTENT
    INCONSISTENT   followed by the first reason

Exit code zero only on CONSISTENT.

    python3 tools/verify_bar.py --bundle bundle.json --counterparty acme \\
        --signer-pub <key> --witness-pub <twin key>
    python3 tools/verify_bar.py --bundle bundle.json --counterparty acme \\
        --signer-pub <key> --witness-pub <twin key> --export ledger.json --slip slip.json

The key is never read from the bundle: a bundle that names its own key
proves only that someone signed it. A bundle that names a different key from
the pinned one is INCONSISTENT.

What this does NOT check. Whether the rows are the ledger's rows: run
tools/verify_receipts.py on the same export first, which checks every row
hash, the chain links, the head anchor and the signatures. Whether the bar
each commitment seals is the bar the decision rows hold: that needs every
decision row and the lens profile, and is the signer's own computation
(precedent_transparency.bar_bits), which an examiner with the full export
can rerun. And the bundle reveals every cell's coverage, so it goes to the
twin or an examiner, never to a decided person, who gets a slip.

Every check is the library's own function (bar_proofs, precedent_transparency,
twin_custody), so this tool adds no second implementation that could drift.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any, Dict, List, Optional

_HERE = os.path.dirname(os.path.abspath(__file__))
_KERNEL = os.path.join(os.path.dirname(_HERE), "sentinel_os")
for _path in (_KERNEL, _HERE):
    if _path not in sys.path:
        sys.path.insert(0, _path)

import bar_proofs as bpf  # noqa: E402
import precedent_transparency as pt  # noqa: E402
import twin_custody as tc  # noqa: E402
from canonical_fields import BAR_RECORD_KINDS  # noqa: E402
from verify_receipts import load_export  # noqa: E402

CONSISTENT = "CONSISTENT"
INCONSISTENT = "INCONSISTENT"
BAR_KINDS = BAR_RECORD_KINDS


def _data(row: Dict[str, Any]) -> Dict[str, Any]:
    data = row.get("data")
    return json.loads(data) if isinstance(data, str) else (data or {})


def ledger_chain(rows: List[Dict[str, Any]], counterparty: str) -> List[Dict[str, Any]]:
    """The bar rows of one counterparty, in ledger order."""
    return [row for row in rows if row.get("record_kind") in BAR_KINDS
            and _data(row).get("bar_counterparty") == counterparty]


def check(bundle: Dict[str, Any], pins: Dict[str, str],
          rows: Optional[List[Dict[str, Any]]] = None,
          slip: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    lines: List[str] = []
    reasons: List[str] = []

    def fail(line: str) -> None:
        lines.append(line)
        reasons.append(line)

    chain = bundle.get("chain") if isinstance(bundle, dict) else None
    if not isinstance(chain, list) or not chain:
        fail("chain: the bundle carries no chain")
        return {"verdict": INCONSISTENT, "lines": lines, "reasons": reasons}
    named = bundle.get("signer_public_key")
    signer_pub = pins.get("signer") if isinstance(pins, dict) else None
    if named is not None and named != signer_pub:
        fail("chain: the bundle names a signer key other than the pinned one")
    named_witness = bundle.get("witness_public_key")
    if named_witness is not None and named_witness != (pins or {}).get("witness"):
        fail("chain: the bundle names a witness key other than the pinned one")
    broken = bpf.check_chain(chain, pins)
    if broken:
        fail(f"chain: {broken}")
    else:
        lines.append(f"chain: ok, {len(chain)} entries for {chain[0].get('counterparty')!r}")

    if not broken:
        try:
            raised = pt.raised_cells(chain, bundle.get("openings") or [])
        except ValueError as exc:
            fail(f"openings: {exc}")
            raised = None
        except Exception as exc:  # malformed openings are a finding, never a crash
            fail(f"openings: malformed ({type(exc).__name__})")
            raised = None
        if raised is not None:
            lines.append("openings: ok, every entry's openings match its root")
            if raised:
                for found in raised:
                    fail(f"bar: cell {found['cell']} {found['finding']}")
            else:
                lines.append("bar: ok, no cell's coverage fell without a quorum notice")
            for found in pt.closure_findings(chain, bundle["openings"]):
                fail(f"bar: seq {found['seq']} {found['finding']}")

    if rows is not None:
        held = ledger_chain(rows, pins["counterparty"])
        entries = [_data(row).get("entry") for row in held]
        if entries != chain:
            fail(f"ledger: the export holds {len(held)} bar rows for this counterparty "
                 f"and they are not the bundle's chain")
        else:
            bad = next((row.get("id") for row in held
                        if tc.recompute_current_hash(row) != row.get("current_hash")), None)
            if bad is not None:
                fail(f"ledger: bar row {bad} does not recompute to its recorded hash")
            else:
                lines.append(f"ledger: ok, the chain is the export's {len(held)} bar rows")

    if slip is not None:
        result = bpf.check_slip(slip, chain, pins)
        if result.get("verdict") == bpf.VERDICT_CLEAN:
            lines.append("slip: CLEAN")
        else:
            fail(f"slip: {result.get('verdict')} {'; '.join(result.get('findings') or [])}".rstrip())

    return {"verdict": INCONSISTENT if reasons else CONSISTENT, "lines": lines, "reasons": reasons}


def report(result: Dict[str, Any]) -> List[str]:
    out = list(result["lines"])
    if result["verdict"] == CONSISTENT:
        out.append(CONSISTENT)
    else:
        out.append(f"{INCONSISTENT}   {result['reasons'][0]}")
    return out


def _load(path: str) -> Any:
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bundle", required=True, help="witness bundle JSON (bar_signer.witness_bundle)")
    ap.add_argument("--signer-pub", required=True,
                    help="base64 Ed25519 public key of the signer, pinned by you, never read from the bundle")
    ap.add_argument("--witness-pub", required=True,
                    help="base64 Ed25519 public key of the customer's twin that countersigns the chain")
    ap.add_argument("--counterparty", required=True,
                    help="the counterparty whose bar this is, pinned by you, never read from the bundle")
    ap.add_argument("--export", help="ledger export JSON (scripts/export_ledger.py) to match the chain against")
    ap.add_argument("--slip", help="one person's slip (JSON) to check against the chain")
    args = ap.parse_args(argv)
    rows = load_export(args.export) if args.export else None
    slip = _load(args.slip) if args.slip else None
    pins = {"counterparty": args.counterparty, "signer": args.signer_pub.strip(),
            "witness": args.witness_pub.strip()}
    result = check(_load(args.bundle), pins, rows, slip)
    print("\n".join(report(result)))
    return 0 if result["verdict"] == CONSISTENT else 1


if __name__ == "__main__":
    raise SystemExit(main())
