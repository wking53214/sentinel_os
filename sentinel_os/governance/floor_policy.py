"""Floor policy: the recorded act that turns a floor from a report into a
chain violation, and the recorded act that turns it back.

A floor is a one-way rule the verifier can check from the rows alone (the
lens floor in governance/lens_floor.py is the first). On its own a floor is
only reported, because nothing on the chain has said it is to be enforced
and rows written before anyone decided that must keep verifying as they
did. A floor_policy row is that decision, on the chain:

    floor   which floor (KNOWN_FLOORS)
    level   "enforced": from this row forward a breach of the floor is a
            violation in verify_chain. "report": from this row forward it
            is reported again and fails nothing.
    who     the row's authorized_by. A row that names no one changes
            nothing, the same rule a lens removal follows.

Rows before an "enforced" row are untouched. The same pattern as the
attestation_policy marker, with two differences: it is never written at
boot (enforcing a floor is a person's act, not a configuration default),
and it can be released, by a second row that names who released it.

The row is written by PostgreSQLLedger.record_floor_policy through the
shared fixed-form path (canonical_fields.CONTRACT_CANONICAL_FIELDS), so the
writer, verify_chain and the witness rebuild it from one list.

Pure functions: no database, no clock.
"""

from __future__ import annotations

from typing import Any, Mapping, Optional, Tuple

from canonical_fields import FLOOR_POLICY_RECORD_KIND

LEVEL_ENFORCED = "enforced"
LEVEL_REPORT = "report"
LEVELS: Tuple[str, ...] = (LEVEL_ENFORCED, LEVEL_REPORT)

# One name per floor the verifier knows how to check. A floor is added here
# in the same change that adds its check.
LENS_FLOOR = "lens"
EVIDENCE_FLOOR = "evidence"
STRICTNESS_FLOOR = "strictness"
# Every decision rests on a case its source signed (governance/source_statement.py).
SOURCE_FLOOR = "source"
KNOWN_FLOORS: Tuple[str, ...] = (LENS_FLOOR, EVIDENCE_FLOOR, STRICTNESS_FLOOR, SOURCE_FLOOR)


def policy_of_row(row: Mapping[str, Any]) -> Optional[Tuple[str, str]]:
    """(floor, level) when the row is a floor_policy row that names a known
    level and who set it; otherwise None. The body rides in the row's data
    mapping."""
    if row.get("record_kind") != FLOOR_POLICY_RECORD_KIND:
        return None
    who = row.get("authorized_by")
    if not isinstance(who, str) or not who.strip():
        return None
    body = row.get("data")
    if not isinstance(body, dict):
        return None
    floor, level = body.get("floor"), body.get("level")
    if not isinstance(floor, str) or level not in LEVELS:
        return None
    return floor, level


def enforced_since(rows: Any, floor: str) -> Optional[Any]:
    """The id of the row from which `floor` is enforced at the end of
    `rows` (oldest first), or None when it is only reported."""
    since = None
    for row in rows:
        policy = policy_of_row(row)
        if policy is None or policy[0] != floor:
            continue
        if policy[1] == LEVEL_ENFORCED:
            if since is None:
                since = row.get("id")
        else:
            since = None
    return since
