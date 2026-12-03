"""Lens floor: screening only moves in one direction without a recorded act.

A governed decision row names the live regulatory lenses that screened it,
in its hashed `output` mapping under "live_lenses" (GovernanceHarness.
_write_decision). That makes one more thing checkable from the rows alone:

    once a decision for a node has been screened by lens L, every later
    decision for that node is screened by L too, unless a
    regulatory_cassette_removed event for L, naming who removed it, sits on
    the chain between them.

A row that breaks this is UNSCREENED. It is what a worker restarted without
its lens writes: before this check, such rows were indistinguishable from
rows written when no lens had ever been asked for.

The floor is raised by decisions, not by insertion events, because a deck is
re-inserted on every boot and an insertion says nothing about which node's
decisions it went on to screen. It is lowered only by the removal event
RegulatoryDeck.remove writes, which refuses to run without an identity. A
later decision that names L again raises the floor again.

This is a report, not a gate and not yet a chain violation. It runs in the
ledger's verifier (PostgreSQLLedger.verify_chain), which returns the rows
under "unscreened" and leaves "ok", "violations" and strict mode exactly as
they were: the chain itself is intact, and nothing on it has yet said the
floor is to be enforced. Turning a report into a violation is a recorded
act (the way an attestation_policy row turns on UNATTESTED), and that
marker does not exist for lenses yet. It stops nothing from being written.

A new lens version is a new identity: replacing L v1 with L v2 is a removal
of v1 and is owed the same event.

Pure function: no database, no clock. The verifier feeds it the rows it has
already read.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Tuple

OUTPUT_KEY = "live_lenses"
UNSCREENED = "UNSCREENED"

DECISION_KIND = "governance_decision"
REMOVAL_KIND = "regulatory_cassette_removed"


def lens_floor_violations(rows: Iterable[Mapping[str, Any]]) -> List[Tuple[Any, str]]:
    """Every decision row not screened by a lens its node's floor holds.

    rows, oldest first, each with "id", "record_kind", "node",
    "cassette_version", "authorized_by" and "output" (the decision's
    output mapping; anything that is not a mapping names no lens).
    Returns (row id, detail) pairs in row order.
    """
    floor: Dict[Any, Dict[str, Any]] = {}     # node -> {lens identity: raising row id}
    found: List[Tuple[Any, str]] = []
    for row in rows:
        kind = row.get("record_kind")
        if kind == REMOVAL_KIND:
            removed = row.get("cassette_version")
            who = row.get("authorized_by")
            if removed and isinstance(who, str) and who.strip():
                for held in floor.values():
                    held.pop(removed, None)
            continue
        if kind != DECISION_KIND:
            continue
        output = row.get("output")
        named = output.get(OUTPUT_KEY) if isinstance(output, dict) else None
        if not isinstance(named, dict):
            named = {}
        held = floor.setdefault(row.get("node"), {})
        for identity in sorted(held):
            if identity not in named:
                found.append((row.get("id"), (
                    f"decision for node {row.get('node')!r} was not screened by "
                    f"live lens {identity!r}, which has screened this node's "
                    f"decisions since entry {held[identity]} and has no recorded "
                    f"removal since")))
        for identity in named:
            held.setdefault(identity, row.get("id"))
    return found
