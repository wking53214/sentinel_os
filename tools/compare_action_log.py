#!/usr/bin/env python3
"""compare_action_log -- was an action gate's own log changed after it was handed over?

An action gate (observe-perceive) keeps a hash-chained receipt log and signs it
with its own key, so whoever holds that key can rewrite the log and sign the
result. Each receipt's digest is handed to this ledger when it is settled. This
tool holds the gate's log, as it reads today, against those digests. It opens no
database or network connection and needs no key.

    python3 tools/verify_receipts.py ...            # first: is the export itself intact?
    python3 tools/compare_action_log.py --export ledger.json --receipts receipts.jsonl

It prints one verdict:

    CONSISTENT   every receipt in custody is in the log, unchanged
    REWRITTEN    a receipt in the log is not the one handed over at that position
    REMOVED      a receipt in custody is no longer in the log
    UNREADABLE   the log's own chain does not recompute, or an input is malformed
    NOTHING_HELD the export holds no receipt, so nothing was compared

and then the first position that differs, and how many receipts in the log are
not in custody yet. Exit code 0 only on CONSISTENT.

What it does not show: that a receipt was true when it was handed over, or
anything about a receipt that never was. A count of "not in custody yet" that
does not go down means the handoff has stopped.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from typing import Any, Dict, List, Tuple

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from verify_receipts import load_export  # noqa: E402

DOMAIN = "governed_action"
KIND = "decision_recorded"


def _sha(value: Any, **kw: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), **kw)
                          .encode("utf-8")).hexdigest()


def read_log(path: str) -> List[str]:
    """The receipt hash at each position, after recomputing the whole chain."""
    hashes: List[str] = []
    previous = ""
    with open(path, encoding="utf-8") as fh:
        for n, line in enumerate(fh):
            if not line.strip():
                continue
            entry = json.loads(line)
            receipt, record = entry["receipt"], entry["record"]
            body = {k: v for k, v in record.items() if k != "receipt"}
            if _sha(body, ensure_ascii=False) != receipt["record_hash"]:
                raise ValueError(f"line {n + 1}: the record is not the one its receipt names")
            digest = _sha({"previous": previous, "record_hash": receipt["record_hash"],
                           "written_at": receipt["written_at"]})
            if receipt["previous"] != previous or receipt["hash"] != digest:
                raise ValueError(f"line {n + 1}: the chain does not recompute")
            # These two sit beside the chain, not under it, and a reader goes by them.
            if receipt["sequence"] != len(hashes) or receipt["status"] != record.get("status"):
                raise ValueError(f"line {n + 1}: the receipt's label is not what its record says")
            hashes.append(digest)
            previous = digest
    return hashes


def held_receipts(rows: List[Dict[str, Any]]) -> List[Tuple[int, str]]:
    """(position, receipt hash) for every receipt the ledger holds."""
    held = []
    for row in rows:
        if row.get("record_kind") != "observed_event":
            continue
        event = row.get("input_data")
        event = json.loads(event) if isinstance(event, str) else event
        if event.get("domain") != DOMAIN or event.get("kind") != KIND:
            continue
        receipt = event["detail"]["receipt"]
        held.append((int(receipt["sequence"]), str(receipt["receipt_hash"])))
    return sorted(held)


def compare(held: List[Tuple[int, str]], log: List[str]) -> Tuple[str, str]:
    if not held:
        return "NOTHING_HELD", "the export holds no receipt from an action gate"
    for position, digest in held:
        if position >= len(log):
            return "REMOVED", f"position {position}: in custody, not in the log"
        if log[position] != digest:
            return "REWRITTEN", f"position {position}: the log holds a different receipt"
    return "CONSISTENT", f"{len({p for p, _ in held})} receipt(s) compared"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--export", required=True, help="ledger export JSON (scripts/export_ledger.py)")
    ap.add_argument("--receipts", required=True, help="the action gate's receipt log (JSON lines)")
    args = ap.parse_args(argv)
    try:
        held = held_receipts(load_export(args.export))
        log = read_log(args.receipts)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        print(f"UNREADABLE {type(exc).__name__}: {exc}")
        return 1
    verdict, detail = compare(held, log)
    print(f"{verdict} {detail}")
    print(f"  not_in_custody_yet: {len(log) - len({p for p, _ in held if p < len(log)})}")
    return 0 if verdict == "CONSISTENT" else 1


if __name__ == "__main__":
    sys.exit(main())
