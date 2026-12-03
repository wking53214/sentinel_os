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
import re
from typing import Any, Dict, List, Optional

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
# uai2_provider_execution rows: UAI-2 provider-execution provenance.
#
# The UAI-2 record rides verbatim in input_data. Its own final.record_sha256
# is what UAI-2 computes over the record body, and it is hashed here. The
# Sentinel current_hash therefore binds the exact stored record without
# replacing UAI-2's digest: both identities exist side by side.
#
# This row documents what a provider execution did. It does not authorize the
# execution, judge its correctness, or grant any access.
#
# Like observed_event, the canonical form is fixed (every such row is new),
# and one builder is shared by the writer, verify_chain, and the twin. The
# embedded record is also checked structurally and digest-wise on every site
# by validate_uai2_provider_record, so a tampered body fails the same way
# everywhere.
UAI2_PROVIDER_EXECUTION_RECORD_KIND = "uai2_provider_execution"
UAI2_SUPPORTED_SCHEMAS: tuple = ("uai2.provenance.v1",)
_UAI2_HEX64 = re.compile(r"^[0-9a-f]{64}$")


def _uai2_sha256(value: Any) -> str:
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def uai2_record_digest(record: Dict[str, Any]) -> Optional[str]:
    """Recompute UAI-2's record_sha256: the digest of the record body with
    final.record_sha256 removed. Matches UAI-2's own digest definition."""
    final = record.get("final")
    if not isinstance(final, dict):
        return None
    body = dict(record)
    body["final"] = {k: v for k, v in final.items() if k != "record_sha256"}
    return _uai2_sha256(body)


def _stage_object(stages: Dict[str, Any], name: str, errors: List[str]) -> Dict[str, Any]:
    """A stage (or raw_response) as a dict. Missing becomes {} so the
    linkage checks report it; a present non-object is reported and treated
    as {} so no nested access can raise."""
    value = stages.get(name)
    if value is None:
        return {}
    if not isinstance(value, dict):
        errors.append(f"{name} is not an object")
        return {}
    return value


def validate_uai2_provider_record(record: Any) -> List[str]:
    """Structural and digest checks for one UAI-2 record. Returns error
    strings; an empty list means every check passed. Same checks, same
    order, as the no-prompt checks of UAI-2's uai2_provenance_validate."""
    if not isinstance(record, dict):
        return ["UAI-2 record is not an object"]
    if record.get("schema") not in UAI2_SUPPORTED_SCHEMAS:
        return [f"unsupported UAI-2 schema {record.get('schema')!r}"]
    errors: List[str] = []
    execution_id = record.get("execution_id")
    if not isinstance(execution_id, str) or not execution_id.startswith("stack-exec-"):
        errors.append("execution_id is not a STACK execution id")
    final = record.get("final")
    stages = record.get("stages")
    if not isinstance(final, dict) or not isinstance(stages, dict):
        return errors + ["UAI-2 record is missing final or stages"]

    stored = final.get("record_sha256")
    if not isinstance(stored, str) or not _UAI2_HEX64.match(stored):
        errors.append("final.record_sha256 is missing or not a sha256")
    elif stored != uai2_record_digest(record):
        errors.append("final.record_sha256 does not match the recomputed digest")

    req = _stage_object(stages, "request", errors)
    inv = _stage_object(stages, "adapter_invocation", errors)
    norm = _stage_object(stages, "normalized_response", errors)
    raw = _stage_object(inv, "raw_response", errors)
    req_id = req.get("stage_id")
    inv_id = inv.get("stage_id")
    norm_id = norm.get("stage_id")

    if req_id != f"{execution_id}:request":
        errors.append("request stage is not linked to the execution id")
    if req.get("parent_id") is not None:
        errors.append("request stage must be a root")
    if inv.get("execution_id") != execution_id or inv.get("parent_id") != req_id:
        errors.append("adapter invocation is not linked to the request stage")
    if norm.get("parent_id") != inv_id or norm_id != f"{execution_id}:normalized-response":
        errors.append("normalized response is not linked to the invocation")
    if final.get("parent_id") != execution_id or final.get("child_ids") != [req_id, inv_id, norm_id]:
        errors.append("final record child links do not match the three stages")
    if final.get("stage_id") != f"{execution_id}:final":
        errors.append("final stage id is not linked to the execution id")

    native = inv.get("native_request_id")
    if native is not None and (native == execution_id or str(native).startswith("stack-")):
        errors.append("provider-native request id collides with a STACK identifier")

    if raw.get("state") == "captured":
        if not isinstance(raw.get("sha256"), str) or not _UAI2_HEX64.match(raw["sha256"]):
            errors.append("captured raw response has no valid sha256")
    elif raw.get("state") == "unavailable":
        if raw.get("sha256") is not None:
            errors.append("unavailable raw response carries a digest")
    else:
        errors.append("raw response state is neither captured nor unavailable")

    state = inv.get("evidence_state")
    if state == "unavailable":
        if inv.get("outcome") != "unavailable":
            errors.append("unavailable evidence must have invocation outcome unavailable")
        if raw.get("state") != "unavailable":
            errors.append("unavailable evidence claims a captured raw response")
    elif state == "present":
        if inv.get("outcome") not in ("success", "failure"):
            errors.append("present evidence has invalid invocation outcome")
    else:
        errors.append("evidence_state is neither present nor unavailable")

    if norm.get("state") == "produced":
        fields = norm.get("fields")
        if not isinstance(fields, dict):
            errors.append("produced normalized response has no fields")
        elif norm.get("normalized_sha256") != _uai2_sha256(fields):
            errors.append("normalized_sha256 does not match its fields")
        if record.get("outcome") != "success":
            errors.append("produced response with non-success outcome")
    elif norm.get("state") == "not_produced":
        if norm.get("normalized_sha256") is not None or norm.get("fields") is not None:
            errors.append("not_produced normalized response carries data")
        if record.get("outcome") != "failure" or not record.get("error_category"):
            errors.append("failure outcome must carry an error category and no response")
    else:
        errors.append("normalized response state is invalid")
    return errors


def uai2_provider_execution_canonical(record: Any, reason: Optional[str],
                                      previous_hash: str) -> Dict[str, Any]:
    """The canonical dict hashed for one uai2_provider_execution ledger row.

    `record` is the UAI-2 record as stored in input_data. `reason` is the
    row's own column, hashed so the row's stated summary is part of the
    receipt. The UAI-2 digest is included, which binds the stored body.
    """
    record = record if isinstance(record, dict) else {}
    final = record.get("final") if isinstance(record.get("final"), dict) else {}
    return {
        "record_kind": UAI2_PROVIDER_EXECUTION_RECORD_KIND,
        "execution_id": record.get("execution_id"),
        "uai2_schema": record.get("schema"),
        "uai2_record_sha256": final.get("record_sha256"),
        "outcome": record.get("outcome"),
        "error_category": record.get("error_category"),
        "reason": reason,
        "previous_hash": previous_hash,
    }
