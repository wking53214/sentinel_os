"""Binding Precedent: a lens that holds each decision to the record.

What it checks. A profile declares, before any decision is checked, which
factors count, which direction is stronger, and how each is banded. Every
decision the lens sees is then compared with every earlier decision recorded
under the same lens identity:

  - an ADVERSE outcome for a case at least as strong on every factor as a
    binding favourable precedent is a BREAK;
  - a FAVOURABLE outcome for a case no stronger on every factor than a
    binding adverse precedent, and not at or above any binding favourable
    precedent, is an EXCEPTION.

A break or an exception is acknowledged when the episode carries a reason
from the profile's fixed list and a named reviewer; otherwise it is recorded
as unexplained. Nothing here decides whether a departure was justified. It
makes the departure visible, and impossible to record without a finding.

Who may acknowledge. A profile may declare `reviewers`: reviewer name ->
Ed25519 public key. Then a reason and a name are not enough: the review must
carry that reviewer's signature over this lens identity, this case, its
bands, its outcome and the reason (review_payload). The roster is part of
the sealed profile, the signature is recorded in the entry, and the replay
checks it again from the row alone, so neither the party submitting the case
nor the operator writing the row can acknowledge a departure on a reviewer's
behalf. A profile that blocks on a break must declare reviewers: a block any
submitter can lift is not a block. Without a roster (flag mode only) the
reviewer is a name and nothing more, and the entry says so by carrying no
signature.

A decision that cannot be compared (a declared factor is missing, or the
outcome is neither a declared favourable nor a declared adverse value) is
also a finding. Leaving a field out would otherwise be the cheapest way past
the check. It never becomes precedent, and comparability() reports how large
a share of the screened decisions it is.

What makes precedent. Only consistent decisions bind. An acknowledged
exception binds only when its reason is one of the profile's bar-moving
reasons (a deliberate, recorded lowering of the bar). Breaks never bind. One
unexplained or noisy decision therefore cannot move the bar for everyone who
follows; tightening the bar is a new lens version, which starts a new pool.

Whose decisions. A profile names its counterparty (counterparty_id, the
party whose decisions the pool holds; the word contract lenses use). The
counterparty is part of the lens identity, <counterparty_id>/<name> in the
name slot, so every decision's entry is sealed under it, the pool reads only
entries under it, and a reviewer's signature (which covers the identity)
cannot be carried from one counterparty's lens to another's. Two
counterparties whose decisions share one ledger, under the same lens name
and version, therefore hold two separate pools. recheck_rows() refuses an
identity that does not name the profile's counterparty.

Where the record lives. The lens writes nothing (RegulatoryCassette.review
is read-only by contract). Its per-decision entry is returned by annotate()
and sealed by the harness into the decision row's hashed `output` mapping
under "live_lenses" (see GovernanceHarness._write_decision). The lens keeps
an in-memory index of those rows (PrecedentIndex): every comparable entry,
plus the two frontiers that decide almost every case, the weakest binding
favourable cases and the strongest binding adverse ones. The index is built
from the whole record on first use and then only reads rows it has not seen.
It is a view and never the authority: recheck_rows() replays the plain rule
over exported rows, without the index, so anyone holding the rows can
recompute every status and the two must agree.

No precedent is dropped in silence. When the record holds pool_limit
comparable decisions the lens stops comparing and says so: every further
decision is recorded as not comparable (pool_limit_reached) with a finding,
until a new lens version is inserted.

Limits, stated once. The banded factors are taken from the episode as
submitted: the lens proves the bar was applied evenly to the record, not that
the record is true. The check and the row write are not one transaction, so
two concurrent decisions can each pass a check the other would have changed;
recheck_rows() is the authority and reports that after the fact. The pool
holds only decisions that were recorded: governed ones, and, while a lens
that records every decision it screens is inserted (precedent_rulebook's
watch-only lens), the ones below the governance trigger too.
The index lives in one process: each worker builds its own from the rows.

This lens is not registered in regulatory_cassettes.LENSES. A worker inserts
it only from a rulebook and a separate reviewer roster
(SENTINEL_PRECEDENT_RULEBOOK and SENTINEL_PRECEDENT_ROSTER, see
precedent_rulebook.py), live and flag-only ("watch_only").
"""

from __future__ import annotations

import base64
import binascii
import bisect
import math
import json
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Tuple

from regulatory_cassette_interface import (
    ACTION_BLOCK,
    ACTION_FLAG,
    MODE_LIVE,
    MODE_OBSERVER,
    DecisionMaterial,
    RegulatoryCassette,
    RegulatoryCassetteConfig,
    RegulatoryFinding,
)
from twin_custody import sign, verify_signature

CHECK_NAME = "binding_precedent"
DECISION_KIND = "governance_decision"
OUTPUT_KEY = "live_lenses"

DIRECTION_HIGHER = "higher"
DIRECTION_LOWER = "lower"

# Optional factor key: which band a value exactly on a cut joins. "upper"
# (the default, and the only behaviour before this key) puts it in the band
# above the cut; "lower" in the band below, so "DTI up to 0.43" can be
# written as a cut at 0.43.
ON_CUT_KEY = "on_cut"
ON_CUT_UPPER = "upper"
ON_CUT_LOWER = "lower"

OUTCOME_FAVOURABLE = "favourable"
OUTCOME_ADVERSE = "adverse"

STATUS_CONSISTENT = "consistent"
STATUS_BREAK_UNEXPLAINED = "break_unexplained"
STATUS_BREAK_ACKNOWLEDGED = "break_acknowledged"
STATUS_EXCEPTION_UNEXPLAINED = "exception_unexplained"
STATUS_EXCEPTION_ACKNOWLEDGED = "exception_acknowledged"
STATUS_NOT_COMPARABLE = "not_comparable"

# why a decision was not compared (not_comparable_because)
CAUSE_OUTCOME = "outcome_unrecognised"
CAUSE_MISSING_FACTOR = "missing_factor:"
CAUSE_POOL_LIMIT = "pool_limit_reached"
CAUSE_NOT_ONE_THE_RULE_GIVES = "not a cause the rule gives for this record"

# Optional profile key: what a not-comparable decision's finding does.
ON_NOT_COMPARABLE_KEY = "on_not_comparable"

# Optional: the name of an amount field. A favourable outcome whose recorded
# amount is below the amount asked for (the input field of the same name)
# counts as adverse: a lender that approves less than was asked has cut the
# request. A favourable outcome where either amount is not a number is not
# comparable (outcome_unrecognised), never quietly favourable.
SHORTFALL_KEY = "shortfall_field"

# Optional profile key: who may acknowledge a departure, name -> Ed25519
# public key (base64, as twin_custody.generate_signing_keypair returns it).
REVIEWERS_KEY = "reviewers"
REVIEW_STATEMENT = "binding-precedent-review/1"

REJECTED_REASON = "reason_not_listed"
REJECTED_REVIEWER = "reviewer_not_declared"
REJECTED_UNSIGNED = "signature_missing"
REJECTED_SIGNATURE = "signature_invalid"
REJECTED_REVOKED = "reviewer_revoked"
REJECTED_REUSED = "signature_reused"

REVOCATION_KIND = "reviewer_revocation"       # canonical_fields.REVIEWER_REVOCATION_RECORD_KIND

BASELINE_PREFIX = "baseline:"
BASELINE_UNMET = "baseline:unmet"

_REQUIRED_PROFILE_KEYS = (
    "factors", "outcome_field", "favourable_values", "adverse_values",
    "on_break", "review_field", "break_reasons", "exception_reasons",
    "bar_moving_reasons", "pool_limit", "cited_precedents", "counterparty_id",
)

COUNTERPARTY_KEY = "counterparty_id"


# ---------------------------------------------------------------------------
# Profile validation
# ---------------------------------------------------------------------------

def _is_public_key(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    try:
        return len(base64.b64decode(value, validate=True)) == 32
    except (binascii.Error, ValueError):
        return False


def _is_number(value: Any) -> bool:
    """A finite int or float. NaN and the infinities compare with nothing
    the way a band cut needs, so they are not values a case can be banded
    on or a factor list can be cut at."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return not isinstance(value, float) or math.isfinite(value)


def profile_violations(profile: Any) -> List[str]:
    """Every reason this profile cannot be used. Empty means usable."""
    if not isinstance(profile, dict):
        return [f"profile must be a dict, got {type(profile).__name__}"]
    found: List[str] = [f"profile is missing '{key}'"
                        for key in _REQUIRED_PROFILE_KEYS if key not in profile]
    if found:
        return found

    factors = profile["factors"]
    if not isinstance(factors, dict) or not factors:
        found.append("factors must be a non-empty mapping of factor name to its declaration")
    else:
        for name, spec in factors.items():
            if not isinstance(spec, dict):
                found.append(f"factor '{name}' must be a mapping")
                continue
            if spec.get("direction") not in (DIRECTION_HIGHER, DIRECTION_LOWER):
                found.append(f"factor '{name}' direction must be "
                             f"'{DIRECTION_HIGHER}' or '{DIRECTION_LOWER}'")
            cuts = spec.get("bands")
            if (not isinstance(cuts, list) or not cuts
                    or any(not _is_number(c) for c in cuts)
                    or any(a >= b for a, b in zip(cuts, cuts[1:]))):
                found.append(f"factor '{name}' bands must be a non-empty, strictly "
                             f"increasing list of finite numbers")
            if spec.get(ON_CUT_KEY, ON_CUT_UPPER) not in (ON_CUT_UPPER, ON_CUT_LOWER):
                found.append(f"factor '{name}' {ON_CUT_KEY} must be '{ON_CUT_UPPER}' "
                             f"or '{ON_CUT_LOWER}'")

    for key in ("favourable_values", "adverse_values", "break_reasons",
                "exception_reasons", "bar_moving_reasons"):
        if not isinstance(profile[key], list):
            found.append(f"{key} must be a list")
    if found:
        return found

    if not profile["favourable_values"] or not profile["adverse_values"]:
        found.append("favourable_values and adverse_values must each name at least one value")
    if any(v in profile["adverse_values"] for v in profile["favourable_values"]):
        found.append("a value cannot be both favourable and adverse")
    if not profile["break_reasons"] or not profile["exception_reasons"]:
        found.append("break_reasons and exception_reasons must each name at least one reason")
    if any(r not in profile["exception_reasons"] for r in profile["bar_moving_reasons"]):
        found.append("every bar_moving_reason must also be an exception_reason")
    if profile["on_break"] not in (ACTION_FLAG, ACTION_BLOCK):
        found.append(f"on_break must be '{ACTION_FLAG}' or '{ACTION_BLOCK}'")
    for key in ("outcome_field", "review_field"):
        if not isinstance(profile[key], str) or not profile[key].strip():
            found.append(f"{key} must be a non-empty string")
    counterparty = profile[COUNTERPARTY_KEY]
    if (not isinstance(counterparty, str) or not counterparty.strip()
            or counterparty != counterparty.strip()
            or ":" in counterparty or "/" in counterparty):
        found.append(f"{COUNTERPARTY_KEY} must be a non-empty, trimmed string without ':' or "
                     f"'/': it is part of the lens identity")
    for key in ("pool_limit", "cited_precedents"):
        value = profile[key]
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            found.append(f"{key} must be a positive integer")

    reviewers = profile.get(REVIEWERS_KEY, {})
    if not isinstance(reviewers, dict):
        found.append(f"{REVIEWERS_KEY} must be a mapping of reviewer name to public key")
    else:
        for name, key in reviewers.items():
            if not isinstance(name, str) or not name.strip() or name != name.strip():
                found.append(f"{REVIEWERS_KEY} name {name!r} must be a non-empty, trimmed string")
            if not _is_public_key(key):
                found.append(f"{REVIEWERS_KEY}['{name}'] must be a base64 Ed25519 public key")
        if profile["on_break"] == ACTION_BLOCK and not reviewers:
            found.append(f"on_break '{ACTION_BLOCK}' requires declared {REVIEWERS_KEY}: a block "
                         f"that any submitter can lift with a name is not a block")

    if SHORTFALL_KEY in profile and (not isinstance(profile[SHORTFALL_KEY], str)
                                     or not profile[SHORTFALL_KEY].strip()
                                     or profile[SHORTFALL_KEY] != profile[SHORTFALL_KEY].strip()):
        found.append(f"{SHORTFALL_KEY} must be a non-empty, trimmed field name")

    if profile.get(ON_NOT_COMPARABLE_KEY, ACTION_FLAG) not in (ACTION_FLAG, ACTION_BLOCK):
        found.append(f"{ON_NOT_COMPARABLE_KEY} must be '{ACTION_FLAG}' or '{ACTION_BLOCK}'")
    elif (profile.get("on_break") == ACTION_BLOCK
          and profile.get(ON_NOT_COMPARABLE_KEY) == ACTION_FLAG):
        found.append(f"on_break '{ACTION_BLOCK}' requires {ON_NOT_COMPARABLE_KEY} "
                     f"'{ACTION_BLOCK}': otherwise leaving a factor out turns a blocked "
                     f"denial into a flagged one")

    baseline = profile.get("baseline_bar", [])
    if not isinstance(baseline, list):
        found.append("baseline_bar must be a list of band mappings")
    elif isinstance(factors, dict):
        for i, point in enumerate(baseline):
            if not isinstance(point, dict) or sorted(point) != sorted(factors):
                found.append(f"baseline_bar[{i}] must give a band for exactly the declared factors")
            elif any(isinstance(b, bool) or not isinstance(b, int) for b in point.values()):
                found.append(f"baseline_bar[{i}] bands must be integers")
    return found


def not_comparable_action(profile: Mapping[str, Any]) -> str:
    """What a decision that cannot be compared does: the profile's
    on_not_comparable, or, when it names none, the same as on_break, so a
    blocking profile also blocks a decision with a factor left out."""
    return profile.get(ON_NOT_COMPARABLE_KEY, profile.get("on_break", ACTION_FLAG))


def scoped_name(name: str, profile: Mapping[str, Any]) -> str:
    """The lens name as it appears in the identity: <counterparty_id>/<name>.

    Raises ValueError when the profile names no usable counterparty, so an
    unscoped identity is never formed.
    """
    counterparty = profile.get(COUNTERPARTY_KEY) if isinstance(profile, Mapping) else None
    if (not isinstance(counterparty, str) or not counterparty.strip()
            or counterparty != counterparty.strip()
            or ":" in counterparty or "/" in counterparty):
        raise ValueError(f"profile names no usable {COUNTERPARTY_KEY}; "
                         f"see profile_violations()")
    return f"{counterparty}/{name}"


def counterparty_of(identity: str) -> Optional[str]:
    """The counterparty an identity names, or None for an unscoped one."""
    parts = identity.split(":") if isinstance(identity, str) else []
    if len(parts) != 3 or "/" not in parts[1]:
        return None
    return parts[1].split("/", 1)[0]


# ---------------------------------------------------------------------------
# The rule (pure functions: no ledger, no clock, no model)
# ---------------------------------------------------------------------------

def bands_for(fields: Mapping[str, Any], profile: Mapping[str, Any]
              ) -> Tuple[Optional[Dict[str, int]], Optional[str]]:
    """Band every declared factor. (bands, None), or (None, why not)."""
    bands: Dict[str, int] = {}
    for name in sorted(profile["factors"]):
        value = fields.get(name)
        if not _is_number(value):
            return None, f"{CAUSE_MISSING_FACTOR}{name}"
        spec = profile["factors"][name]
        place = (bisect.bisect_left if spec.get(ON_CUT_KEY) == ON_CUT_LOWER
                 else bisect.bisect_right)
        bands[name] = place(spec["bands"], value)
    return bands, None


def outcome_of(outcome: Mapping[str, Any], profile: Mapping[str, Any]) -> Optional[str]:
    value = outcome.get(profile["outcome_field"])
    if any(value is v or (type(value) is type(v) and value == v)
           for v in profile["favourable_values"]):
        return OUTCOME_FAVOURABLE
    if any(value is v or (type(value) is type(v) and value == v)
           for v in profile["adverse_values"]):
        return OUTCOME_ADVERSE
    return None


def outcome_with_shortfall(outcome: Mapping[str, Any], inputs: Mapping[str, Any],
                           profile: Mapping[str, Any]) -> Optional[str]:
    """outcome_of, then the profile's shortfall_field: a favourable outcome
    that granted less than was asked is adverse, and one whose amounts
    cannot be compared is not recognised (None)."""
    result = outcome_of(outcome, profile)
    field = profile.get(SHORTFALL_KEY)
    if result != OUTCOME_FAVOURABLE or field is None:
        return result
    granted, asked = outcome.get(field), inputs.get(field)
    if not _is_number(granted) or not _is_number(asked):
        return None
    return OUTCOME_ADVERSE if granted < asked else OUTCOME_FAVOURABLE


def _strength(bands: Mapping[str, int], profile: Mapping[str, Any]) -> Tuple[int, ...]:
    """Bands as a vector in which a larger number is always stronger."""
    return tuple(
        bands[name] if profile["factors"][name]["direction"] == DIRECTION_HIGHER else -bands[name]
        for name in sorted(profile["factors"]))


def _at_least(a: Tuple[int, ...], b: Tuple[int, ...]) -> bool:
    return all(x >= y for x, y in zip(a, b))


def at_least_as_strong(a: Mapping[str, int], b: Mapping[str, int],
                       profile: Mapping[str, Any]) -> bool:
    """True when the case banded a is at least as strong as the case banded
    b on every declared factor."""
    return _at_least(_strength(a, profile), _strength(b, profile))


def review_payload(identity: str, subject_id: str, bands: Mapping[str, int],
                   outcome: str, reason: str, reviewer: str) -> Dict[str, Any]:
    """What a reviewer signs: this rulebook, this case, these banded facts,
    this outcome, this reason. A signature for one case, or for one reading
    of its facts, is no use for another."""
    return {"statement": REVIEW_STATEMENT, "lens_identity": identity,
            "subject": subject_id,
            "bands": {name: int(bands[name]) for name in sorted(bands)},
            "outcome": outcome, "reason": reason, "reviewer": reviewer}


def sign_review(identity: str, subject_id: str, bands: Mapping[str, int], outcome: str,
                reason: str, reviewer: str, signing_priv_b64: str) -> str:
    """The reviewer's signature, made with the reviewer's own private key."""
    return sign(review_payload(identity, subject_id, bands, outcome, reason, reviewer),
                signing_priv_b64)


def _acknowledgment(review: Any, reasons: List[str], profile: Mapping[str, Any],
                    identity: Optional[str], subject_id: Optional[str],
                    bands: Mapping[str, int], outcome: str,
                    revoked: Iterable[str] = (), used: Iterable[str] = ()
                    ) -> Tuple[bool, Optional[str], Optional[str]]:
    """(acknowledged, signature that proved it, why a declared-roster review
    was refused). With no roster declared, a listed reason and a name are
    all there is to check, as before, except that a name a recorded
    revocation names acknowledges nothing from that row forward."""
    named = (isinstance(review, dict) and isinstance(review.get("reviewer"), str)
             and bool(review["reviewer"].strip()))
    roster = profile.get(REVIEWERS_KEY) or {}
    if not roster:
        if named and review["reviewer"].strip() in revoked:
            return False, None, REJECTED_REVOKED
        return bool(named and review.get("reason") in reasons), None, None
    if not isinstance(review, dict):
        return False, None, None
    if review.get("reason") not in reasons:
        return False, None, REJECTED_REASON
    reviewer = review["reviewer"].strip() if named else None
    if reviewer not in roster:
        return False, None, REJECTED_REVIEWER
    if reviewer in revoked:
        # still on the sealed roster, so earlier sign-offs replay; a recorded
        # revocation says this key stops counting from that row forward
        return False, None, REJECTED_REVOKED
    signature = review.get("signature")
    if not isinstance(signature, str) or not signature:
        return False, None, REJECTED_UNSIGNED
    try:
        proven = verify_signature(
            review_payload(str(identity), str(subject_id), bands, outcome,
                           review["reason"], reviewer),
            signature, roster[reviewer])
    except Exception:  # an unreadable signature or key proves nothing
        proven = False
    if not proven:
        return False, None, REJECTED_SIGNATURE
    if signature in used:
        # one signature acknowledges one decision: a sign-off that already
        # cleared an earlier entry clears nothing else
        return False, None, REJECTED_REUSED
    return True, signature, None


def evaluate(bands: Mapping[str, int], outcome: str, review: Any,
             pool: List[Mapping[str, Any]], profile: Mapping[str, Any], *,
             identity: Optional[str] = None, subject_id: Optional[str] = None,
             revoked: Iterable[str] = (), used: Optional[Iterable[str]] = None
             ) -> Dict[str, Any]:
    """One decision against the pool. Returns its entry (JSON-safe).

    pool is every earlier entry under the same lens identity, oldest first,
    each a mapping with "hash", "bands", "outcome" and "binding". identity
    and subject_id are what a reviewer's signature is checked against when
    the profile declares reviewers; they are not used otherwise. revoked
    names the declared reviewers whose key no longer counts for this
    decision (revocation_of_row).
    """
    mine = _strength(bands, profile)
    favourable = [p for p in pool if p["binding"] and p["outcome"] == OUTCOME_FAVOURABLE]
    adverse = [p for p in pool if p["binding"] and p["outcome"] == OUTCOME_ADVERSE]
    baseline = profile.get("baseline_bar", [])

    against: List[str] = []
    if outcome == OUTCOME_ADVERSE:
        against += [p["hash"] for p in favourable
                    if _at_least(mine, _strength(p["bands"], profile))]
        against += [f"{BASELINE_PREFIX}{i}" for i, point in enumerate(baseline)
                    if _at_least(mine, _strength(point, profile))]
        kind, reasons = "break", profile["break_reasons"]
    else:
        follows = (any(_at_least(mine, _strength(p["bands"], profile)) for p in favourable)
                   or any(_at_least(mine, _strength(point, profile)) for point in baseline))
        if not follows:
            against += [p["hash"] for p in adverse
                        if _at_least(_strength(p["bands"], profile), mine)]
            if baseline:
                against.append(BASELINE_UNMET)
        kind, reasons = "exception", profile["exception_reasons"]

    entry: Dict[str, Any] = {
        "bands": {name: int(bands[name]) for name in sorted(bands)},
        "outcome": outcome,
        "pool_size": len(pool),
        "against": against[:profile["cited_precedents"]],
        "against_count": len(against),
    }
    if not against:
        entry.update(status=STATUS_CONSISTENT, binding=True)
        return entry

    if used is None:
        # every signature an earlier entry was acknowledged with, including
        # entries a correction has since replaced, when the caller knows them
        used = {p["review_signature"] for p in pool if p.get("review_signature")}
    acknowledged, signature, refused = _acknowledgment(
        review, reasons, profile, identity, subject_id, bands, outcome, revoked, used)
    if acknowledged:
        entry.update(
            status=f"{kind}_acknowledged",
            binding=(kind == "exception" and review["reason"] in profile["bar_moving_reasons"]),
            reason=review["reason"],
            reviewer=review["reviewer"].strip(),
        )
        if signature is not None:
            # what the replay needs to check the signature from the row alone
            entry.update(subject=str(subject_id), review_signature=signature)
    else:
        entry.update(status=f"{kind}_unexplained", binding=False)
        if refused is not None:
            entry["review_refused"] = refused
    return entry


def not_comparable(why: str, pool_size: int) -> Dict[str, Any]:
    return {"status": STATUS_NOT_COMPARABLE, "binding": False,
            "not_comparable_because": why, "pool_size": pool_size}


def why_text(entry: Mapping[str, Any], pool: List[Mapping[str, Any]],
             profile: Mapping[str, Any]) -> str:
    """A sentence built only from the bands. No model, no free text."""
    # sorted: a row read back from the ledger does not keep insertion order
    own = ", ".join(f"{name} band {entry['bands'][name]}" for name in sorted(entry["bands"]))
    if entry["status"] == STATUS_CONSISTENT:
        return f"Consistent with {entry['pool_size']} earlier decision(s): {own}."
    cited = entry["against"][0]
    count = entry["against_count"]
    if cited == BASELINE_UNMET:
        return (f"Favourable outcome for a case at {own}, which does not meet the "
                f"declared baseline bar and follows no earlier favourable decision.")
    if cited.startswith(BASELINE_PREFIX):
        return (f"Adverse outcome for a case at {own}, which meets the declared "
                f"baseline bar on every declared factor.")
    bands = next(p["bands"] for p in pool if p["hash"] == cited)
    other = ", ".join(f"{name} band {bands[name]}" for name in sorted(bands))
    if entry["outcome"] == OUTCOME_ADVERSE:
        return (f"Adverse outcome for a case at {own}, which is at least as strong on "
                f"every declared factor as an earlier decision at {other} that received "
                f"the favourable outcome ({count} such precedent(s)).")
    return (f"Favourable outcome for a case at {own}, which is no stronger on every "
            f"declared factor than an earlier decision at {other} that received the "
            f"adverse outcome ({count} such precedent(s)).")


# ---------------------------------------------------------------------------
# Reading the pool back from recorded rows
# ---------------------------------------------------------------------------

def entry_of_row(row: Mapping[str, Any], identity: str) -> Optional[Mapping[str, Any]]:
    """This lens's entry on one governance_decision row, or None.

    decision_output is the stored column, the one a row's hash is recomputed
    over, so it wins whenever a row carries it. "output" is the same column
    under the name the ledger's own decision read path gives it; a row that
    carries both (an export with a key added to it) is read from the hashed
    one. Only a governance_decision row is read: on any other kind of row
    that column is not part of what the hash covers, so an entry found
    there was sealed by no one. A row that names no kind is one from the
    ledger's decision read path, which returns decisions only."""
    if row.get("record_kind", DECISION_KIND) != DECISION_KIND:
        return None
    output = row.get("decision_output", row.get("output"))
    if not isinstance(output, dict):
        return None
    lenses = output.get(OUTPUT_KEY)
    if not isinstance(lenses, dict):
        return None
    entry = lenses.get(identity)
    return entry if isinstance(entry, dict) else None


def _row_episode(row: Mapping[str, Any]) -> Optional[str]:
    """The episode a decision row's own hashed input names, or None."""
    input_data = row.get("input_data")
    episode = input_data.get("episode_id") if isinstance(input_data, dict) else None
    return episode if isinstance(episode, str) else None


def _pool_steps(rows: Iterable[Mapping[str, Any]], identity: str
                ) -> Iterable[Tuple[Optional[str], Optional[Dict[str, Any]]]]:
    """(episode, pool entry or None) for each row this lens screened, in row
    order. A comparable row with an episode replaces every earlier entry for
    the same episode (a correction recorded under the same id), so the pool
    holds only the newest comparable decision per case. A row this lens could
    not compare replaces nothing (step 98): a correction that drops a factor
    does not take a precedent out of the pool."""
    for row in rows:
        entry = entry_of_row(row, identity)
        if entry is None:
            continue
        if entry.get("status") == STATUS_NOT_COMPARABLE:
            yield None, None
            continue
        yield _row_episode(row), {
            "hash": row.get("current_hash"), "bands": entry["bands"],
            "outcome": entry["outcome"], "binding": bool(entry.get("binding")),
            "status": entry.get("status"), "reason": entry.get("reason"),
            "review_signature": entry.get("review_signature"),
            "episode": _row_episode(row)}


def _without_episode(pool: List[Dict[str, Any]], episode: Optional[str]
                     ) -> List[Dict[str, Any]]:
    if episode is None:
        return pool
    return [p for p in pool if p.get("episode") != episode]


def _replaced(pool: List[Dict[str, Any]], episode: Optional[str], current: Any
              ) -> List[Dict[str, Any]]:
    """The pool after the row with hash `current` for `episode`: every
    earlier entry for that episode is gone, the row's own entry stays."""
    if episode is None:
        return pool
    return [p for p in pool if p.get("episode") != episode or p["hash"] == current]


def precedents_from_rows(rows: Iterable[Mapping[str, Any]], identity: str
                         ) -> List[Dict[str, Any]]:
    """The pool: every comparable entry under this identity, in row order,
    only the newest comparable decision per episode."""
    pool: List[Dict[str, Any]] = []
    held: set = set()           # episodes with an entry in the pool
    for episode, entry in _pool_steps(rows, identity):
        if episode in held:     # only a correction pays for the scan
            pool = _without_episode(pool, episode)
            held.discard(episode)
        if entry is not None:
            pool.append(entry)
            if episode is not None:
                held.add(episode)
    return pool


def comparability(rows: Iterable[Mapping[str, Any]], identity: str) -> Dict[str, Any]:
    """How much of what this lens screened it could actually compare.

    A high not-comparable share means the check is being walked around,
    whether by accident (a feed that drops a field) or on purpose.
    """
    screened = 0
    causes: Dict[str, int] = {}
    for row in rows:
        entry = entry_of_row(row, identity)
        if entry is None:
            continue
        screened += 1
        if entry.get("status") == STATUS_NOT_COMPARABLE:
            cause = str(entry.get("not_comparable_because"))
            causes[cause] = causes.get(cause, 0) + 1
    missed = sum(causes.values())
    return {"screened": screened, "compared": screened - missed, "not_comparable": missed,
            "not_comparable_share": (missed / screened) if screened else 0.0,
            "by_cause": dict(sorted(causes.items()))}


class PrecedentIndex:
    """The pool, held in memory, with the two frontiers that decide a case.

    entries is every comparable entry in row order (what evaluate() takes
    as its pool). The frontiers are the minimal binding favourable cases
    and the maximal binding adverse cases: a decision departs from the
    record only if it does so against one of them, so a consistent decision
    is settled by looking at the frontiers alone. A departure is then handed
    to evaluate() over the full pool, so its entry is exactly the one the
    plain rule gives.

    refresh() catches up from a source that returns the newest `limit`
    decision rows, oldest first. If the last row this index saw is no longer
    in the record, the record changed underneath it and the index is rebuilt
    from scratch.
    """

    FIRST_BATCH = 32

    def __init__(self, identity: str, profile: Mapping[str, Any]):
        self.identity = identity
        self.profile = profile
        self._baseline = [_strength(point, profile)
                          for point in profile.get("baseline_bar", [])]
        self.reset()

    def reset(self) -> None:
        self.entries: List[Dict[str, Any]] = []
        self.by_hash: Dict[Any, Dict[str, Any]] = {}
        self.last_hash: Any = None
        self._favourable: List[Tuple[int, ...]] = []    # weakest binding favourable
        self._adverse: List[Tuple[int, ...]] = []       # strongest binding adverse
        # every signature an entry was acknowledged with, kept when a
        # correction replaces that entry: one signature, one decision
        self.signatures: set = set()
        self._episodes: set = set()     # episodes with an entry held

    def add(self, entry: Dict[str, Any]) -> None:
        self.entries.append(entry)
        self.by_hash[entry["hash"]] = entry
        if entry.get("episode") is not None:
            self._episodes.add(entry["episode"])
        if entry.get("review_signature"):
            self.signatures.add(entry["review_signature"])
        if not entry["binding"]:
            return
        strength = _strength(entry["bands"], self.profile)
        if entry["outcome"] == OUTCOME_FAVOURABLE:
            if not any(_at_least(strength, held) for held in self._favourable):
                self._favourable = [held for held in self._favourable
                                    if not _at_least(held, strength)] + [strength]
        elif not any(_at_least(held, strength) for held in self._adverse):
            self._adverse = [held for held in self._adverse
                             if not _at_least(strength, held)] + [strength]

    def _drop(self, episode: Optional[str]) -> None:
        """Forget every entry for this episode (a newer decision replaces
        it) and rebuild the frontiers from what is left."""
        if episode is None or episode not in self._episodes:
            return
        kept = _without_episode(self.entries, episode)
        last, signatures = self.last_hash, self.signatures
        self.reset()
        self.last_hash, self.signatures = last, signatures
        for entry in kept:
            self.add(entry)

    def refresh(self, source: Callable[[int], Iterable[Mapping[str, Any]]]) -> None:
        batch = self.FIRST_BATCH
        while True:
            rows = list(source(batch))
            position = None
            if self.last_hash is not None:
                position = next((i for i in range(len(rows) - 1, -1, -1)
                                 if rows[i].get("current_hash") == self.last_hash), None)
            if position is not None:
                unseen = rows[position + 1:]
                break
            if len(rows) < batch:           # the whole record is in hand
                self.reset()
                unseen = rows
                break
            batch *= 4
        for episode, entry in _pool_steps(unseen, self.identity):
            self._drop(episode)
            if entry is not None:
                self.add(entry)
        if rows:
            self.last_hash = rows[-1].get("current_hash")

    def assess(self, bands: Mapping[str, int], outcome: str, review: Any,
               subject_id: Optional[str] = None,
               revoked: Iterable[str] = ()) -> Dict[str, Any]:
        mine = _strength(bands, self.profile)
        follows = (any(_at_least(mine, held) for held in self._favourable)
                   or any(_at_least(mine, point) for point in self._baseline))
        if outcome == OUTCOME_ADVERSE:
            departs = follows
        else:
            departs = not follows and (bool(self._baseline) or any(
                _at_least(held, mine) for held in self._adverse))
        if departs:
            return evaluate(bands, outcome, review, self.entries, self.profile,
                            identity=self.identity, subject_id=subject_id,
                            revoked=revoked, used=self.signatures)
        return {"bands": {name: int(bands[name]) for name in sorted(bands)},
                "outcome": outcome, "pool_size": len(self.entries),
                "against": [], "against_count": 0,
                "status": STATUS_CONSISTENT, "binding": True}


def revocation_of_row(row: Mapping[str, Any], identity: str) -> Optional[str]:
    """The reviewer a reviewer_revocation row revokes for this lens
    identity, or None. A revocation that names no one who made it revokes
    nothing, like every other accountable row on the chain."""
    if row.get("record_kind") != REVOCATION_KIND:
        return None
    who, data = row.get("authorized_by"), row.get("data")
    if not isinstance(who, str) or not who.strip() or not isinstance(data, dict):
        return None
    reviewer = data.get("reviewer")
    if data.get("lens_identity") != identity or not isinstance(reviewer, str) or not reviewer:
        return None
    return reviewer


def ledger_revocations_source(ledger, identity: str) -> Callable[[], List[str]]:
    """Who is revoked for this lens identity on a ledger's chain right now."""
    return lambda: ledger.revoked_reviewers(identity)


def ledger_rows_source(ledger) -> Callable[[int], List[Mapping[str, Any]]]:
    """A precedent source over a ledger's existing decision read path.

    get_decisions returns newest first; the pool is replayed oldest first.
    """
    def read(limit: int) -> List[Mapping[str, Any]]:
        return list(reversed(ledger.get_decisions(limit=limit)))
    return read


def _row_subject(row: Mapping[str, Any], recorded: Any) -> Any:
    """Whose decision this row is: the episode its own hashed input names.

    A reviewer signs for one person's case. The entry repeats that person as
    "subject", but the entry is written by the party being checked, so the
    row's own input_data.episode_id is what a signature is held to. A row
    that carries its input and names no episode there is about no one a
    signature could be for (None). Only a row that carries no input column
    at all (not a row the ledger returns or exports) falls back to what its
    entry says.
    """
    if "input_data" not in row:
        return recorded
    input_data = row["input_data"]
    return input_data.get("episode_id") if isinstance(input_data, dict) else None


def _not_comparable_given(recorded: Mapping[str, Any], pool_size: int, at_limit: bool,
                          profile: Mapping[str, Any]) -> Dict[str, Any]:
    """What the rule gives for an entry recorded as not comparable, as far
    as the rows can say.

    Whether a factor was missing, or the outcome unrecognised, is a fact
    about the case and is not in the row: those two causes are taken as
    recorded (and counted by comparability()). What the rows do settle is
    checked: the pool size, that a not-comparable entry never binds, that
    the cause is one the rule can give for this factor list, and that the
    pool limit is only given as the cause when the pool had reached it.
    """
    cause = recorded.get("not_comparable_because")
    possible = (cause == CAUSE_OUTCOME
                or (cause == CAUSE_POOL_LIMIT and at_limit)
                or (isinstance(cause, str) and cause.startswith(CAUSE_MISSING_FACTOR)
                    and cause[len(CAUSE_MISSING_FACTOR):] in profile["factors"]))
    return {"binding": False, "pool_size": pool_size,
            "not_comparable_because": cause if possible else CAUSE_NOT_ONE_THE_RULE_GIVES}


ENTRY_NOT_ONE_THE_RULE_WRITES = "not a value the rule writes for this factor list"


def _names_lens_without_an_entry(row: Mapping[str, Any], identity: str) -> bool:
    """True when a decision row lists this lens among those that screened
    it but carries nothing a Binding Precedent lens writes in its place.
    The lens always seals an entry, so a bare name is not its work."""
    if row.get("record_kind", DECISION_KIND) != DECISION_KIND:
        return False
    output = row.get("decision_output", row.get("output"))
    lenses = output.get(OUTPUT_KEY) if isinstance(output, dict) else None
    return isinstance(lenses, dict) and identity in lenses


def _unreadable_entry(recorded: Mapping[str, Any], profile: Mapping[str, Any]
                      ) -> Optional[str]:
    """The key that makes a comparable entry unreadable, or None.

    The rule writes one whole-number band for each declared factor, between
    0 and the number of cuts, and one of the two outcomes. Anything else was
    not written by the rule and cannot be replayed.
    """
    bands, factors = recorded.get("bands"), profile["factors"]
    if (not isinstance(bands, dict) or sorted(bands) != sorted(factors)
            or any(isinstance(band, bool) or not isinstance(band, int)
                   or not 0 <= band <= len(factors[name]["bands"])
                   for name, band in bands.items())):
        return "bands"
    if recorded.get("outcome") not in (OUTCOME_FAVOURABLE, OUTCOME_ADVERSE):
        return "outcome"
    return None


def recheck_rows(rows: Iterable[Mapping[str, Any]], identity: str,
                 profile: Mapping[str, Any]) -> Dict[str, Any]:
    """Replay the rule over recorded rows, oldest first, and report every
    row whose recorded entry is not the one the rule gives.

    It trusts each row's recorded bands, outcome and review (they are what
    the row's hash sealed) and recomputes everything that follows from them
    and from the rows before. A precedent that was removed or altered shows
    up here as a later row whose status, binding or cited precedents no
    longer match. A reviewer's signature is checked against the person the
    row itself is about, so a signature given for one person's case does
    not acknowledge another's. An entry recorded as not comparable is held
    to what the rows can settle about it (_not_comparable_given), and a
    verdict recorded after the pool reached its limit is reported, because
    the rule gives none there. An entry the rule could not have written
    (a band missing or out of range, an outcome that is neither) is
    reported and is not taken as precedent.

    Raises ValueError when identity does not name the profile's
    counterparty, or names none (an unscoped identity, which no lens has
    since counterparties were scoped): replaying one counterparty's rule
    over another's pool would answer a question nobody asked.
    """
    named = counterparty_of(identity)
    if named is None or named != profile.get(COUNTERPARTY_KEY):
        raise ValueError(f"identity {identity!r} does not name the profile's "
                         f"{COUNTERPARTY_KEY} {profile.get(COUNTERPARTY_KEY)!r}")
    pool: List[Dict[str, Any]] = []
    mismatches: List[Dict[str, Any]] = []
    revoked: set = set()
    signed: set = set()     # every signature an entry was acknowledged with
    pool_episodes: set = set()  # episodes with an entry in the pool
    checked = 0
    for row in rows:
        gone = revocation_of_row(row, identity)
        if gone is not None:
            revoked.add(gone)       # from this row forward; nothing before it moves
            continue
        recorded = entry_of_row(row, identity)
        if recorded is None:
            if _names_lens_without_an_entry(row, identity):
                # the row says this lens screened it and seals no entry: the
                # lens floor would count it as screened and nothing compared it
                mismatches.append({"hash": row.get("current_hash"), "fields": ["entry"],
                                   "recorded": {"entry": None},
                                   "recomputed": {"entry": ENTRY_NOT_ONE_THE_RULE_WRITES}})
            continue
        # A decision for a case already recorded (a correction) is judged
        # against the pool as it stands, its own earlier decisions included,
        # and replaces them only afterwards.
        episode = _row_episode(row)
        try:
            at_limit = len(pool) >= profile["pool_limit"]
            if recorded.get("status") == STATUS_NOT_COMPARABLE:
                given = _not_comparable_given(recorded, len(pool), at_limit, profile)
                differing = sorted(key for key in given if recorded.get(key) != given[key])
                if differing:
                    mismatches.append({"hash": row.get("current_hash"), "fields": differing,
                                       "recorded": {k: recorded.get(k) for k in differing},
                                       "recomputed": {k: given[k] for k in differing}})
                continue
            checked += 1
            if at_limit:
                # the rule stops comparing at the limit; it never gives a verdict there
                mismatches.append({"hash": row.get("current_hash"), "fields": ["status"],
                                   "recorded": {"status": recorded.get("status")},
                                   "recomputed": {"status": STATUS_NOT_COMPARABLE}})
                continue
            unreadable = _unreadable_entry(recorded, profile)
            if unreadable is not None:
                # not an entry the rule could have written: reported, never a precedent
                mismatches.append({"hash": row.get("current_hash"), "fields": [unreadable],
                                   "recorded": {unreadable: recorded.get(unreadable)},
                                   "recomputed": {unreadable: ENTRY_NOT_ONE_THE_RULE_WRITES}})
                continue
            review = {"reason": recorded.get("reason"), "reviewer": recorded.get("reviewer"),
                      "signature": recorded.get("review_signature")}
            subject = _row_subject(row, recorded.get("subject"))
            if subject is None or (recorded.get("subject") is not None
                                   and recorded["subject"] != str(subject)):
                # the row names no one, or by the entry's own word the review
                # was for someone else: it acknowledges nothing here, whatever
                # its signature verifies under
                review["signature"] = None
            expected = evaluate(recorded["bands"], recorded["outcome"], review, pool, profile,
                                identity=identity, subject_id=subject,
                                revoked=frozenset(revoked), used=signed)
            if expected.get("review_signature"):
                signed.add(expected["review_signature"])
            differing = sorted(key for key in ("status", "binding", "against", "against_count",
                                               "pool_size", "subject")
                               if recorded.get(key) != expected.get(key))
            if differing:
                mismatches.append({"hash": row.get("current_hash"), "fields": differing,
                                   "recorded": {k: recorded.get(k) for k in differing},
                                   "recomputed": {k: expected.get(k) for k in differing}})
            pool.append({"hash": row.get("current_hash"), "bands": recorded["bands"],
                         "outcome": recorded["outcome"], "binding": expected["binding"],
                         "review_signature": expected.get("review_signature"),
                         "episode": episode})
        finally:
            # a row the lens could not compare replaces nothing (step 98)
            if recorded.get("status") != STATUS_NOT_COMPARABLE:
                if episode in pool_episodes:    # only a correction pays for the scan
                    pool = _replaced(pool, episode, row.get("current_hash"))
                if (episode is not None and pool
                        and pool[-1]["hash"] == row.get("current_hash")):
                    pool_episodes.add(episode)
                else:
                    pool_episodes.discard(episode)
    return {"ok": not mismatches, "checked": checked, "mismatches": mismatches}


# ---------------------------------------------------------------------------
# The lens
# ---------------------------------------------------------------------------

class BindingPrecedentLens(RegulatoryCassette):
    """One declared factor list, one pool of precedent.

    name and version are the lens identity, with the profile's
    counterparty_id ahead of the name; the profile is its content.
    The deck binds identity to content at insertion, so the factor list is
    sealed before the first decision is checked against it, and a changed
    list under the same version is refused there.

    revocation_source(), when given, returns the declared reviewers whose
    key no longer counts (ledger_revocations_source wraps a ledger's own
    read of its reviewer_revocation rows); without it nobody is revoked.

    precedent_source(limit) returns the newest `limit` recorded
    governance_decision rows, oldest first (ledger_rows_source wraps a
    ledger's own read path). The lens reads it through a PrecedentIndex.
    """

    MODES = (MODE_OBSERVER, MODE_LIVE)

    def __init__(self, name: str, version: str, profile: Dict[str, Any],
                 precedent_source: Callable[[int], Iterable[Mapping[str, Any]]],
                 regulation: str, authority: str,
                 revocation_source: Optional[Callable[[], Iterable[str]]] = None):
        self._name = name
        self._version = version
        self._profile = profile
        self._source = precedent_source
        self._revocations = revocation_source
        self._regulation = regulation
        self._authority = authority
        self._index: Optional[PrecedentIndex] = None
        self._pending: Optional[Tuple[str, Any, Dict[str, Any]]] = None

    @property
    def identity(self) -> str:
        try:
            name = scoped_name(self._name, self._profile)
        except ValueError:
            # Only an invalid lens gets here: get_config() raises for the same
            # profile, so validation refuses the lens and this unscoped
            # identity can name an error report but never a pool.
            name = self._name
        return f"{self.IDENTITY_DOMAIN}:{name}:{self._version}"

    def get_config(self) -> RegulatoryCassetteConfig:
        for part, value in (("name", self._name), ("version", self._version)):
            if ":" in str(value):
                # ':' separates the identity's parts; one inside a part makes
                # an identity counterparty_of() and the replay cannot read
                raise ValueError(f"lens {part} {value!r} contains ':', which separates "
                                 f"the parts of the lens identity")
        return RegulatoryCassetteConfig(
            name=scoped_name(self._name, self._profile),
            version=self._version,
            description=("Binding Precedent: holds each decision to the earlier decisions "
                         "recorded under the same declared factor list"),
            regulation=self._regulation,
            authority=self._authority,
        )

    def get_checks(self) -> Tuple[str, ...]:
        return (CHECK_NAME,)

    def get_profile(self) -> Dict[str, Any]:
        return self._profile

    def validate(self) -> bool:
        return not profile_violations(self._profile)

    def _assess(self, material: DecisionMaterial) -> Tuple[Dict[str, Any], PrecedentIndex]:
        profile = self._profile
        if self._index is None:
            self._index = PrecedentIndex(self.identity, profile)
        index = self._index
        index.refresh(self._source)
        pool_size = len(index.entries)
        # The amount asked for is the request's own, never an attribute of
        # the same name (material_from_episode lets attributes override it).
        asked = material.requested if material.requested is not None else material.input_fields
        outcome = outcome_with_shortfall(material.outcome, asked, profile)
        if outcome is None:
            return not_comparable(CAUSE_OUTCOME, pool_size), index
        bands, why_not = bands_for(material.input_fields, profile)
        if bands is None:
            return not_comparable(why_not, pool_size), index
        if pool_size >= profile["pool_limit"]:
            # Never drop old precedent to make room: stop comparing, loudly.
            return not_comparable(CAUSE_POOL_LIMIT, pool_size), index
        review = material.input_fields.get(profile["review_field"])
        revoked = frozenset(self._revocations()) if self._revocations is not None else frozenset()
        return index.assess(bands, outcome, review, material.subject_id, revoked), index

    @staticmethod
    def _key(material: DecisionMaterial) -> str:
        return json.dumps([material.subject_id, material.input_fields, material.outcome],
                          sort_keys=True, default=str)

    def annotate(self, material: DecisionMaterial) -> Dict[str, Any]:
        """This decision's entry for the hashed record. Read-only.

        The deck asks for the entry and then for the findings of the same
        decision. The entry is kept for that one following review(), so the
        finding and the sealed entry are one assessment, not two.
        """
        entry, index = self._assess(material)
        self._pending = (self._key(material), index.last_hash, entry)
        return entry

    def review(self, material: DecisionMaterial) -> List[RegulatoryFinding]:
        pending, self._pending = self._pending, None
        index = self._index
        if (pending is not None and index is not None
                and pending[0] == self._key(material) and pending[1] == index.last_hash):
            entry = pending[2]
        else:
            entry, index = self._assess(material)
        pool = [index.by_hash[cited] for cited in entry.get("against", ())
                if cited in index.by_hash]
        status = entry["status"]
        if status == STATUS_CONSISTENT:
            return []
        if status == STATUS_NOT_COMPARABLE:
            cause = entry["not_comparable_because"]
            return [RegulatoryFinding(
                check=CHECK_NAME,
                subject_id=material.subject_id,
                regulation=self._regulation,
                action=not_comparable_action(self._profile),
                classification=f"precedent_{status}",
                score=1.0,
                evidence={
                    "not_comparable_because": cause,
                    "pool_size": entry["pool_size"],
                    "why": (f"This decision could not be held to the record ({cause}). "
                            f"It was not compared with any earlier decision and does "
                            f"not become precedent."),
                    "score_meaning": "1.0 = the decision was not compared with recorded "
                                     "precedent; not a measure of severity",
                },
            )]
        action = (self._profile["on_break"] if status == STATUS_BREAK_UNEXPLAINED
                  else ACTION_FLAG)
        cited = [{"precedent_hash": p["hash"], "bands": p["bands"]}
                 for p in pool if p["hash"] in entry["against"]]
        evidence: Dict[str, Any] = {
            "own_bands": entry["bands"],
            "outcome": entry["outcome"],
            "against": list(entry["against"]),
            "against_count": entry["against_count"],
            "cited_precedents": cited,
            "pool_size": entry["pool_size"],
            "why": why_text(entry, pool, self._profile),
            "score_meaning": "1.0 = the decision departs from recorded precedent; "
                             "not a measure of severity and not a legal conclusion",
        }
        for key in ("reason", "reviewer", "review_signature", "review_refused"):
            if key in entry:
                evidence[key] = entry[key]
        return [RegulatoryFinding(
            check=CHECK_NAME,
            subject_id=material.subject_id,
            regulation=self._regulation,
            action=action,
            classification=f"precedent_{status}",
            score=1.0,
            evidence=evidence,
        )]
