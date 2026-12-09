"""Equal Footing Statement: one person's decision, held against the record.

A Binding Precedent lens (regulatory_cassettes/binding_precedent.py) seals,
in every decision row it screens, how that decision stood against the
decisions before it. This module turns one such row into a statement a
person can be handed and anyone holding the rows can recheck:

  - where this case sat on each declared factor (its bands, never the raw
    values);
  - whether the decision was consistent with the record, a break from it, or
    an exception to it, and the listed reason and reviewer when one was given;
  - how many earlier people with a case no stronger received the favourable
    outcome, and how many with a case at least as strong received the adverse
    one, each split by how that decision stood;
  - a digest of every earlier decision in the pool, so the statement is about
    one exact record and no other.

The statement is as of the person's own decision row: it is computed from
that row and the rows before it, so decisions recorded later do not change
it. It is signed with Ed25519 (twin_custody.sign); the key is the caller's
and is never read from the environment or defaulted here.

What a statement is not. It does not say the decision was right or lawful.
It says the declared bar was or was not applied to this person as it was
applied to the people before them, on the facts as recorded. The rows it is
checked against must themselves be verified (PostgreSQLLedger.verify_chain,
or the customer's own copy through twin_custody.verify_rows): this module
checks the statement against the rows, not the rows against the world.

Nothing here writes to a ledger or runs on the decision path.
"""

from __future__ import annotations

import hashlib
from typing import Any, Dict, Iterable, List, Mapping

from regulatory_cassettes import binding_precedent as bp
from twin_custody import canonical_json, sign, verify_signature

STATEMENT_VERSION = "equal-footing/1"
SIGNATURE_FIELD = "signature"
GENESIS = "genesis"          # the previous_hash of a chain's first row (twin_custody.verify_rows)


class StatementError(ValueError):
    """A statement cannot be made for this decision. The message says why."""


def _tally(entries: Iterable[Mapping[str, Any]]) -> Dict[str, int]:
    """Count decisions by how they stood, with the listed reason when any."""
    counts: Dict[str, int] = {}
    for entry in entries:
        label = entry["status"]
        if entry.get("reason"):
            label = f"{label}:{entry['reason']}"
        counts[label] = counts.get(label, 0) + 1
    return dict(sorted(counts.items()))


def pool_digest(pool: Iterable[Mapping[str, Any]]) -> str:
    """SHA-256 over every pool entry, in row order. Full digest, never cut."""
    material = [[p["hash"], p["bands"], p["outcome"], p["binding"],
                 p.get("status"), p.get("reason")] for p in pool]
    return hashlib.sha256(canonical_json(material)).hexdigest()


def _first_gap(rows: List[Mapping[str, Any]]) -> Any:
    """The index of the first row that does not link to the row before it
    (the first row must link to "genesis"), or None. A row that carries no
    previous_hash is not checked: the link is what is being compared."""
    for index, row in enumerate(rows):
        if "previous_hash" not in row:
            continue
        expected = GENESIS if index == 0 else rows[index - 1].get("current_hash")
        if row["previous_hash"] != expected:
            return index
    return None


def statement_payload(rows: Iterable[Mapping[str, Any]], decision_hash: str,
                      identity: str, profile: Mapping[str, Any],
                      lens_content_hash: str, signer_pub_b64: str) -> Dict[str, Any]:
    """Everything a statement says, before it is signed.

    rows are the recorded chain, oldest first, from its first row: every
    row, not only the governance_decision rows, because a reviewer_revocation
    row changes what the rule gives for the decisions after it. Only the row
    whose current_hash is decision_hash and the rows before it are used, and
    those must link to one another unbroken; a selection of the chain (for
    example its decision rows alone) is refused, since what it leaves out
    cannot be known.
    """
    rows = list(rows)
    index = next((i for i, row in enumerate(rows)
                  if row.get("current_hash") == decision_hash), None)
    if index is None:
        raise StatementError(f"no decision row with hash {decision_hash!r} in the rows given")
    unnamed = next((i for i, row in enumerate(rows[:index + 1])
                    if "previous_hash" in row and not isinstance(row.get("record_kind"), str)),
                   None)
    if unnamed is not None:
        # every row of a recorded chain names its kind. A row that names none
        # would be read as a decision, and on a row that is not one the
        # decision columns are outside what its hash covers.
        raise StatementError(
            f"row {unnamed} of the chain names no record_kind; an entry read from it "
            f"would be covered by no hash")
    gap = _first_gap(rows[:index + 1])
    if gap is not None:
        raise StatementError(
            f"the rows given are not the unbroken chain up to the decision: row {gap} "
            f"does not link to the row before it; give every row from the first, "
            f"not a selection")
    own = bp.entry_of_row(rows[index], identity)
    if own is None:
        raise StatementError(
            f"decision {decision_hash!r} was not screened by lens {identity!r}: "
            f"its row carries no entry for it")
    if own.get("status") == bp.STATUS_NOT_COMPARABLE:
        raise StatementError(
            f"decision {decision_hash!r} was recorded as not comparable "
            f"({own.get('not_comparable_because')}): there is no footing to state")

    recheck = bp.recheck_rows(rows[:index + 1], identity, profile)
    if not recheck["ok"]:
        raise StatementError(
            "the record does not recheck: "
            + ", ".join(str(m["hash"]) for m in recheck["mismatches"])
            + " no longer follow(s) from the rows before")

    # the pool this decision was judged against: the rows before it, less any
    # earlier decision for the same case, which this one replaces
    pool = [p for p in bp.precedents_from_rows(rows[:index + 1], identity)
            if p["hash"] != decision_hash]
    bands = own["bands"]
    no_stronger_favoured = [p for p in pool if p["outcome"] == bp.OUTCOME_FAVOURABLE
                            and bp.at_least_as_strong(bands, p["bands"], profile)]
    as_strong_refused = [p for p in pool if p["outcome"] == bp.OUTCOME_ADVERSE
                         and bp.at_least_as_strong(p["bands"], bands, profile)]

    footing = {key: own[key] for key in ("bands", "outcome", "status", "binding",
                                         "against", "against_count")}
    for key in ("reason", "reviewer", "subject", "review_signature"):
        if key in own:
            footing[key] = own[key]
    return {
        "statement_version": STATEMENT_VERSION,
        "lens_identity": identity,
        "lens_content_hash": lens_content_hash,
        "decision_hash": decision_hash,
        "footing": footing,
        "why": bp.why_text(own, pool, profile),
        "earlier_decisions": {
            "compared": len(pool),
            "not_comparable": bp.comparability(rows[:index], identity)["not_comparable"],
            "digest": pool_digest(pool),
            "favourable_for_a_case_no_stronger": _tally(no_stronger_favoured),
            "adverse_for_a_case_at_least_as_strong": _tally(as_strong_refused),
        },
        "record_rechecked": {"ok": True, "decisions_replayed": recheck["checked"]},
        "signer_pub": signer_pub_b64,
    }


def build_statement(rows: Iterable[Mapping[str, Any]], decision_hash: str,
                    identity: str, profile: Mapping[str, Any], lens_content_hash: str,
                    signing_priv_b64: str, signer_pub_b64: str) -> Dict[str, Any]:
    """The signed statement for one decision. Raises StatementError when one
    cannot honestly be made (unknown row, unscreened row, nothing to compare,
    or a record that no longer rechecks)."""
    statement = statement_payload(rows, decision_hash, identity, profile,
                                  lens_content_hash, signer_pub_b64)
    statement[SIGNATURE_FIELD] = sign(statement, signing_priv_b64)
    return statement


def verify_statement(statement: Any, rows: Iterable[Mapping[str, Any]],
                     profile: Mapping[str, Any], lens_content_hash: str,
                     signer_pub_b64: str, *, lens_identity: str) -> Dict[str, Any]:
    """Recheck a statement against rows the verifier holds.

    signer_pub_b64, lens_content_hash and lens_identity are the verifier's
    own pinned values, never the ones the statement carries. The identity is
    pinned with the content hash because the hash alone does not say which
    lens a statement is about: a statement made under another version's
    entries, carrying this version's hash, is a statement about a different
    rulebook. Returns {"ok", "problems"}; every problem found is listed, not
    only the first.
    """
    if not isinstance(statement, dict) or not isinstance(statement.get(SIGNATURE_FIELD), str):
        return {"ok": False, "problems": ["not a signed statement"]}
    claimed = {key: value for key, value in statement.items() if key != SIGNATURE_FIELD}
    problems: List[str] = []

    try:
        signed = verify_signature(claimed, statement[SIGNATURE_FIELD], signer_pub_b64)
    except Exception as exc:  # an unreadable key or signature verifies nothing
        signed = False
        problems.append(f"signature could not be checked ({type(exc).__name__})")
    if not signed and not problems:
        problems.append("signature does not verify under the pinned key")
    if claimed.get("lens_content_hash") != lens_content_hash:
        problems.append("lens content hash is not the pinned one")

    if claimed.get("lens_identity") != lens_identity:
        problems.append("lens identity is not the pinned one")

    try:
        recomputed = statement_payload(
            rows, claimed.get("decision_hash"), lens_identity,
            profile, lens_content_hash, signer_pub_b64)
    except ValueError as exc:   # StatementError, or the replay refusing the pinned identity
        problems.append(f"cannot be recomputed from the rows: {exc}")
    else:
        for key in sorted(set(recomputed) | set(claimed)):
            if recomputed.get(key) != claimed.get(key):
                problems.append(f"'{key}' is not what the rows and the pinned values give")
    return {"ok": not problems, "problems": problems}
