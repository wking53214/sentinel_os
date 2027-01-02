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

That is a report: verify_chain names each such row under "unlisted". It says
the row was added outside a decision. It does not say what the row was for,
and it does not undo it.

EventWalk is the check, and it can fail a chain. A decision now seals the
digest of each of its events too, and they are the rows directly after it. So
from the first decision that seals digests on, an event row holds only in the
place, under the id and with the content that the decision before it sealed.
"""
from __future__ import annotations

from typing import Any, Iterable, List, Mapping, Optional, Tuple

from canonical_fields import (EVIDENCE_ATTESTATION_RECORD_KIND, OBSERVED_EVENT_CANONICAL_FIELDS,
                              RECORDED_EVENT_DIGESTS_KEY, RECORDED_EVENTS_KEY, observed_event_digest)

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


def events_fault(decision: Mapping[str, Any], events: Iterable[Mapping[str, Any]], begun: bool = False
                 ) -> Optional[str]:
    """Why the event rows after a decision are not the ones it seals, or None. `begun`: an earlier decision of this
    chain sealed digests, so one that does not may have no events."""
    events = list(events)
    output = decision.get("decision_output")
    if begun and events and (not isinstance(output, dict) or output.get(RECORDED_EVENT_DIGESTS_KEY) is None):
        return "it has events and does not seal what they say, as decisions before it do"
    walk = EventWalk()
    found = next((f for f in map(walk.see, [decision, *events]) if f), None) or walk.end()
    return found and found[1]


class EventWalk:
    """Holds each event row to what its decision sealed. Give `see` every row
    of a chain, oldest first, with parsed "decision_output" and "input_data"."""

    def __init__(self) -> None:
        self._since: Any = None
        self._decision: Any = None
        self._due: List[Tuple[Any, Any]] = []

    def see(self, row: Mapping[str, Any]) -> Optional[Tuple[Any, str]]:
        """(row id, why) when a row breaks the rule, or None. A chain that ends
        before a decision's last event breaks nothing here: a copy may still be
        on its way, and a cut end is what the head anchor is for."""
        kind, body = row.get("record_kind"), row.get("input_data")
        if kind == "observed_event" and (self._due or self._since is not None):
            if not self._due:
                return row.get("id"), ("an observed event that no decision sealed; each has been sealed "
                                       f"by its decision since entry {self._since}")
            event_id, digest = self._due.pop(0)
            if not isinstance(body, dict) or body.get("event_id") != event_id:
                return row.get("id"), (f"an observed event in the place where entry {self._decision} "
                                       f"sealed {event_id!r}")
            if observed_event_digest(body) != digest:
                return row.get("id"), (f"observed event {event_id!r} does not say what entry "
                                       f"{self._decision} sealed")
            beside = sorted(str(key) for key in set(body) - set(OBSERVED_EVENT_CANONICAL_FIELDS))
            if beside:
                return row.get("id"), f"observed event {event_id!r} also says {beside[0]!r}, which no hash covers"
            return None
        found = None
        if self._due:
            found, self._due = self.end(), []
        if kind == "governance_decision":
            output = row.get("decision_output")
            output = output if isinstance(output, dict) else {}
            digests = output.get(RECORDED_EVENT_DIGESTS_KEY)
            if digests is not None:
                ids = output.get(RECORDED_EVENTS_KEY)
                if not isinstance(ids, list) or not isinstance(digests, list) or len(ids) != len(digests) \
                        or not all(isinstance(said, str) for said in [*ids, *digests]):
                    return found or (row.get("id"), "its event ids and event digests do not pair up")
                self._decision, self._due = row.get("id"), list(zip(ids, digests))
                if self._since is None:
                    self._since = row.get("id")
        return found

    def end(self) -> Optional[Tuple[Any, str]]:
        """For a reader that knows the chain is whole: the decision whose events did not all come."""
        if not self._due:
            return None
        return self._decision, f"it seals observed event {self._due[0][0]!r}, which is not after it"
