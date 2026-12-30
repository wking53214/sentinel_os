"""
Forensic cassette serialization for ledger reconstruction.

When a decision is made, we capture the ENTIRE cassette configuration
at that moment (not just the version string). This lets regulators ask:
"Did you change the cassette after this decision was made?" and proves
the answer in the ledger.

Every cassette snapshot is:
- Serialized deterministically (sort_keys=True)
- Hashed with SHA-256
- Stored in the ledger alongside the decision
- Linked via the hash chain (tampering breaks the chain)

Regulators can then call reconstruct_cassette_for_decision(decision_id)
to pull the exact policy from the ledger and cryptographically verify
it matches the cassette hash stored in the chain.
"""

import json
import hashlib
import sys
from pathlib import Path
from typing import Any, Dict


# Item 3: modules whose source is included in the cassette CODE hash beyond the
# concrete cassette module itself. These hold the decision logic a cassette
# inherits or shares (base scoring, intent-label mapping, the parameter schema
# that constrains behavior). This is a DECLARED allowlist, deliberately NOT the
# full transitive import closure: hashing every transitive dependency (stdlib,
# json, typing, ...) would make the hash brittle -- an unrelated edit anywhere
# in the dependency graph would change every cassette's code hash and force a
# re-binding for no governance reason. The tradeoff is explicit and documented:
# the hash covers the cassette's own code and the shared governance code it runs
# on, not code outside this boundary. COMPLIANCE.md states this scope honestly.
_GOVERNANCE_CODE_MODULES = (
    "cassette_interface",      # kernel Cassette ABC: judge/explain, identity, manifest
    "cassette_schema",         # parameter bounds/validation that constrain decisions
    "cassette_capabilities",   # capability contracts: which surfaces exist and what they require
    "episode",                 # the ground-truth record + its integrity invariants
    # EventV1/OutcomeV1. Same class of code as episode.py exactly: these
    # define what the system will ACCEPT as a fact and what it will accept
    # as a resolution. An edit to the method rule, the provenance stamps,
    # or the bounded unresolved-reason vocabulary changes what a decision
    # record means, so it must move every cassette's code hash -- the same
    # boundary the regulatory modules above were added under, applied at
    # the moment these modules were born rather than a session later.
    "event_v1",
    "outcome_v1",
    # Regulatory-cassette framework: the lens contract, the shared
    # regulation-parameterized checkers, and the deck that enforces
    # insertion binding + disclosure-first live action. Governance code
    # by any definition -- an edit to the specificity checker or the
    # disclosure path MUST move every cassette's code hash, exactly
    # like an edit to episode.py does. (This boundary was missed once
    # before; declared here the same session the modules were born.)
    "regulatory_cassette_interface",
    "regulatory_checks",
    "regulatory_deck",
    # Contract compliance attestation. Same boundary, same reasoning as
    # the regulatory modules directly above: these define what the
    # system accepts as a fact about what left, what was deleted, and
    # what was approved. An edit to the egress permission logic, the
    # retention status vocabulary, or the counterparty scoping of a
    # report changes what a compliance statement MEANS, so it must move
    # every cassette's code hash.
    #
    # Yes, this means an edit here bumps the code hash for cassettes
    # that never touch contract machinery -- the same is already true
    # of the regulatory modules for a domain cassette that never loads
    # a lens. The boundary is "is this governance code", not "does this
    # particular cassette call it", and drawing it the other way would
    # make the code hash a statement about call graphs rather than
    # about what the system will accept as true.
    "contract_cassette",
    "contract_egress",
    "contract_retention",
    "contract_attestation",
    # Scope 2: the files that make the approve or refuse call. The governor
    # (its instruction, which model it asks, any failure means refuse) and the
    # fence around what it is sent; the harness (the trigger comparison, and
    # only a true "safe" approves); the count the trigger is compared with; and
    # the conservation boundary every governed decision must pass.
    #
    # Left out on purpose: governance/ledger_postgres.py, which is storage code
    # that changes often. Also outside, as anything not named here is: the rest
    # of the worker, the rest of the conservation package, epistemic/dit_gate.py,
    # installed libraries, settings, and the AI model itself. COMPLIANCE.md says so.
    "governance_decider",
    "governor_injection_defense",
    "governance_harness",
    "issue_count",
    "conservation.boundary",
)


# Which list the hash covers, for the reader of an old row: the binding rows do
# not carry it, the version labels do (COMPLIANCE.md, "Fingerprint scope").
#   1  every module above down to contract_attestation
#   2  scope 1 plus the files that make the approve or refuse call
CODE_HASH_SCOPE = 2

_KERNEL_DIR = Path(__file__).resolve().parent


class CodeHashError(RuntimeError):
    """A file the code hash covers cannot be read, or is not the file that runs."""


def _source_text(module_name: str, path: Path, loaded: Any) -> str:
    """The source text of one covered module, read from disk.

    Read as text and never through an import: a module that fails to import
    here would leave its later edits invisible. Raises CodeHashError when the
    file cannot be read, or when the module already loaded under that name came
    from somewhere else (a compiled-only copy, another directory), because the
    hash would then describe code that is not the code that runs.
    """
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise CodeHashError(
            f"the source of {module_name} cannot be read at {path} "
            f"({type(exc).__name__}). Its code hash would not describe the code that "
            f"runs, so nothing is bound. Restore the file.") from exc
    running = getattr(loaded, "__file__", None)
    if running is not None and not Path(running).resolve().samefile(path):
        raise CodeHashError(
            f"{module_name} runs from {running}, and the code hash covers {path}. "
            f"Nothing is bound until they are the same file.")
    return text


def _covered_source(module_name: str) -> str:
    path = _KERNEL_DIR.joinpath(*module_name.split(".")).with_suffix(".py")
    return _source_text(module_name, path, sys.modules.get(module_name))


def _cassette_source(cassette_obj: Any) -> str:
    module_name = type(cassette_obj).__module__
    module = sys.modules.get(module_name)
    running = getattr(module, "__file__", None)
    if running is None or not str(running).endswith(".py"):
        raise CodeHashError(
            f"the cassette {type(cassette_obj).__name__} comes from {module_name}, which "
            f"has no readable source file ({running}). Its decision code cannot be "
            f"hashed, so nothing is bound.")
    return _source_text(module_name, Path(running), module)


def compute_cassette_code_hash(cassette_obj: Any) -> str:
    """Deterministic SHA-256 over the cassette's DECISION CODE.

    cassette_hash covers parameter VALUES; this covers the CODE that runs on
    them (score_outcome_quality, _infer_intent_to_label, evaluate/validate, and
    the shared governance modules above). Two cassettes with identical
    parameters but different scoring logic hash IDENTICALLY under cassette_hash
    and DIFFERENTLY here -- which is the whole point of Item 3 / hole F-H.

    Runtime-stable: hashes source text, so the same checkout on two machines
    (and the same object loaded twice in one process) produces the same hash.
    Order is fixed and the concrete module is labeled, so the digest is
    reproducible and diff-attributable.

    Fail-closed: a covered file that cannot be read raises CodeHashError, so a
    cassette or lens whose code cannot be hashed is not bound.
    """
    # The concrete cassette module (e.g. ivr_cassette): the module that defines
    # the object's class, so a subclass hashes its own file.
    parts = [f"# module: {type(cassette_obj).__module__}\n{_cassette_source(cassette_obj)}"]

    # The declared shared governance code, in fixed order.
    for mod in _GOVERNANCE_CODE_MODULES:
        parts.append(f"# module: {mod}\n{_covered_source(mod)}")

    combined = "\n\n".join(parts)
    return hashlib.sha256(combined.encode("utf-8")).hexdigest()


def serialize_cassette_for_ledger(governance_params: Any) -> Dict[str, Any]:
    """
    Serialize the cassette snapshot for storage in the ledger.

    Takes a GovernanceParameters object (from cassette_schema.py) and
    returns a JSON-safe dict that captures:
    - Schema version (self-describing: records survive schema evolution)
    - Cassette version (domain:name:version)
    - Every parameter with bounds, type, value, metadata

    This snapshot becomes part of the ledger record and is
    cryptographically linked via the hash chain. It answers:
    "What policy governed this decision?"
    """
    # One source of truth: GovernanceParameters.snapshot() IS the
    # policy snapshot shape. This function used to hand-build the same
    # dict field-by-field -- a second serializer that silently drifted
    # the moment snapshot() gained a field (the 2.0.0 capability
    # manifest), which is exactly the two-places-that-can-quietly-
    # disagree pattern the cassette system exists to end. Pre-existing
    # duplication, fixed here rather than patched around.
    return governance_params.snapshot()


def compute_cassette_hash(cassette_snapshot: Dict[str, Any]) -> str:
    """
    Deterministic SHA-256 hash of the cassette snapshot.

    Use this to prove the cassette at decision time matches the one
    you have now. If the hashes don't match, the cassette was changed
    after the decision was made (tampering detected).

    The hash is deterministic (sort_keys=True) so the same cassette
    always produces the same hash.
    """
    canonical = json.dumps(cassette_snapshot, sort_keys=True, default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()


def reconstruct_cassette_for_decision(ledger_decision: Dict[str, Any]) -> Dict[str, Any]:
    """
    Given a decision record from the ledger, reconstruct the cassette
    that governed it.

    This is the "show me your proof" endpoint for regulators.

    Returns:
    {
        "decision_id": <id>,
        "cassette_snapshot": <full cassette config>,
        "cassette_hash": <SHA-256>,
        "cassette_version": <domain:name:version>,
        "timestamp": <ISO 8601>,
        "integrity_verified": True/False (hash matches)
    }

    Raises ValueError if:
    - No cassette snapshot in the decision (pre-migration record)
    - Cassette snapshot is corrupted (hash mismatch)
    """
    cassette_snapshot = ledger_decision.get("cassette_snapshot")
    cassette_hash = ledger_decision.get("cassette_hash")

    if not cassette_snapshot:
        raise ValueError(
            f"Decision {ledger_decision.get('id')} has no cassette snapshot. "
            "It was recorded before cassette snapshots were stored in the ledger "
            "(pre-forensic-upgrade record). Cannot reconstruct cassette."
        )

    if not cassette_hash:
        raise ValueError(
            f"Decision {ledger_decision.get('id')}: cassette_hash is missing. "
            "Ledger record is incomplete."
        )

    # Verify integrity: recompute hash and compare
    computed_hash = compute_cassette_hash(cassette_snapshot)
    integrity_ok = computed_hash == cassette_hash

    if not integrity_ok:
        raise ValueError(
            f"Decision {ledger_decision.get('id')}: cassette snapshot is CORRUPTED. "
            f"Stored hash: {cassette_hash}, recomputed: {computed_hash}. "
            f"Ledger entry may have been tampered with."
        )

    return {
        "decision_id": ledger_decision.get("id"),
        "cassette_snapshot": cassette_snapshot,
        "cassette_hash": cassette_hash,
        "cassette_version": ledger_decision.get("cassette_version"),
        "timestamp": ledger_decision.get("timestamp"),
        "integrity_verified": True,
    }


def validate_cassette_snapshot_chain(ledger_decisions: list) -> Dict[str, Any]:
    """
    Audit multiple decisions to prove all cassette snapshots are
    consistent and uncorrupted.

    Returns:
    {
        "total_decisions": N,
        "snapshots_verified": M,
        "corrupted": [],
        "pre_migration": [],
        "all_ok": True/False
    }

    Used for regulatory audits: "Prove your cassette snapshots are real."
    """
    result = {
        "total_decisions": len(ledger_decisions),
        "snapshots_verified": 0,
        "corrupted": [],
        "pre_migration": [],
        "all_ok": True,
    }

    for decision in ledger_decisions:
        decision_id = decision.get("id")

        if not decision.get("cassette_snapshot"):
            result["pre_migration"].append(decision_id)
            continue

        try:
            reconstruct_cassette_for_decision(decision)
            result["snapshots_verified"] += 1
        except ValueError as e:
            result["corrupted"].append(
                {"decision_id": decision_id, "error": str(e)}
            )
            result["all_ok"] = False

    return result
