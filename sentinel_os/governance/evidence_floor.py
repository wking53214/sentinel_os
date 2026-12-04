"""Evidence floor: once decisions arrive with what was observed, they keep doing so.

A governed decision can be written with the events it was judged from
(append_decision's observed_events). Each event is its own hashed
observed_event row, chained straight after the decision row and carrying
the same episode_id. That makes one more thing checkable from the rows
alone:

    once a decision for a node has been written with observed events,
    every later decision for that node has them too.

A row that breaks this is UNEVIDENCED. It is what a writer that stops
passing events writes, and what a decision written under the conservation
development override (no episode, so nothing to verify) looks like on a
node that used to bring its evidence. Before this check such a row was
indistinguishable from a row on a node that never had events.

Like the lens floor (governance/lens_floor.py) this is a report, not a
gate, until the chain says otherwise: verify_chain returns the rows under
"unevidenced" and leaves "ok" alone, unless a floor_policy row for the
"evidence" floor at level "enforced" (governance/floor_policy.py) precedes
the decision. A later row at level "report", naming who released it, turns
it back. There is no removal event: evidence is not something a node is
meant to stop bringing. Nothing here stops a row from being written.

Pure function: no database, no clock.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from .floor_policy import EVIDENCE_FLOOR, LEVEL_ENFORCED, policy_of_row

UNEVIDENCED = "UNEVIDENCED"

DECISION_KIND = "governance_decision"
EVENT_KIND = "observed_event"


def _episode_of(row: Mapping[str, Any]) -> Any:
    body = row.get("input_data")
    return body.get("episode_id") if isinstance(body, dict) else None


def evidence_floor_findings(rows: Iterable[Mapping[str, Any]]
                            ) -> List[Tuple[Any, str, Optional[Any]]]:
    """Every decision written without observed events on a node whose
    earlier decisions had them.

    rows, oldest first, each with "id", "record_kind", "node",
    "authorized_by", "input_data" (a decision's input, or an observed
    event's body; both name their episode_id) and, for a floor_policy row,
    "data". Returns (row id, detail, enforced since) in row order; the
    third value is the id of the floor_policy row that has enforced the
    evidence floor since before that decision, or None when it was only
    reported at that point.
    """
    raised: Dict[Any, Any] = {}            # node -> first decision id that had events
    found: List[Tuple[Any, str, Optional[Any]]] = []
    enforced_since: Optional[Any] = None
    open_decision: Optional[Dict[str, Any]] = None

    def settle() -> None:
        if open_decision is None:
            return
        node = open_decision["node"]
        if open_decision["evidenced"]:
            raised.setdefault(node, open_decision["id"])
        elif node in raised:
            found.append((open_decision["id"], (
                f"decision for node {node!r} was written with no observed events; "
                f"this node's decisions have carried them since entry {raised[node]}"),
                open_decision["enforced_since"]))

    for row in rows:
        kind = row.get("record_kind")
        policy = policy_of_row(row)
        if policy is not None:
            if policy[0] == EVIDENCE_FLOOR:
                if policy[1] != LEVEL_ENFORCED:
                    enforced_since = None
                elif enforced_since is None:
                    enforced_since = row.get("id")
            continue
        if kind == EVENT_KIND:
            if (open_decision is not None and open_decision["episode"] is not None
                    and _episode_of(row) == open_decision["episode"]):
                open_decision["evidenced"] = True
            continue
        if kind != DECISION_KIND:
            continue
        settle()
        open_decision = {"id": row.get("id"), "node": row.get("node"),
                         "episode": _episode_of(row), "evidenced": False,
                         "enforced_since": enforced_since}
    settle()
    return found
