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
               the ledger holds for that counterparty, does each of those
               rows' hashes recompute, and does every decision row a lens
               of the counterparty screened carry, as its bar head, the
               last bar row recorded before it
    slip       (optional, with --slip) one person's slip: CLEAN, or the
               finding (BREAK, OMITTED, BAR_RAISED_WITHOUT_NOTICE, VOID);
               with --export, held to the person's own decision row as its
               receipt, once that row's hash recomputes

It prints one line per question and ends with exactly one of

    CONSISTENT
    INCONSISTENT   followed by the first reason

Exit code zero only on CONSISTENT.

    python3 tools/verify_bar.py --bundle bundle.json --counterparty acme \\
        --signer-pub <key> --witness-pub <twin key> --roster roster.json --lens <lens>
    python3 tools/verify_bar.py --bundle bundle.json --counterparty acme \\
        --signer-pub <key> --witness-pub <twin key> --roster roster.json --lens <lens> \\
        --export ledger.json --anchor ledger.anchor --trusted-fingerprints <fp> \\
        --key-file keys.txt --slip slip.json

The keys, the genesis roster and the watched lens are never read from the
bundle: a bundle that names its own key proves only that someone signed it,
a chain that names its own reviewers proves only that someone chose them, and
a chain that names its own lens proves only that someone chose which bar to
watch (round 6, R6-1). A bundle that names a different key from
the pinned one is INCONSISTENT.

Whether the rows are the ledger's rows. With --export the tool walks the
export's hash chain before reading any receipt or bar head, and holds the
export to the head anchor and the attestation keys you trust (the same check
as tools/verify_receipts.py). --export therefore needs --anchor and
--trusted-fingerprints (round 6, R6-5): a rewritten export re-hashed row by
row passes the walk alone and fails the anchor. Without an anchor the walk
is not shown to be the ledger's own, and the output says so.

What this does NOT check. Whether the bar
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
from regulatory_cassettes.binding_precedent import counterparty_of  # noqa: E402
from verify_receipts import load_export, trusted_keys  # noqa: E402
from verify_receipts import verify as verify_export  # noqa: E402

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


def _output(row: Dict[str, Any]) -> Dict[str, Any]:
    out = row.get("decision_output")
    return json.loads(out) if isinstance(out, str) else (out or {})


def receipt_of(row: Dict[str, Any]) -> Dict[str, Any]:
    """A decision row as the receipt bar_proofs.check_slip holds a slip to."""
    return {"id": int(row["id"]), "current_hash": row.get("current_hash"), "output": _output(row)}


def export_chain_problem(rows: List[Dict[str, Any]]) -> Optional[str]:
    """Where the export stops being one hash chain from genesis, or None:
    every row links to the one before and hashes to its recorded hash. A row
    rewritten and re-hashed in place breaks the next link, so no receipt or
    bar head is read from an export that fails this (round 5, R5-5). Whether
    the chain is the ledger's own, to its head, is the anchor's question
    (tools/verify_receipts.py)."""
    prev = "genesis"
    for row in sorted(rows, key=lambda r: int(r["id"])):
        if row.get("previous_hash") != prev:
            return f"row {row.get('id')} does not link to the row before it"
        if tc.recompute_current_hash(row) != row.get("current_hash"):
            return f"row {row.get('id')} does not recompute to its recorded hash"
        prev = row["current_hash"]
    return None


def head_findings(rows: List[Dict[str, Any]], counterparty: str) -> List[str]:
    """Every decision row screened by a lens of `counterparty` whose stamped
    bar head is not the last bar row of that counterparty before it."""
    last, found = None, []
    for row in rows:
        if row.get("record_kind") in BAR_KINDS:
            data = _data(row)
            if data.get("bar_counterparty") == counterparty:
                entry = data.get("entry") or {}
                last = {"seq": entry.get("seq"), "digest": entry.get("digest")}
        elif row.get("record_kind") == "governance_decision":
            output = _output(row)
            lenses = output.get("live_lenses")
            if not isinstance(lenses, dict) or counterparty not in {counterparty_of(i) for i in lenses}:
                continue
            named = (output.get("bar_heads") or {}).get(counterparty)
            if named != last:
                found.append(f"ledger: decision row {row.get('id')} names bar head {named}, "
                             f"the ledger's head then was {last}")
    return found


def check(bundle: Dict[str, Any], pins: Dict[str, str],
          rows: Optional[List[Dict[str, Any]]] = None,
          slip: Optional[Dict[str, Any]] = None,
          anchor: Optional[Dict[str, Any]] = None,
          keys: Any = None) -> Dict[str, Any]:
    """Every check, as lines and reasons. With `anchor` and `keys` (the head
    anchor and the attestation keys the auditor trusts), the export is also
    held to the ledger's own head and attestations, the way
    tools/verify_receipts.py holds it (round 6, R6-5). Without them the export's
    hash chain is walked, which an operator who rewrites a row can satisfy by
    re-hashing every row after it, so the line says the export is not shown to
    be the ledger's own and the verdict is never CONSISTENT (Step 62)."""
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
    try:
        broken = bpf.check_chain(chain, pins)
    except Exception as exc:  # a malformed chain is a finding, never a crash (R5-3)
        broken = f"malformed chain ({type(exc).__name__})"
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
        try:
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
            heads = head_findings(rows, pins["counterparty"])
            for found in heads:
                fail(found)
            if not heads:
                lines.append("ledger: ok, every screened decision names the bar head it was made against")
            broken_export = export_chain_problem(rows)
            if broken_export:
                fail(f"ledger: the export is not one hash chain: {broken_export}")
            else:
                lines.append("ledger: ok, the export is one hash chain from genesis")
            if anchor is None or keys is None:
                lines.append("ledger: not anchored: the export is not checked against its head anchor, "
                             "so it is not shown to be the ledger's own")
            else:
                verdict, row_id, reason, _note = verify_export(rows, anchor, keys)
                if verdict == "VERIFIED":
                    lines.append("ledger: ok, the export is the ledger's own, to its anchored head")
                else:
                    where = "-" if row_id is None else row_id
                    fail(f"ledger: not the ledger's own: {verdict} row={where} {reason}")
        except Exception as exc:  # a malformed export is a finding, never a crash
            fail(f"ledger: malformed export ({type(exc).__name__})")

    if slip is not None:
        try:
            receipt = None
            if rows is not None:
                mine = [row for row in rows if row.get("record_kind") == "governance_decision"
                        and row.get("current_hash") == (slip or {}).get("decision_row_hash")]
                receipt = receipt_of(mine[0]) if mine else {"id": None}
                # A receipt is evidence only if its row hashes to what it
                # claims: an edited bar head under the real hash is refused (R4-10).
                if mine and tc.recompute_current_hash(mine[0]) != mine[0].get("current_hash"):
                    result = bpf._void(f"my decision row {mine[0].get('id')} does not recompute "
                                       f"to its recorded hash")
                elif export_chain_problem(rows):
                    result = bpf._void("the export is not one hash chain, so it holds no receipt")
                else:
                    result = bpf.check_slip(slip, chain, pins, receipt)
            else:
                result = bpf.check_slip(slip, chain, pins, receipt)
            if result.get("verdict") == bpf.VERDICT_CLEAN:
                lines.append("slip: CLEAN")
            else:
                fail(f"slip: {result.get('verdict')} {'; '.join(result.get('findings') or [])}".rstrip())
        except Exception as exc:  # a malformed slip or export is a finding, never a crash
            fail(f"slip: VOID malformed input ({type(exc).__name__})")

    # Step 62: an export held to no anchor cannot end CONSISTENT. Added only when
    # nothing else failed, so any other finding stays the first reason.
    if rows is not None and (anchor is None or keys is None) and not reasons:
        reasons.append("ledger: not anchored: an export needs its head anchor and the trusted keys")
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
    ap.add_argument("--roster", required=True,
                    help="JSON file mapping each genesis reviewer to their base64 public key, as the "
                         "twin's configuration pins it, never read from the bundle")
    ap.add_argument("--lens", required=True,
                    help="the lens identity whose bar is watched, pinned by you, never read from the bundle")
    ap.add_argument("--export", help="ledger export JSON (scripts/export_ledger.py) to match the chain against")
    ap.add_argument("--anchor", help="head anchor file (ICEBERG_LEDGER_ANCHOR_PATH); required with --export")
    ap.add_argument("--trusted-fingerprints",
                    help="comma-separated attestation key fingerprints you trust; required with --export")
    ap.add_argument("--key-file", help="attestation keys, one per line; the environment is read too")
    ap.add_argument("--slip", help="one person's slip (JSON) to check against the chain")
    args = ap.parse_args(argv)
    if args.export and not (args.anchor and args.trusted_fingerprints):
        ap.error("--export is held to the ledger's own head: give --anchor and --trusted-fingerprints "
                 "(round 6, R6-5)")
    keys = None
    if args.export:
        try:
            keys = trusted_keys(args.key_file, args.trusted_fingerprints.split(","))
        except OSError as exc:
            print(f"{INCONSISTENT}   cannot read the key file ({type(exc).__name__})")
            return 1
        if keys.is_empty():
            print("no trusted key material: none of the held keys matches --trusted-fingerprints "
                  "(supply --key-file or ICEBERG_LEDGER_ATTESTATION_KEY)", file=sys.stderr)
            return 2
    try:
        rows = load_export(args.export) if args.export else None
    except (OSError, ValueError, RecursionError) as exc:   # a malformed export is a verdict, never a traceback (R6-6)
        print(f"{INCONSISTENT}   ledger: the export cannot be read ({exc})")
        return 1
    try:
        anchor = tc.read_head_anchor(args.anchor) if args.export else None
        slip = _load(args.slip) if args.slip else None
        bundle = _load(args.bundle)
        roster = _load(args.roster)
    except tc.CustodyError as exc:
        print(f"{INCONSISTENT}   ledger: the head anchor cannot be read ({exc})")
        return 1
    except (OSError, ValueError, RecursionError) as exc:   # an unreadable file is a finding, never a traceback
        print(f"{INCONSISTENT}   cannot read an input file ({type(exc).__name__})")
        return 1
    pins = {"counterparty": args.counterparty, "signer": args.signer_pub.strip(),
            "witness": args.witness_pub.strip(), "roster": roster, "lens": args.lens.strip()}
    result = check(bundle, pins, rows, slip, anchor=anchor, keys=keys)
    print("\n".join(report(result)))
    return 0 if result["verdict"] == CONSISTENT else 1


if __name__ == "__main__":
    raise SystemExit(main())
