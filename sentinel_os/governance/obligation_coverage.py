"""Obligation coverage: every decision that owes its outcome says so.

A cassette that enables the outcome_obligation capability opens a
maturation obligation on every decision it records (governance_harness,
_outcome_obligation_declaration; for rows below the trigger since step 63).
A decision row whose sealed policy enables that capability but which
carries no outcome_obligation owes an outcome nobody will ever ask for:
the twin derives nothing from it, so the loan is never followed.

This reads only what each row already seals: its policy (the capability
list) and its outcome_obligation. It is a report, never a violation,
because rows written before step 63 below the trigger carry no
obligation by design. verify_chain names each such row under
"unobligated".
"""
from __future__ import annotations

from typing import Any, Iterable, List, Mapping, Tuple

from cassette_capabilities import CAPABILITY_OUTCOME_OBLIGATION

UNOBLIGATED = "UNOBLIGATED"


def unobligated_findings(rows: Iterable[Mapping[str, Any]]) -> List[Tuple[Any, str]]:
    """(row id, detail) for each governance_decision row whose sealed
    policy enables outcome obligations but which records none.

    rows, each with "id", "record_kind", "policy_parameters" (the parsed
    sealed policy, or None when unreadable) and "outcome_obligation".
    """
    found: List[Tuple[Any, str]] = []
    for row in rows:
        if row.get("record_kind") != "governance_decision":
            continue
        if row.get("outcome_obligation") is not None:
            continue
        policy = row.get("policy_parameters")
        capabilities = policy.get("capabilities") if isinstance(policy, dict) else None
        if isinstance(capabilities, list) and CAPABILITY_OUTCOME_OBLIGATION in capabilities:
            found.append((row.get("id"), "its sealed policy enables outcome obligations "
                          "but the decision records none, so its outcome is never followed"))
    return found
