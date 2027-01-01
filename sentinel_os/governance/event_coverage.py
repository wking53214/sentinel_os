"""Event coverage: every observed event is on the list of a signed decision.

append_decision writes a decision and the events it was judged from in one
transaction, the events directly after the decision, and seals their ids into
the decision's hashed output (canonical_fields.RECORDED_EVENTS_KEY), which the
decision's signature covers. An event row itself names no one, so whoever may
add a row can add a false one; no signed decision lists it.

From the chain's evidence_attestation row on, an event counts as listed only
by that sealed list. Before it, by the decision's kernel.source_events where
it has one; an event directly after a decision that lists nothing is passed
over there, because those rows cannot say. An event that follows no decision
is named either way.

A report, never a violation: verify_chain names each such row under
"unlisted". It says the row was added outside a decision. It does not say
what the row was for, and it does not undo it.
"""
from __future__ import annotations

from typing import Any, Iterable, List, Mapping, Tuple

from canonical_fields import EVIDENCE_ATTESTATION_RECORD_KIND, RECORDED_EVENTS_KEY

UNLISTED = "UNLISTED"


def _listed(row: Mapping[str, Any], sealed_from: Any) -> Any:
    """The event ids a decision row lists, or None where it cannot say."""
    output = row.get("output")
    sealed = output.get(RECORDED_EVENTS_KEY) if isinstance(output, dict) else None
    if isinstance(sealed, list):
        return sealed
    if sealed_from is not None:
        return []
    judged = row.get("input_data")
    kernel = judged.get("kernel") if isinstance(judged, dict) else None
    named = kernel.get("source_events") if isinstance(kernel, dict) else None
    return named if isinstance(named, list) and named else None


def unlisted_findings(rows: Iterable[Mapping[str, Any]]) -> List[Tuple[Any, str]]:
    """(row id, detail) for each observed_event row no decision lists.

    rows, oldest first, each with "id", "record_kind", and the parsed
    "input_data" and "output" (None when unreadable).
    """
    found: List[Tuple[Any, str]] = []
    sealed_from = decision = listed = None
    for row in rows:
        kind = row.get("record_kind")
        if kind == "governance_decision":
            decision, listed = row.get("id"), _listed(row, sealed_from)
        elif kind != "observed_event":
            decision = None
            if kind == EVIDENCE_ATTESTATION_RECORD_KIND and sealed_from is None:
                sealed_from = row.get("id")
        elif decision is None:
            found.append((row.get("id"), "an observed event that follows no decision"))
        elif listed is not None:
            body = row.get("input_data")
            if (body.get("event_id") if isinstance(body, dict) else None) not in listed:
                found.append((row.get("id"), f"an observed event that the decision before it "
                              f"(entry {decision}) does not list"))
    return found
