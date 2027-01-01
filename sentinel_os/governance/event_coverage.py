"""Event coverage: every observed event is on the list of a signed decision.

append_decision writes a decision and the events it was judged from in one
transaction, the events directly after the decision, and seals their ids into
the decision's hashed output (canonical_fields.RECORDED_EVENTS_KEY), which the
decision's signature covers. An event row itself names no one, so whoever may
add a row can add a false one; no signed decision lists it.

From the chain's evidence_attestation row on, an event counts as listed only
by such a sealed list, on any decision before it: the id is unique and was
taken in that decision's own transaction. Before that row, by the
kernel.source_events of the decision right before it where that has one; an
event directly after a decision that lists nothing is passed over there,
because those rows cannot say, and one that follows no decision is named.

This reads the lists and does not check the signatures on them. A false
decision that lists a false event is found as a false decision: verify_chain
fails it as UNATTESTED, once the worker has written its decision_attestation row.

A report, never a violation: verify_chain names each such row under
"unlisted". It says the row was added outside a decision. It does not say
what the row was for, and it does not undo it.
"""
from __future__ import annotations

from typing import Any, Iterable, List, Mapping, Tuple

from canonical_fields import EVIDENCE_ATTESTATION_RECORD_KIND, RECORDED_EVENTS_KEY

UNLISTED = "UNLISTED"


def _listed(row: Mapping[str, Any]) -> Tuple[List[Any], Any]:
    """(the event ids sealed into a decision row, those its input names or None)."""
    output, judged = row.get("output"), row.get("input_data")
    sealed = output.get(RECORDED_EVENTS_KEY) if isinstance(output, dict) else None
    kernel = judged.get("kernel") if isinstance(judged, dict) else None
    named = kernel.get("source_events") if isinstance(kernel, dict) else None
    return (sealed if isinstance(sealed, list) else [],
            named if isinstance(named, list) and named else None)


def unlisted_findings(rows: Iterable[Mapping[str, Any]]) -> List[Tuple[Any, str]]:
    """(row id, detail) for each observed_event row no decision lists.

    rows, oldest first, each with "id", "record_kind", and the parsed
    "input_data" and "output" (None when unreadable).
    """
    found: List[Tuple[Any, str]] = []
    sealed: set = set()
    sealed_from = decision = named = None
    for row in rows:
        kind = row.get("record_kind")
        if kind == "governance_decision":
            ids, named = _listed(row)
            sealed.update(i for i in ids if isinstance(i, str))
            decision, named = row.get("id"), named or ids or None
        elif kind != "observed_event":
            decision = None
            if kind == EVIDENCE_ATTESTATION_RECORD_KIND and sealed_from is None:
                sealed_from = row.get("id")
        else:
            body = row.get("input_data")
            event_id = body.get("event_id") if isinstance(body, dict) else None
            if isinstance(event_id, str) and event_id in sealed:
                continue
            if sealed_from is not None:
                found.append((row.get("id"), "an observed event that no decision before it lists"))
            elif decision is None:
                found.append((row.get("id"), "an observed event that follows no decision"))
            elif named is not None and event_id not in named:
                found.append((row.get("id"), f"an observed event that the decision before it "
                              f"(entry {decision}) does not list"))
    return found
