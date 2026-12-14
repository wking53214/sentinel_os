"""Strictness floor: the epistemic gate's mode only weakens with a recorded act.

The governor's reasoning is judged by the epistemic gate (epistemic/
dit_gate.py) under one of three modes: "record" (never refuses),
"terminal" (refuses on a terminal gate) and "strict" (refuses on any
gate). The mode comes from the process environment, so a restart with a
weaker setting used to leave no trace: the rows written before and after
looked the same.

The decider now names the mode a verdict was judged under, and it is
sealed with the verdict's summary in the decision's hashed output
(output.reasoning_integrity.mode). That makes one more thing checkable
from the rows alone:

    once a decision for a node has been sealed under a mode, every later
    decision for that node is sealed under a mode at least as strict,
    unless a floor_policy row for the "strictness" floor at level
    "report", naming who recorded it, sits on the chain between them.

A row that breaks this is DOWNGRADED. An approval that names no mode at
all, on a node whose decisions have named one, is the weakest case and is
reported the same way. A refusal that names no mode (output.approved is
False: the governor failed and the decision failed closed, so no prose was
judged) says nothing about the mode: it is neither reported nor allowed to
lower what the node is held to. For a decision written after the writer
began marking how it is read, a refusal is whatever its CNS gate record
does not PASS (see `refused`); older rows are read as before. Rows written before modes were sealed name
none and raise no floor, so an older chain reports nothing.

The named "report" row is both the release and the explanation: it clears
what the node is held to, and the decisions after it set the level again.
To weaken the mode on purpose while the floor is enforced, record the
release, restart, and record "enforced" again; both acts are then on the
chain with a name.

A report, not a gate, until a floor_policy row at level "enforced" says
otherwise (governance/floor_policy.py), exactly like the lens and evidence
floors. Nothing here stops a row from being written.

A decision recorded below its governance trigger with no governor consulted
(output "governed": False, its hashed input showing an issue count under
the trigger its sealed policy declares, no model named, and no outcome
obligation unless that policy declares one) had no reasoning judged, so like a fail-closed refusal it is
neither reported nor allowed to lower the floor.

Pure function: no database, no clock.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Optional, Tuple

from canonical_fields import DECISION_READING_GATE, DECISION_READING_KEY, gate_outcome_of
from cassette_capabilities import CAPABILITY_OUTCOME_OBLIGATION
from cns.gate import GateOutcome
from outcome_v1 import MaturationRule

from .floor_policy import LEVEL_ENFORCED, STRICTNESS_FLOOR, policy_of_row

DOWNGRADED = "DOWNGRADED"

DECISION_KIND = "governance_decision"
SUMMARY_KEY = "reasoning_integrity"
MODE_KEY = "mode"

#: weakest first; the names are epistemic.dit_gate's
MODE_ORDER: Tuple[str, ...] = ("record", "terminal", "strict")


def mode_of_output(output: Any) -> Optional[str]:
    """The mode a decision's output says its reasoning was judged under,
    or None when it names none (or names something that is not a mode)."""
    summary = output.get(SUMMARY_KEY) if isinstance(output, dict) else None
    mode = summary.get(MODE_KEY) if isinstance(summary, dict) else None
    return mode if isinstance(mode, str) and mode in MODE_ORDER else None


def refused(output: Any) -> bool:
    """True when a decision's output records a refusal.

    A decision the writer marked (canonical_fields.DECISION_READING_KEY) is
    read the way its CNS gate record reads it: anything but PASS is a
    refusal, so {"safe": False} and an output declaring neither key are
    refusals too. A row written before the mark is read as this floor has
    always read it, `approved is False`, so no report already given about
    an older row changes.
    """
    if not isinstance(output, dict):
        return False
    if output.get(DECISION_READING_KEY) == DECISION_READING_GATE:
        return gate_outcome_of(output) != GateOutcome.PASS.value
    return output.get("approved") is False


GOVERNED_KEY = "governed"


def recorded_without_governor(row: Mapping[str, Any]) -> bool:
    """True for a decision recorded below its governance trigger with no
    governor consulted: its output says "governed": False and its own
    hashed input shows an issue count under the trigger, which is the
    trigger its sealed policy_parameters declare; it names no model, and
    it opens no outcome obligation unless that sealed policy declares the
    outcome_obligation capability and the obligation is a readable
    maturation declaration. Nothing judged its reasoning, so it says
    nothing about the mode. A row that says it
    was not governed while its input shows it was owed governance is not
    one of these, and is held to the floor like any other."""
    output, given = row.get("output"), row.get("input_data")
    if not isinstance(output, dict) or output.get(GOVERNED_KEY) is not False:
        return False
    if not isinstance(given, dict):
        return False
    # A row recorded without a governor names no model.
    if row.get("model_identity") is not None:
        return False
    count, trigger = given.get("issue_count"), given.get("governance_trigger")
    if not (isinstance(count, int) and not isinstance(count, bool)
            and isinstance(trigger, int) and not isinstance(trigger, bool)
            and count < trigger):
        return False
    # The trigger in the input must be the one the sealed policy declares.
    policy = row.get("policy_parameters")
    params = policy.get("parameters") if isinstance(policy, dict) else None
    spec = params.get("governance_trigger") if isinstance(params, dict) else None
    sealed = spec.get("value") if isinstance(spec, dict) else None
    if not (type(sealed) is int and sealed == trigger):
        return False
    # It may owe an outcome only if its sealed policy declares outcomes owed.
    return _obligation_allowed(row.get("outcome_obligation"), policy)


HORIZON_DAYS_KEY = "outcome_horizon_days"


def _obligation_allowed(obligation: Any, policy: Any) -> bool:
    """None always; otherwise a readable maturation declaration on a row
    whose sealed policy enables the outcome_obligation capability, with the
    horizon that policy seals when it seals one (outcome_horizon_days)."""
    if obligation is None:
        return True
    capabilities = policy.get("capabilities") if isinstance(policy, dict) else None
    if not (isinstance(capabilities, list)
            and CAPABILITY_OUTCOME_OBLIGATION in capabilities
            and isinstance(obligation, str)):
        return False
    try:
        rule = MaturationRule.parse(obligation)
    except (ValueError, OverflowError):
        return False
    params = policy.get("parameters")
    spec = params.get(HORIZON_DAYS_KEY) if isinstance(params, dict) else None
    if spec is None:
        return True
    days = spec.get("value") if isinstance(spec, dict) else None
    try:
        return type(days) is int and rule.horizon_seconds == days * 86400.0
    except OverflowError:   # a sealed horizon too large to compare is not this one
        return False


def strictness_floor_findings(rows: Iterable[Mapping[str, Any]]
                              ) -> List[Tuple[Any, str, Optional[Any]]]:
    """Every decision sealed under a weaker mode than its node is held to.

    rows, oldest first, each with "id", "record_kind", "node",
    "authorized_by", "output" (the decision's output mapping),
    "input_data", "policy_parameters", "model_identity" and
    "outcome_obligation" (read only for a row that says it was not
    governed) and, for a floor_policy row, "data". Returns (row id, detail, enforced since) in
    row order, as the other floors do.
    """
    held: Dict[Any, Tuple[str, Any]] = {}      # node -> (mode, row id that raised it)
    found: List[Tuple[Any, str, Optional[Any]]] = []
    enforced_since: Optional[Any] = None
    for row in rows:
        policy = policy_of_row(row)
        if policy is not None:
            if policy[0] == STRICTNESS_FLOOR:
                if policy[1] != LEVEL_ENFORCED:
                    enforced_since = None
                    held.clear()            # the named release explains what follows
                elif enforced_since is None:
                    enforced_since = row.get("id")
            continue
        if row.get("record_kind") != DECISION_KIND:
            continue
        output = row.get("output")
        node, mode = row.get("node"), mode_of_output(output)
        if mode is None and refused(output):
            continue        # failed closed with nothing judged: no word on the mode
        if mode is None and recorded_without_governor(row):
            continue        # below the trigger, no governor: no word on the mode
        floor = held.get(node)
        if floor is not None and (mode is None
                                  or MODE_ORDER.index(mode) < MODE_ORDER.index(floor[0])):
            said = f"under mode {mode!r}" if mode is not None else "naming no mode"
            found.append((row.get("id"), (
                f"decision for node {node!r} was sealed {said}; this node's "
                f"decisions have been held to mode {floor[0]!r} since entry {floor[1]} "
                f"and no release has been recorded since"), enforced_since))
        elif mode is not None and (floor is None
                                   or MODE_ORDER.index(mode) > MODE_ORDER.index(floor[0])):
            held[node] = (mode, row.get("id"))
    return found
