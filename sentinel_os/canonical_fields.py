"""Canonical optional-field contract shared by the primary ledger and the twin.

WHY THIS FILE EXISTS
--------------------
Phase 1 added exactly one optional field to the SHA-256 canonical form
(`cassette_hash`) and did it in two places that must agree byte-for-byte:

  * governance/ledger_postgres.py::append_decision  (the writer)
  * twin_custody.py::recompute_current_hash          (the witness)

Phase 2 adds four more optional fields (cassette_code_hash, model_identity,
authorized_by, supersedes_hash). If the writer and the witness ever disagree
about *which* keys go into the canonical dict, or *in what form*, every honest
row silently starts failing verification on the twin -- a false DIVERGE that
looks exactly like tampering. That is the single highest-risk failure mode of
this whole phase.

To make divergence impossible-by-construction, both sides call the SAME
function here. There is no second list to forget to update.

THE CONTRACT (identical to the Phase-1 `cassette_hash` idiom)
------------------------------------------------------------
Each optional field is added to the canonical dict ONLY when it is present
and truthy on the row. Because `json.dumps(..., sort_keys=True)` omits absent
keys entirely, a row written before a field existed (value NULL) hashes to
EXACTLY the bytes it hashed to before -- so old rows stay verifiable with no
backfill, no re-hash, no chain break. New rows include the field. This is the
entire migration story for Items 3/5/7 and the supersession link in Item 6.

Fields are applied in a FIXED, documented order. sort_keys=True makes order
irrelevant to the hash, but a fixed order keeps the two call sites visually
identical and reviewable.

NOTHING here changes serialization. The primary uses default separators via
json.dumps(sort_keys=True, default=str); the twin's _ledger_dumps mirrors that
exactly. canonical_json's compact separators are a DIFFERENT serialization for
the envelope layer and are deliberately not touched.
"""
import hashlib
import json
from typing import Any, Dict, Optional

from cns.gate import GateOutcome, GatePosition

# Node-role vocabulary (2026-07-31, relocated here so the kernel doesn't
# reach into an IVR-side file for one shared constant): a governance path
# outside telephony -- sentinel_core.py's outcome/journey classification --
# needs to recognize a "queue" stop without importing anything IVR-specific.
# twilio_log_ingestion.py imports this back rather than redefining it, so
# there is exactly one place this string is spelled.
NODE_ROLE_QUEUE = "queue"

# The optional governance-decision fields that enter the hash when present.
# Order is fixed for reviewability; sort_keys makes it hash-irrelevant.
# Adding a new optional hashed field is a ONE-LINE change here -- and it lands
# on the writer and the witness simultaneously because both import this.
OPTIONAL_HASHED_FIELDS = (
    "cassette_hash",       # Phase 1: parameter-snapshot integrity
    "cassette_code_hash",  # Item 3: decision-code integrity
    "model_identity",      # Item 5: which model produced the decision
    "authorized_by",       # Item 7: the identity NAMED as accountable (role/key
                           #   name). A claim, not a verified fact -- write
                           #   paths only check it is non-empty. See
                           #   authorized_by_sig below and
                           #   governance/authorized_by_attestation.py.
    "supersedes_hash",     # Item 6: link from a supersession row to the row it supersedes
    "outcome_obligation",  # OutcomeV1: the maturation rule in force at decision time
    # Distinct from supersedes_hash on purpose: supersedes_hash is Item 6's
    # human-authored correction of an EXISTING decision's own verdict ("this
    # row's outcome was wrong; the corrected one is W"). replaces_hash is a
    # brand-new, independently-judged governance_decision that makes an
    # earlier decision's OUTCOME OBLIGATION moot (mortgage permanent
    # modification: a new loan number, a new decision, the old obligation
    # abandoned via outcome_v1.REASON_DECISION_SUPERSEDED -- never a
    # decision_supersession row). Conflating the two under one column would
    # make an examiner unable to tell "corrected" from "replaced" apart from
    # context. See cassettes/mortgage_cassette.py's module docstring and
    # obligation_supersession.py for where this is actually used.
    "replaces_hash",
    # AI cost tracking (2026-07-31): real token counts + computed dollar
    # cost from ai_cost_tracking.py, for whichever governance decision
    # actually called the Claude API (currently only safety_check, via
    # claude_governance_api.py -- see that module's docstring). A dict,
    # same as `output`, not a scalar -- everything about one call's cost
    # was computed together and belongs together. NULL/absent on every
    # decision that never called the API (nothing to disclose) and on
    # every row written before this field existed, same migration
    # guarantee every other optional field here already has.
    "ai_cost",
    # Item 9 (2026-07-31): which recommendation_shadow_run a
    # recommendation_shadow_score row is scoring. Its own field, not a
    # reuse of replaces_hash -- that field already has a specific,
    # fail-closed-enforced meaning (a NEW governance_decision replacing
    # an OLD one, see obligation_supersession.py) that this is not; a
    # shadow score isn't a decision at all, let alone one replacing
    # another, and overloading replaces_hash here would have made that
    # field mean two different things depending on record_kind with
    # nothing to warn a future reader which one they're looking at.
    "shadow_run_hash",
    # F2 (2026-08-07): which governance_decision row a human_selection
    # row is reviewing. Its own field for the same reason shadow_run_hash
    # is its own field and not a reuse of replaces_hash/supersedes_hash --
    # a human_selection isn't a decision, a correction, or a supersession,
    # it's a separate reviewer's verdict ON a decision, and needs a link
    # that means only that. See governance/human_selection_v1.py.
    "decision_hash",
    # Keyed attestation over the row's authorized_by claim: a hex
    # HMAC-SHA256, present only on rows that (a) carry an authorized_by
    # value AND (b) were written while ICEBERG_LEDGER_ATTESTATION_KEY was
    # configured. It attests that the row was written by a component
    # holding the service signing key and that the authorized_by string
    # has not changed since -- NOT that the named party holds any
    # authority (see governance/authorized_by_attestation.py). It rides
    # here, inside the chain, so a signature stripped from a row breaks
    # that row's current_hash recomputation. NULL/absent on every row
    # written without a key and every row predating this field -- same
    # migration guarantee every optional field above already has.
    "authorized_by_sig",
    # TACK Layer 5 (verdict receipts): the CNS canonical digest
    # (cns.gate.subject_digest) of the content this decision judged, its
    # input_data as stored. Computed by the writer, never taken from the
    # record; the witness recomputes it from the stored input_data and a
    # mismatch is a TRANSPLANTED verdict (moved onto content it was not
    # issued for). Present on governance_decision rows written from this
    # change on; absent -> omitted -> every earlier row keeps its bytes.
    "subject_digest",
    # Reserved for TACK Layer 1 (the MTD sequencer): the server-derived
    # seed that fixed the order of non-dependent validation gates for
    # this row (governance/authorized_by_attestation.derive_shuffle_seed).
    # Absent on every row written by a chain that was not shuffled, which
    # today is every row. Present-when-truthy, so no existing row changes
    # bytes; when present the witness re-derives it and a mismatch is
    # SEED_FORGED (the agent, not the server, chose the gate order).
    "shuffle_seed",
)


# ---------------------------------------------------------------------------
# Contract compliance attestation: the four contract record kinds and the
# fields each one hashes, in the order the writer builds them.
#
# This lives HERE, next to OPTIONAL_HASHED_FIELDS, for exactly the reason
# that list does. Three sites recompute these hashes -- the writer
# (ledger_postgres._append_contract_row), the primary's own verifier
# (ledger_postgres.verify_chain) and the witness
# (twin_custody.recompute_current_hash) -- and the outcome_harm_event
# build already proved what happens when one of them is missed: honest
# rows fail their own verification and it looks exactly like tampering.
# One list, imported by all three, so there is no second copy to forget.
#
# sort_keys=True makes the order hash-irrelevant; it is fixed so the
# three call sites stay visually comparable.
FLOOR_POLICY_RECORD_KIND = "floor_policy"

#: A named person's recorded act that one reviewer's key stops counting for
#: one Binding Precedent lens identity from this row forward
#: (regulatory_cassettes/binding_precedent.py). Earlier acknowledgments by
#: that reviewer stay what they were.
REVIEWER_REVOCATION_RECORD_KIND = "reviewer_revocation"

#: Precedent Transparency (bar_proofs.py): one signed entry of a
#: counterparty's bar chain, a commitment, a notice or a roster change. The entry is stored
#: whole; its own digest and the signer's signature live inside it. The
#: counterparty field is not named "counterparty" so get_contract_rows never
#: reads these rows as contract rows.
BAR_COMMITMENT_RECORD_KIND = "bar_commitment"
BAR_NOTICE_RECORD_KIND = "bar_notice"
BAR_ROSTER_RECORD_KIND = "bar_roster"
BAR_RECORD_KINDS = (BAR_COMMITMENT_RECORD_KIND, BAR_NOTICE_RECORD_KIND, BAR_ROSTER_RECORD_KIND)

#: A checkpoint of the neutral custodian's audit log (twin_custodian.py),
#: signed with the custodian's log key and kept on Sentinel's side, so a
#: later rewrite of that log contradicts a record the custodian does not
#: hold. The checkpoint is stored whole, signature included.
CUSTODIAN_CHECKPOINT_RECORD_KIND = "custodian_checkpoint"

#: A named person's recorded act of accepting a chain that does not match its
#: head anchor (or has none) and sealing it again from here
#: (scripts/accept_and_reseal_anchor.py). Holds what the old anchor said, so
#: how many rows were lost, or that history was replaced, stays on the chain.
ANCHOR_RESEAL_RECORD_KIND = "anchor_reseal"

#: From this row forward every governance_decision names the service that wrote
#: it and is signed. Written once per chain, at the first start of a harness
#: that signs its decisions. A kind of its own: the attestation_policy marker's
#: field list is hashed whole, so a field added there would break old markers.
DECISION_ATTESTATION_RECORD_KIND = "decision_attestation"

#: The same for cassette_binding rows: from this row forward each one names who
#: bound the version and is signed. Its own marker, because a chain already past
#: a decision_attestation row may hold unnamed bindings a writer made after it.
BINDING_ATTESTATION_RECORD_KIND = "binding_attestation"

#: The same for SIGNED_EVIDENCE_KINDS: from this row forward each one names who
#: recorded it and carries a signature over its content.
EVIDENCE_ATTESTATION_RECORD_KIND = "evidence_attestation"

#: The records a contract or disclosure conclusion is read from: when data
#: arrived, left, was approved to leave or was deleted, and what a lens
#: disclosed. A false one changes the conclusion without changing any row.
SIGNED_EVIDENCE_KINDS: tuple = (
    "contract_ingest", "contract_egress", "contract_approval", "contract_deletion",
    "regulatory_disclosure",
)

#: The kinds no writer of this ledger appends without an authorized_by, so
#: under enforcement each is signed (twin_custody.nameless_row). A decision is
#: not one of them: DECISION_ATTESTATION_RECORD_KIND says where that begins,
#: BINDING_ATTESTATION_RECORD_KIND says it for a cassette binding, and
#: EVIDENCE_ATTESTATION_RECORD_KIND for SIGNED_EVIDENCE_KINDS.
ALWAYS_NAMED_KINDS: tuple = (
    "decision_supersession", "human_selection", "contract_approval",
    "regulatory_cassette_inserted", "regulatory_cassette_removed",
    FLOOR_POLICY_RECORD_KIND, REVIEWER_REVOCATION_RECORD_KIND,
    CUSTODIAN_CHECKPOINT_RECORD_KIND, ANCHOR_RESEAL_RECORD_KIND,
    DECISION_ATTESTATION_RECORD_KIND, BINDING_ATTESTATION_RECORD_KIND,
    EVIDENCE_ATTESTATION_RECORD_KIND,
) + BAR_RECORD_KINDS

#: What a named person did, and no automated writer records: a reviewer's
#: answer, a correction, a reviewer struck off, a floor moved, leave for data
#: to go out, a broken chain accepted, a lens taken out (it lifts an enforced
#: floor). A harm event and a deletion may come from a program, so they are
#: not here although a person may be named. Where SIGNET's registry lists a purpose
#: for them, each is signed for that purpose alone (governance/signet_attestation.py).
PERSON_RECORD_KINDS: tuple = (
    "human_selection", "decision_supersession", REVIEWER_REVOCATION_RECORD_KIND, FLOOR_POLICY_RECORD_KIND,
    "contract_approval", ANCHOR_RESEAL_RECORD_KIND, "regulatory_cassette_removed",
)

CONTRACT_CANONICAL_FIELDS: Dict[str, tuple] = {
    # Data arrived under a contract. Starts the retention clock.
    "contract_ingest": ("counterparty", "ingest_id", "data_scope",
                        "received_at"),
    # One egress authorization decision, granted OR refused. `decision`
    # is hashed so a refusal cannot later read as an authorization.
    "contract_egress": ("counterparty", "decision", "data_scope", "recipient",
                        "recipient_class", "purpose", "approval_reference",
                        "occurred_at"),
    # An approval grant or its revocation. Revocation is a new row, never
    # an edit of the grant.
    "contract_approval": ("counterparty", "approval_id", "state", "recipient",
                          "recipient_class", "scope", "granted_at",
                          "expires_at", "revoked_at"),
    # A positive deletion event bound to the ingest it retires. `stamp` is
    # hashed and is always "attested" -- see record_contract_deletion.
    "contract_deletion": ("counterparty", "ingest_id", "deleted_at", "scope",
                          "method", "stamp"),
    # Not a contract row: the marker that a verifier floor is enforced, or
    # only reported, from this row forward (governance/floor_policy.py). It
    # has the same fixed shape, so it uses this list and its three sites.
    FLOOR_POLICY_RECORD_KIND: ("floor", "level", "set_at"),
    REVIEWER_REVOCATION_RECORD_KIND: ("lens_identity", "reviewer", "revoked_at"),
    BAR_COMMITMENT_RECORD_KIND: ("bar_counterparty", "seq", "entry"),
    BAR_NOTICE_RECORD_KIND: ("bar_counterparty", "seq", "entry"),
    BAR_ROSTER_RECORD_KIND: ("bar_counterparty", "seq", "entry"),
    CUSTODIAN_CHECKPOINT_RECORD_KIND: ("custodian_chain", "checkpoint"),
    ANCHOR_RESEAL_RECORD_KIND: ("found", "old_anchor_sha256", "old_head", "old_entries",
                                "entries_found", "why", "resealed_at"),
    DECISION_ATTESTATION_RECORD_KIND: ("required_from",),
    BINDING_ATTESTATION_RECORD_KIND: ("required_from",),
    EVIDENCE_ATTESTATION_RECORD_KIND: ("required_from",),
}

# Which contract kinds carry a finding body (stored in decision_output and
# hashed under "finding"). The other three hash no finding at all, and
# omitting the key entirely -- not passing None -- is what keeps the three
# sites byte-identical.
CONTRACT_KINDS_WITH_FINDING: tuple = ("contract_egress",)


# ---------------------------------------------------------------------------
# observed_event rows: the persisted form of an EventV1 (event_v1.py), one
# row per event, written in the same transaction as the governance_decision
# they belong to (ledger_postgres.append_decision's observed_events arg).
#
# Unlike a governance_decision, an observed_event has NO optional/legacy
# fields -- every field is always present because every such row is new
# (there is no pre-existing observed_event row to stay byte-compatible with).
# So this is a FIXED canonical form, not the present-when-truthy contract
# above. Same three recompute sites, same one-list rule:
#   * ledger_postgres.append_decision   (writer)
#   * ledger_postgres.verify_chain      (primary verifier)
#   * twin_custody.recompute_current_hash (witness)
#
# The event body is stored verbatim in the input_data JSONB column; each
# site pulls these keys from it in this fixed order (sort_keys makes order
# hash-irrelevant; fixed for reviewability).
OBSERVED_EVENT_CANONICAL_FIELDS: tuple = (
    "episode_id", "event_id", "domain", "kind",
    "occurred_at", "observed_at", "source", "provenance", "method",
    "fields", "detail", "schema_version", "reducer_version",
)


def observed_event_canonical(event_body: Dict[str, Any],
                             previous_hash: str) -> Dict[str, Any]:
    """The canonical dict hashed for one observed_event ledger row.

    `event_body` is the event as stored in the row's input_data column (the
    writer serializes an EventV1 into it; the verifiers read it straight
    back). `method` is carried as-is -- null for verified/attested events --
    so the form is identical no matter which site builds it.
    """
    canonical: Dict[str, Any] = {"record_kind": "observed_event"}
    for key in OBSERVED_EVENT_CANONICAL_FIELDS:
        canonical[key] = event_body.get(key)
    canonical["previous_hash"] = previous_hash
    return canonical


def observed_event_digest(event_body: Dict[str, Any]) -> str:
    """SHA-256 of what one event says, wherever it stands on a chain: the
    fields of its row's canonical form, without the link to the row before."""
    body = {key: event_body.get(key) for key in OBSERVED_EVENT_CANONICAL_FIELDS}
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()


# ---------------------------------------------------------------------------
# attestation_policy rows: the chain-native marker that authorized_by
# attestation is enforced from this row forward (TACK Layer 5, step 2.5).
#
# Written by the ledger at boot when enforcement is on and a signing key is
# configured, once per key fingerprint (a rotation adds a new marker). From
# the marker on, a row that names an accountable party and carries no
# signature is UNATTESTED. Rows before the marker are untouched: that is the
# backward-compatibility guarantee, and it is why the marker is in the chain
# rather than in configuration a verifier would have to be told about.
#
# Same pattern as observed_event: a FIXED canonical form (every marker row is
# new; there is nothing older to stay byte-compatible with), one function
# that builds it, imported by the writer, verify_chain and the witness. The
# body rides in the data JSONB; `reason` is the row's own column, hashed so
# the marker's human-readable statement is part of the receipt.
ATTESTATION_POLICY_RECORD_KIND = "attestation_policy"
ATTESTATION_POLICY_CANONICAL_FIELDS: tuple = ("key_fingerprint", "enforced_at")


def attestation_policy_canonical(body: Dict[str, Any], reason: Optional[str],
                                 previous_hash: str) -> Dict[str, Any]:
    """The canonical dict hashed for one attestation_policy ledger row."""
    canonical: Dict[str, Any] = {"record_kind": ATTESTATION_POLICY_RECORD_KIND}
    for key in ATTESTATION_POLICY_CANONICAL_FIELDS:
        canonical[key] = body.get(key)
    canonical["reason"] = reason
    canonical["previous_hash"] = previous_hash
    return canonical


def event_v1_to_body(event: Any) -> Dict[str, Any]:
    """Serialize an EventV1 (or anything with the same attributes) into the
    plain dict stored in an observed_event row's input_data column and hashed
    via observed_event_canonical. Kept here so the writer and any
    re-materializer agree on the shape."""
    return {
        "episode_id": str(event.episode_id),
        "event_id": str(event.event_id),
        "domain": str(event.domain),
        "kind": str(event.kind),
        "occurred_at": float(event.occurred_at),
        "observed_at": float(event.observed_at),
        "source": str(event.source),
        "provenance": str(event.provenance),
        "method": None if event.method is None else str(event.method),
        "fields": dict(event.fields),
        "detail": dict(event.detail),
        "schema_version": int(event.schema_version),
        "reducer_version": str(event.reducer_version),
    }


def apply_optional_hashed_fields(canonical: Dict[str, Any],
                                 source: Dict[str, Any]) -> Dict[str, Any]:
    """Add each optional hashed field to `canonical` iff present-and-truthy in `source`.

    `source` is a plain dict of already-resolved values (the writer builds it
    from the record; the witness builds it from the shipped row). Mutates and
    returns `canonical` for call-site convenience.

    Truthiness gate (not just "is not None") deliberately mirrors the Phase-1
    `if cassette_hash:` guard: an empty string is treated as absent so a blank
    column can never shift the hash of an otherwise-identical row.
    """
    for field in OPTIONAL_HASHED_FIELDS:
        value = source.get(field)
        if value:
            canonical[field] = value
    return canonical


# ---------------------------------------------------------------------------
# The CNS gate record a governance_decision carries in its hashed output.
# Built here so the writer that stamps it, the primary verifier and the twin
# that re-derive it all call the SAME function: a verifier that derived the
# gate its own way could not say the writer got it wrong, only that the two
# disagree. Moved from governance/ledger_postgres.py, which re-exports
# gate_outcome_of under its old name.
# ---------------------------------------------------------------------------

def gate_outcome_of(output: Dict[str, Any]) -> str:
    """The CNS GateOutcome a decision output amounts to, as its value.

    A decision output declares approval under "approved" (GovernanceHarness)
    or "safe" (the governor's own answer); `is True`, never truthiness, the
    same guard the harness applies. An output that declares neither passes
    nothing: fail-closed, the posture of every gate in the library.
    """
    for key in ("approved", "safe"):
        if key in output:
            outcome = GateOutcome.PASS if output[key] is True else GateOutcome.TERMINAL_BREACH
            return outcome.value
    return GateOutcome.TERMINAL_BREACH.value


#: Stamped by append_decision into every decision output it writes from
#: here on, inside the hashed output mapping: this row's one reading is its
#: CNS gate outcome (gate_outcome_of), and its declaration passed
#: declaration_fault. Rows without it were written before, and every reader
#: keeps reading them as it always has.
DECISION_READING_KEY = "decision_reading"
#: The queue job a decision was recorded for, stamped into the hashed output by
#: the ledger when the row would otherwise not say: on a correction, and on a
#: decision whose job id is not its episode_id.
SUBMISSION_JOB_ID_KEY = "submission_job_id"
#: The ids of the observed_event rows a decision was written with, in order,
#: stamped into the hashed output by the ledger when there are any. The
#: decision's signature covers it, so it says which event rows are genuine
#: (governance/event_coverage.py).
RECORDED_EVENTS_KEY = "recorded_events"
#: The digest of each of those rows' events, in the same order
#: (observed_event_digest). Under the decision's signature it says what each
#: event was, where the ids alone only say which ones there were.
RECORDED_EVENT_DIGESTS_KEY = "recorded_event_digests"
#: What the systems a case came from signed about it
#: (governance/source_statement.py), and when the ledger got them, by its own
#: clock in milliseconds. Stamped by the ledger, never taken from a caller.
SOURCE_STATEMENTS_KEY = "source_statements"
SOURCE_RECEIVED_AT_KEY = "source_received_at"
DECISION_READING_GATE = "cns_gate"


def declaration_fault(output: Dict[str, Any]) -> Optional[str]:
    """Why `output` does not declare one unambiguous decision, or None.

    gate_outcome_of reads "approved" first and "safe" second, by `is True`.
    That reading is kept for every row already written, but a new output
    may not depend on it: each key that is present must be an exact bool,
    and when both are present they must agree. Otherwise the gate (`is
    True`) and a truthiness reader see different decisions in the same
    output: "false" or 1 under "approved", or {"approved": True, "safe":
    False}. An output declaring neither is not ambiguous: it passes nothing.
    """
    declared = {key: output[key] for key in ("approved", "safe") if key in output}
    for key, value in declared.items():
        if not isinstance(value, bool):
            return (f"output[{key!r}] is {value!r}, not True or False, so "
                    f"readers of the decision can disagree about what it was")
    if len(set(declared.values())) > 1:
        return (f"output declares approved={declared['approved']!r} and "
                f"safe={declared['safe']!r}, which contradict each other")
    return None


def gate_record(output: Dict[str, Any], cassette_version: Any) -> Dict[str, str]:
    """The gate identity append_decision stamps into output["gate"]: which
    gate judged (the cassette version), at which end (a cassette judges
    produced input, so OMEGA), and what it said in the CNS vocabulary,
    derived from the decision's own declaration. Stamped keys (the gate
    itself, the bar heads) do not enter the derivation."""
    return {
        "name": cassette_version,
        "position": GatePosition.OMEGA.value,
        "outcome": gate_outcome_of(output),
    }
