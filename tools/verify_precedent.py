#!/usr/bin/env python3
"""verify_precedent -- offline replay of the Binding Precedent record.

For the party that holds a copy of the ledger and does not run it: a
customer, an auditor, a regulator. Takes a ledger export and the lens as it
was declared, opens no database connection, and answers four questions from
the rows alone:

    sealed lens    is the lens in hand the one whose content hash the ledger
                   recorded when it was inserted
    replay         does every decision's recorded standing against earlier
                   decisions match what the rule gives when it is run again
                   over the same rows, including each reviewer signature
    lens floor     did any decision go unscreened by a lens that had been
                   screening its node, with no recorded removal
    statement      (optional) does an Equal Footing Statement someone was
                   handed match these rows and the signer's public key

It prints one line per question and ends with exactly one of

    CONSISTENT
    INCONSISTENT   followed by the first reason

Exit code zero only on CONSISTENT. An unscreened decision written while the
lens floor was only reported is printed and does not fail; one written after
a floor_policy row enforced the floor does.

    python3 tools/verify_precedent.py --export ledger.json --lens lens.json
    python3 tools/verify_precedent.py --export ledger.json --lens lens.json \\
        --statement statement.json --signer-pub <base64 Ed25519 public key>

What this does NOT check. Whether the rows are the ledger's rows: it
recomputes every row hash and chain link, which catches an edited or dropped
row, but a chain rewritten end to end is consistent with itself. Run
tools/verify_receipts.py on the same export first; it checks the head anchor
and the signatures. And it does not check that the banded facts in a row
are true, only that the bar was applied evenly to what was recorded.

The lens file is JSON: {"name", "version", "profile", "regulation",
"authority"}, the five values the lens was built from. The export is the
JSON written by sentinel_os/scripts/export_ledger.py.

Every check is the library's own function (regulatory_cassettes
.binding_precedent, governance.lens_floor, equal_footing, twin_custody), so
this tool adds no second implementation that could drift from the ledger.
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

import equal_footing as ef  # noqa: E402
import twin_custody as tc  # noqa: E402
from cassette_forensics import compute_cassette_hash  # noqa: E402
from governance.lens_floor import lens_floor_findings  # noqa: E402
from regulatory_cassette_interface import (RegulatoryValidationError,  # noqa: E402
                                           validate_regulatory_cassette)
from regulatory_cassettes import binding_precedent as bp  # noqa: E402
from verify_receipts import load_export  # noqa: E402

LENS_KEYS = ("name", "version", "profile", "regulation", "authority")
INSERTED_KIND = "regulatory_cassette_inserted"
CONSISTENT = "CONSISTENT"
INCONSISTENT = "INCONSISTENT"


def load_lens(path: str) -> Dict[str, Any]:
    with open(path, "r", encoding="utf-8") as fh:
        spec = json.load(fh)
    missing = [key for key in LENS_KEYS if not isinstance(spec, dict) or key not in spec]
    if missing:
        raise SystemExit(f"{path}: lens file is missing {missing}; it needs {list(LENS_KEYS)}")
    return spec


def sealed_lens(rows: List[Dict[str, Any]], spec: Dict[str, Any]) -> Dict[str, Any]:
    """The identity and content hash of the lens in hand, and whether the
    rows recorded that hash when the lens was inserted."""
    lens = bp.BindingPrecedentLens(
        name=spec["name"], version=spec["version"], profile=spec["profile"],
        precedent_source=lambda limit: [], regulation=spec["regulation"],
        authority=spec["authority"])
    try:
        content_hash = compute_cassette_hash(validate_regulatory_cassette(lens))
    except RegulatoryValidationError as exc:
        return {"ok": False, "identity": lens.identity, "content_hash": None,
                "detail": f"the lens in hand is not a valid lens: {exc}"}
    inserted = [row for row in rows if row.get("record_kind") == INSERTED_KIND
                and row.get("cassette_version") == lens.identity]
    result = {"identity": lens.identity, "content_hash": content_hash}
    if not inserted:
        return dict(result, ok=False,
                    detail="the export records no insertion of this lens identity")
    other = [row for row in inserted if row.get("cassette_hash") != content_hash]
    if other:
        return dict(result, ok=False, detail=(
            f"entry {other[0].get('id')} inserted this identity with content hash "
            f"{other[0].get('cassette_hash')}, not the hash of the lens in hand"))
    return dict(result, ok=True,
                detail=f"content hash recorded at entry {inserted[0].get('id')}")


def check(rows: List[Dict[str, Any]], spec: Dict[str, Any],
          statement: Optional[Dict[str, Any]] = None,
          signer_pub: Optional[str] = None) -> Dict[str, Any]:
    """Every answer as data: {"verdict", "reason", "sealed", "rows",
    "replay", "floor", "comparability", "statement"}."""
    sealed = sealed_lens(rows, spec)
    identity, profile = sealed["identity"], spec["profile"]
    reasons: List[str] = []
    if not sealed["ok"]:
        reasons.append(f"sealed lens: {sealed['detail']}")

    failing = tc.verify_rows(rows)
    if failing is not None:
        reasons.append(f"rows: entry {failing[0]} {failing[1]} ({failing[2]})")
    unnamed = next((row.get("id") for row in rows
                    if not isinstance(row.get("record_kind"), str)), None)
    if unnamed is not None:
        # an exported row always names its kind; read without one, a row's
        # decision columns could hold an entry its hash does not cover
        reasons.append(f"rows: entry {unnamed} names no record_kind, so an entry read "
                       f"from it would be covered by no hash")

    replay: Dict[str, Any] = {"ok": False, "checked": 0, "mismatches": []}
    comparability: Dict[str, Any] = {}
    if sealed["content_hash"] is not None:
        replay = bp.recheck_rows(rows, identity, profile)
        comparability = bp.comparability(rows, identity)
        if not replay["ok"]:
            first = replay["mismatches"][0]
            reasons.append(
                f"replay: the decision with hash {first['hash']} records "
                f"{first['recorded']} and the rule gives {first['recomputed']}")

    found = lens_floor_findings(dict(row, output=row.get("decision_output")) for row in rows)
    floor = {"reported": [(row_id, detail) for row_id, detail, since in found if since is None],
             "enforced": [(row_id, detail, since) for row_id, detail, since in found
                          if since is not None]}
    if floor["enforced"]:
        row_id, detail, since = floor["enforced"][0]
        reasons.append(f"lens floor: entry {row_id} {detail}; enforced since entry {since}")

    stated = None
    if statement is not None:
        if not signer_pub or sealed["content_hash"] is None:
            stated = {"ok": False, "problems": [
                "a statement needs --signer-pub and a valid lens to be checked against"]}
        else:
            try:
                stated = ef.verify_statement(statement, rows, profile,
                                             sealed["content_hash"], signer_pub,
                                             lens_identity=identity)
            except Exception as exc:
                # rows this broken have already failed above; a statement
                # that cannot even be checked against them does not verify,
                # and the reader is owed a verdict, not a traceback
                stated = {"ok": False, "problems": [
                    f"could not be checked against these rows ({type(exc).__name__})"]}
        if not stated["ok"]:
            reasons.append(f"statement: {stated['problems'][0]}")

    return {"verdict": INCONSISTENT if reasons else CONSISTENT,
            "reason": reasons[0] if reasons else None, "reasons": reasons,
            "sealed": sealed, "rows": failing, "replay": replay, "floor": floor,
            "comparability": comparability, "statement": stated}


def report(result: Dict[str, Any]) -> List[str]:
    sealed, replay, floor = result["sealed"], result["replay"], result["floor"]
    lines = [
        f"lens ........... {sealed['identity']}",
        f"sealed lens .... {'MATCH' if sealed['ok'] else 'MISMATCH'} ({sealed['detail']})",
        "rows ........... " + ("hashes and links recompute (anchor and signatures: "
                               "tools/verify_receipts.py)" if result["rows"] is None
                               else f"entry {result['rows'][0]} {result['rows'][1]}"),
        f"replay ......... {'OK' if replay['ok'] else 'MISMATCH'}, {replay['checked']} "
        f"decisions replayed, {len(replay['mismatches'])} differ",
    ]
    compared = result["comparability"]
    if compared:
        lines.append(f"comparability .. {compared['screened']} screened, "
                     f"{compared['compared']} compared, "
                     f"{compared['not_comparable']} not comparable")
        # a cause is the writer's word for why a decision was not held to the
        # record; the rows cannot confirm it, so each one is shown
        lines.extend(f"  ? {count} not compared: {cause}"
                     for cause, count in compared["by_cause"].items())
    lines.append(f"lens floor ..... {len(floor['enforced'])} unscreened under enforcement, "
                 f"{len(floor['reported'])} reported")
    lines.extend(f"  ! entry {row_id}: {detail}" for row_id, detail, _ in floor["enforced"])
    lines.extend(f"  ? entry {row_id}: {detail}" for row_id, detail in floor["reported"])
    if result["statement"] is not None:
        stated = result["statement"]
        lines.append(f"statement ...... {'OK' if stated['ok'] else 'DOES NOT VERIFY'}")
        lines.extend(f"  ! {problem}" for problem in stated["problems"])
    lines.append(result["verdict"] if result["reason"] is None
                 else f"{result['verdict']} {result['reason']}")
    return lines


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--export", required=True, help="ledger export JSON (scripts/export_ledger.py)")
    ap.add_argument("--lens", required=True, help="lens file: name, version, profile, regulation, authority")
    ap.add_argument("--statement", help="an Equal Footing Statement (JSON) to check against the rows")
    ap.add_argument("--signer-pub", help="base64 Ed25519 public key the statement must verify under")
    args = ap.parse_args(argv)
    if args.statement and not args.signer_pub:
        ap.error("--statement needs --signer-pub: a statement checked against no key proves nothing")

    rows = load_export(args.export)
    spec = load_lens(args.lens)
    statement = None
    if args.statement:
        with open(args.statement, "r", encoding="utf-8") as fh:
            statement = json.load(fh)
    result = check(rows, spec, statement, args.signer_pub)
    print("\n".join(report(result)))
    return 0 if result["verdict"] == CONSISTENT else 1


if __name__ == "__main__":
    raise SystemExit(main())
