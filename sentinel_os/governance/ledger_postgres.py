"""
PostgreSQL Ledger Adapter - Production-grade persistent audit trail

Replaces LocalDiskAdapter with real database: transactions, durability, ACID
"""

import contextlib
import contextvars
import dataclasses
import json
import hashlib
import logging
import math
import os
import re
import time
from canonical_fields import (CONTRACT_CANONICAL_FIELDS,
                              CONTRACT_KINDS_WITH_FINDING,
                              apply_optional_hashed_fields,
                              event_v1_to_body,
                              observed_event_canonical, observed_event_digest,
                              ATTESTATION_POLICY_RECORD_KIND,
                              FLOOR_POLICY_RECORD_KIND,
                              REVIEWER_REVOCATION_RECORD_KIND,
                              BAR_COMMITMENT_RECORD_KIND,
                              BAR_NOTICE_RECORD_KIND,
                              BAR_RECORD_KINDS,
                              BAR_ROSTER_RECORD_KIND,
                              CUSTODIAN_CHECKPOINT_RECORD_KIND,
                              ANCHOR_RESEAL_RECORD_KIND,
                              DECISION_ATTESTATION_RECORD_KIND,
                              BINDING_ATTESTATION_RECORD_KIND,
                              EVIDENCE_ATTESTATION_RECORD_KIND,
                              PERSON_RECORD_KINDS,
                              SIGNED_EVIDENCE_KINDS,
                              attestation_policy_canonical,
                              DECISION_READING_GATE,
                              DECISION_READING_KEY,
                              SUBMISSION_JOB_ID_KEY,
                              RECORDED_EVENT_DIGESTS_KEY, RECORDED_EVENTS_KEY,
                              SOURCE_RECEIVED_AT_KEY, SOURCE_STATEMENTS_KEY,
                              declaration_fault,
                              gate_outcome_of,  # noqa: F401  (re-exported: its home before canonical_fields)
                              gate_record)
from cns.gate import subject_digest as cns_subject_digest
import readable_json
from startup_settings import check_profile, check_settings
import os as _os_for_anchor  # noqa: E402  (aliased below; see _head_anchor_path)
from twin_custody import (CustodyError, HEAD_ANCHOR_ENV, MAX_NESTING, SHIPPED_COLUMNS, binding_downgrade,
                          canonical_form, check_anchored_position, check_head_anchor,
                          nameless_row, read_head_anchor, outdated_signature, note_signet_key, signet_row_key,
                          unsigned_binding,
                          no_writer_leaves, too_deep, unsigned_decision, unsigned_evidence,
                          verify_gate_record, verify_subject_binding, write_head_anchor)
from .human_selection_v1 import HUMAN_SELECTIONS
from .floor_policy import (KNOWN_FLOORS, LEVEL_ENFORCED, LEVEL_REPORT, SOURCE_FLOOR, LEVELS as FLOOR_LEVELS,
                           enforced_since as floor_enforced_since)
from .ledger_locks import (HOW_TO_RESTORE, LOCKS, SCHEMA_OPEN, account_problems,
                           lock_problems)
from .lens_floor import UNSCREENED as LENS_FLOOR_UNSCREENED, lens_floor_findings
from .event_coverage import EventWalk
from .source_statement import (SOURCED, SourceWalk, check as check_sources, out_of_order, sources_of,
                               unaccounted, whole_case)
from .evidence_floor import UNEVIDENCED as EVIDENCE_FLOOR_UNEVIDENCED, evidence_floor_findings
from .strictness_floor import DOWNGRADED as STRICTNESS_FLOOR_DOWNGRADED, strictness_floor_findings
from .counted_rows import COUNTED, NOT_OURS, SIGNED_BY, UNCHECKED, UNKNOWN_KEY, RowJudge, whole_rows
from .signet_attestation import REQUIRED_IN_PRODUCTION, CutWalk, SignerUnavailable
from .authorized_by_attestation import (
    SIGNATURE_FIELD as _AUTHORIZED_BY_SIG_FIELD,
    STATUS_INVALID as _ATT_STATUS_INVALID,
    STATUS_RETIRED_KEY as _ATT_STATUS_RETIRED_KEY,
    STATUS_UNKNOWN_KEY as _ATT_STATUS_UNKNOWN_KEY,
    attestation_key,
    attestation_keyset,
    dev_override_set as _attestation_dev_override_set,
    ENV_DEV_OVERRIDE as _ATT_ENV_DEV_OVERRIDE,
    enforcement_required,
    SignetKey,
    sign_authorized_by,
    verify_authorized_by_signature,
    content_prehash as _content_prehash,
    key_fingerprint as _key_fingerprint,
    verify_shuffle_seed as _verify_shuffle_seed,
    STATUS_OK as _SEED_STATUS_OK,
    STATUS_RETIRED_KEY as _SEED_STATUS_RETIRED_KEY,
)
from dataclasses import dataclass
from pathlib import Path
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple
from psycopg2.pool import SimpleConnectionPool
import psycopg2.errors
import psycopg2.extras

_log = logging.getLogger(__name__)

_current_job_id: "contextvars.ContextVar[Optional[str]]" = contextvars.ContextVar(
    "ledger_job_id", default=None)


@contextlib.contextmanager
def recording_job(job_id: str):
    """While this is open, a decision this thread appends was made for `job_id`.

    Set around the harness call rather than passed through it: the harness's
    source is in every cassette's code hash, and the id changes nothing about
    what is decided."""
    token = _current_job_id.set(job_id)
    try:
        yield
    finally:
        _current_job_id.reset(token)


_current_statements: "contextvars.ContextVar[Optional[List[Any]]]" = contextvars.ContextVar(
    "ledger_source_statements", default=None)


@contextlib.contextmanager
def recording_statements(envelopes: Optional[List[Any]]):
    """While this is open, a decision this thread appends rests on a case whose
    sources signed `envelopes` (governance/source_statement.py). Set around the
    harness call for the reason recording_job is."""
    token = _current_statements.set(envelopes)
    try:
        yield
    finally:
        _current_statements.reset(token)


class SourceRefused(ValueError):
    """The case a decision was to rest on is not one its source signed, so
    nothing was written. Trying again changes nothing."""

    breaker_not_at_fault = True  # the database answered; circuit_breaker.py


#: Why a production ledger records no decision, and its worker does not start, before a person asked for signed cases.
SOURCE_FLOOR_IN_PRODUCTION = (
    "a production profile (FORTRESS_ENV=production) records only cases their source signed, and nobody has required "
    "that on this ledger yet. Register the source (scripts/evidence_source.py), then, as a person: "
    "scripts/record_floor_policy.py --floor source --level enforced --by <name>. DEPLOYMENT.md, \"Who may say what a "
    "case is\"")

#: How far a source's clock may run ahead of this one.
SOURCE_CLOCK_SKEW_MS = 300_000

#: Who a cassette binding names when its caller names no one: this program. The
#: harness could pass its own service name, but its source is in every
#: cassette's code hash, so that edit would need a new label for all of them.
BINDING_SERVICE = "sentinel_os:bind_cassette_version"

#: The same for SIGNED_EVIDENCE_KINDS: "sentinel_os:record_contract_deletion",
#: say. It names the program that wrote the row and says that no person was named.
EVIDENCE_SERVICE = "sentinel_os:record_"


readable_json.register()


def _arrived_at(row: Dict[str, Any]) -> datetime:
    """When a contract_ingest row says its data arrived. ValueError where that is
    no date, or one that has not come yet or is out of reach of date arithmetic."""
    stated = datetime.fromisoformat(str(row["data"].get("received_at")).replace("Z", "+00:00"))
    stated = stated if stated.tzinfo else stated.replace(tzinfo=timezone.utc)
    if not 1900 <= stated.year <= 9000 or stated > datetime.now(timezone.utc):
        raise ValueError(f"it says the data arrived at {stated.isoformat()}")
    return stated


#: The one way a governance decision may reach the ledger without the episode
#: it was judged from. Development machines and the test suite only: the
#: conservation boundary needs the episode, so without it the ledger cannot
#: verify anything. Same shape as ICEBERG_LEDGER_ATTESTATION_DEV_OVERRIDE.
ENV_CONSERVATION_DEV_OVERRIDE = "ICEBERG_LEDGER_CONSERVATION_DEV_OVERRIDE"
_CONSERVATION_TRUTHY = {"1", "true", "yes", "on"}
_conservation_override_warned = False


def _conservation_override_set() -> bool:
    return os.environ.get(ENV_CONSERVATION_DEV_OVERRIDE, "").strip().lower() in _CONSERVATION_TRUTHY


def conservation_boundary_waived() -> bool:
    """True only when the dev override is set. Warns once per process on stderr.

    Under ``FORTRESS_ENV=production`` the override is ignored, so the boundary
    is never waived there (the ledger also refuses to start with it set).
    """
    global _conservation_override_warned
    if os.environ.get("FORTRESS_ENV") == "production":
        return False
    if not _conservation_override_set():
        return False
    if not _conservation_override_warned:
        _conservation_override_warned = True
        import sys
        print(
            f"WARNING: {ENV_CONSERVATION_DEV_OVERRIDE} is set. A governance decision "
            f"that arrives without its episode is written with NO conservation "
            f"verification. Development machines only; never a production profile.",
            file=sys.stderr, flush=True)
    return True

# Forensic cassette handling (ledger item: cassette snapshots for audit)
try:
    from cassette_forensics import serialize_cassette_for_ledger, compute_cassette_hash, reconstruct_cassette_for_decision
except ImportError:
    # Fallback if cassette_forensics not yet available
    serialize_cassette_for_ledger = None
    compute_cassette_hash = None
    reconstruct_cassette_for_decision = None


@dataclass
class GovernanceDecisionRecord:
    """One structured, forensically complete governance decision.

    Every field a regulator would ask for rides in the record AND
    inside the SHA-256 chain: which policy governed (cassette_version +
    the full policy_parameters snapshot), what the system saw
    (input_data), what the governor reasoned (reasoning), and what came
    out (output, approvals AND rejections alike).

    applied_value mirrors previous_value with parameter_changed=False
    unless a parameter was actually written: this system records
    advisory decisions, and a fabricated "applied" number would be a
    forged fact in a tamper-evident ledger.

    NEW: cassette_snapshot and cassette_hash allow regulators to
    reconstruct the exact cassette that governed the decision. The
    snapshot is the full cassette config (schema, version, parameters);
    the hash cryptographically ties it to the decision in the chain.
    """

    action_type: str
    node: str
    cassette_version: str
    input_data: Dict[str, Any]
    policy_parameters: Dict[str, Any]
    reasoning: str
    output: Dict[str, Any]
    previous_value: float = 0.0
    applied_value: float = 0.0
    parameter_changed: bool = False
    cassette_snapshot: Optional[Dict[str, Any]] = None
    cassette_hash: Optional[str] = None
    # --- Phase 2 forensic fields (all optional; all hashed-when-present) ---
    # Item 3: hash of the cassette's DECISION CODE (not just its parameters).
    #   Two cassettes with identical params but different score_outcome()
    #   hash identically under cassette_hash alone; this closes that.
    cassette_code_hash: Optional[str] = None
    # Item 5: the model string the governor's API call actually resolved to
    #   (response.model), so "which model governed decision N" is in the chain.
    model_identity: Optional[str] = None
    # Item 7: the identity the writer NAMES as accountable for this decision
    #   -- an API-key NAME or service identity (e.g. "harness:production"),
    #   never a raw key and never PII.
    #   HONEST SCOPE: this is a claim, not a verified fact. Nothing here
    #   confirms the named party exists, holds the authority implied, or was
    #   involved at all -- the only check any write path applies is that the
    #   string is non-empty. When ICEBERG_LEDGER_ATTESTATION_KEY is
    #   configured, a companion authorized_by_sig column carries a keyed
    #   HMAC attesting that this string was written by a component holding
    #   the service signing key and has not changed since (see
    #   governance/authorized_by_attestation.py). That still does not
    #   establish that the named party authorized anything -- one shared key,
    #   any holder indistinguishable from any other, a leaked key forges it.
    authorized_by: Optional[str] = None
    # Item 6: for a supersession row, the current_hash of the row it
    #   supersedes -- proving the reviewer saw the actual decision. NULL on
    #   ordinary governance_decision rows.
    supersedes_hash: Optional[str] = None
    # Replacement link: the current_hash of an EARLIER governance_decision
    #   this new, independently-judged decision replaces -- e.g. a mortgage
    #   permanent modification's new-loan-number decision, which makes the
    #   original loan's outcome obligation moot (see cassettes.mortgage_
    #   cassette's module docstring and obligation_supersession.py). NOT the
    #   same concept as supersedes_hash (a human correcting an existing
    #   decision's own verdict) -- kept as its own field so the two can never
    #   be confused reading the ledger. NULL on every decision that isn't a
    #   declared replacement. Fail-closed: append_decision refuses a
    #   replaces_hash that does not name a real governance_decision row
    #   already on the chain.
    replaces_hash: Optional[str] = None
    # OutcomeV1: the maturation rule in force when this decision was made,
    #   as a declaration string ("loan_performance@24mo"). Knowable AT
    #   decision time, so it hashes in immediately and never changes -- the
    #   decision row is closed forever and must never be edited to point at
    #   an outcome that lands later. The obligation record points the other
    #   way instead, at this row's current_hash. NULL for domains whose
    #   outcomes are settled at decision time (an IVR call at hangup).
    outcome_obligation: Optional[str] = None
    # Item 8 (2026-07-31): real usage-derived cost of the Claude API call
    #   that produced this decision, if any -- see ai_cost_tracking.py and
    #   claude_governance_api.py's module docstring. A dict (model,
    #   input_tokens, output_tokens, cost_usd, unpriced_reason,
    #   pricing_source), same shape claude_governance_api already returns
    #   as `cost` on its decision dicts -- passed straight through, never
    #   recomputed here. None for a decision that never called the API.
    ai_cost: Optional[Dict[str, Any]] = None


# A decision write the ledger refused inside its own lock (see
# PostgreSQLLedger._decision_block). Each refusal leaves a chained note, so
# the chain shows that an attempt was made and what stopped it.
BLOCKED_ATTEMPT_ACTION = "decision_attempt_blocked"
BLOCKED_DUPLICATE = "duplicate_original"   # the episode already has its original decision
BLOCKED_REPLACED = "already_replaced"      # another decision already replaced that one

# The episode-uniqueness backstop indexes created at boot (see the schema
# setup). Partial: rows with no episode id never collide.
_EPISODE_UNIQUE_INDEXES = (
    ("idx_unique_original_decision",
     "CREATE UNIQUE INDEX IF NOT EXISTS idx_unique_original_decision "
     "ON ledger_entries ((input_data->>'episode_id')) "
     "WHERE record_kind = 'governance_decision' AND replaces_hash IS NULL;"),
    ("idx_unique_replaced_decision",
     "CREATE UNIQUE INDEX IF NOT EXISTS idx_unique_replaced_decision "
     "ON ledger_entries (replaces_hash) "
     "WHERE record_kind = 'governance_decision' AND replaces_hash IS NOT NULL;"),
)


@dataclass(frozen=True)
class DecisionBlocked:
    """What append_decision returns when it refused the write. Falsy, so a
    caller that tests the return value reads it as "not recorded". It is a
    return, not a raise, because a refused duplicate is a normal outcome of a
    race and must not count as a ledger failure against the circuit breaker."""
    reason: str
    episode_id: str
    existing_hash: Optional[str]
    note_hash: str

    def __bool__(self) -> bool:
        return False


class DecisionBlockedError(Exception):
    """Raised by the harness (not the ledger) when append_decision returned a
    DecisionBlocked, after the breaker has seen the call succeed."""

    def __init__(self, blocked: "DecisionBlocked"):
        self.blocked = blocked
        super().__init__(
            f"decision for episode {blocked.episode_id} refused: {blocked.reason}")


HOW_TO_PROVISION = ("run scripts/bootstrap_ledger.py once, with the owner login, somewhere "
                    "other than the writer (DEPLOYMENT.md, \"Provisioning the ledger database\")")


class LedgerAnchorError(RuntimeError):
    """The chain does not match its external head anchor, so the anchor was
    left as it is. Not a passing fault: a writer that sees it stops."""


ANCHOR_HOW_TO_GO_ON = (
    "Stop the writers, run scripts/verify_ledger.py, and put back the right anchor or the "
    "missing rows; if a person decides to go on as it is, "
    "scripts/accept_and_reseal_anchor.py records who and why (DEPLOYMENT.md)")


def jsonb_unfaithful(value: Any, path: str = "") -> Optional[str]:
    """Where `value` holds something PostgreSQL's jsonb will not hand back
    as it was given, or None when every part of it round-trips.

    The subject digest and the content hash are computed by the writer over
    input_data as Python holds it, and recomputed by the primary verifier
    and the twin over input_data as jsonb returns it. Two kinds of value do
    not survive that trip, both measured against PostgreSQL 16 with the CNS
    digest vectors (Tests/test_cns_decision_contract.py, Step 2):

      * a float of magnitude 1e16 or more. Python writes it with an exponent
        (`1e+16`), jsonb stores it as numeric and returns the integer
        `10000000000000000`, so the CNS rendering changes from a float to an
        integer and both checks report an honest row as tampered;
      * text holding U+0000, in a key or a value. jsonb refuses it, so the
        insert fails after the decision has already passed every gate.

    A key that is not a str is refused as well. jsonb hands every key back as
    text, and text does not sort as numbers do ({2, 10} returns as {"10",
    "2"}), so the content hash, taken over sorted keys, would not recompute.

    Two more are refused by PostgreSQL itself, and are named here so the
    refusal comes before the row rather than as a driver error at insert:
    NaN and the infinities (Python writes `NaN`, which is not JSON), and
    text holding a lone surrogate (not encodable as UTF-8).

    -0.0 is not listed: jsonb returns it as 0, which CNS encodes the same
    way, so the digest survives. The JSON text does not (`-0.0` against
    `0`), which is why the writer stores it as 0.0; see jsonb_stored_form.

    Returned as a path (`["balance"]`, `[2]`) naming the first offender.
    """
    if isinstance(value, float):
        if not math.isfinite(value) or abs(value) >= 1e16:
            return path or "[]"
        return None
    if isinstance(value, str):
        return (path or "[]") if _jsonb_refuses_text(value) else None
    if isinstance(value, dict):
        for key, item in value.items():
            here = f"{path}[{key!r}]"
            if not isinstance(key, str) or _jsonb_refuses_text(key):
                return here
            found = jsonb_unfaithful(item, here)
            if found:
                return found
        return None
    if isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            found = jsonb_unfaithful(item, f"{path}[{index}]")
            if found:
                return found
    return None


def _jsonb_refuses_text(text: str) -> bool:
    """True when PostgreSQL will not store `text`: it holds U+0000, or a
    lone surrogate that has no UTF-8 encoding."""
    return "\x00" in text or any("\ud800" <= ch <= "\udfff" for ch in text)


def _without_negative_zero(value: Any) -> Any:
    if isinstance(value, float):
        return 0.0 if value == 0.0 else value
    if isinstance(value, dict):
        return {key: _without_negative_zero(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_without_negative_zero(item) for item in value]
    return value


def jsonb_stored_form(value: Any, field: str, what: str = "Governance decision") -> Any:
    """`value` exactly as jsonb will hand it back, for a mapping that is
    hashed by the writer and re-read by the primary verifier and the twin.

    A value jsonb would change or refuse (see jsonb_unfaithful) raises
    ValueError naming `field` and the path, before any row is written. The
    one change made rather than refused is -0.0, stored as 0.0: the two are
    equal as numbers and identical under the CNS encoding, and jsonb drops
    the sign anyway, so storing 0.0 makes the hashed text the stored text.
    Every other value is returned as given (a fresh copy, so the caller's
    mapping is never modified).
    """
    if too_deep(value):
        raise ValueError(f"{what} rejected: {field} is nested more than {MAX_NESTING} deep")
    unfaithful = jsonb_unfaithful(value)
    if unfaithful:
        raise ValueError(
            f"{what} rejected: {field}{unfaithful} would not be "
            "stored as given (jsonb rewrites a float of magnitude 1e16 or "
            "more as an integer, returns every label as text, and refuses NaN, "
            "the infinities and text holding U+0000 or a lone surrogate), so "
            "the hash taken over it would not survive storage; send a value "
            "as text or as an integer, and a label as text")
    return _without_negative_zero(value)


#: What verify_chain reads of each row, in the order it takes them apart.
_VERIFIED_COLUMNS = (
    "id", "record_kind", "previous_hash", "current_hash", "action_type", "node", "previous_value",
    "applied_value", "reason", "data", "cassette_version", "input_data", "policy_parameters",
    "decision_output", "cassette_hash", "cassette_code_hash", "model_identity", "authorized_by",
    "supersedes_id", "supersedes_hash", "outcome_obligation", "replaces_hash", "ai_cost",
    "shadow_run_hash", "decision_hash", "authorized_by_sig", "subject_digest", "shuffle_seed")

def _stored(value: Any, field: str, what: str) -> Any:
    """jsonb_stored_form for a body a caller may have built from Python values:
    tuples become lists and a date its text first, as they would on the way in."""
    return jsonb_stored_form(json.loads(json.dumps(value, sort_keys=True, default=str)), field, what)


def _fields(body: Any) -> Dict[str, Any]:
    """A row's body as named fields. Anybody who may insert can leave another
    shape there, and no reader may stop at one."""
    return body if isinstance(body, dict) else {}


def _stored_number(value: Any) -> Optional[float]:
    """A number as the FLOAT columns previous_value and applied_value hand it
    back: 300000 as 300000.0, and -0.0 as 0.0. The row's hash covers its text."""
    return None if value is None else float(value) + 0.0


BAR_PINNED_KEYS_ENV = "ICEBERG_BAR_PINNED_KEYS"

# How long a start waits for other starts and appends to finish before it says so and stops.
BOOT_LOCK_WAIT_S = 60.0

# Said on every connection, because the runtime account may change its own defaults. At another isolation level the
# database takes no row, and with fewer digits an honest number reads back as another.
SESSION_OPTIONS = r"-c default_transaction_isolation=read\ committed -c extra_float_digits=1"


def bar_pinned_keys(counterparty: str) -> Dict[str, Any]:
    """The signer and twin public keys, the genesis reviewer roster and the
    watched lens pinned for `counterparty`'s bar chain, from
    ICEBERG_BAR_PINNED_KEYS: JSON mapping each counterparty to {"signer":
    <base64 key>, "witness": <base64 key>, "roster": {<reviewer>: <base64
    key>, ...}, "lens": <lens identity of the counterparty>}. Read when an
    entry is recorded. There is no default: unset, unreadable, or without
    both keys, a roster and a lens for this counterparty, it raises and
    nothing is recorded."""
    raw = os.environ.get(BAR_PINNED_KEYS_ENV, "")
    try:
        pinned = json.loads(raw) if raw.strip() else {}
    except ValueError:
        raise ValueError(f"record_bar_entry: {BAR_PINNED_KEYS_ENV} is not JSON") from None
    keys = pinned.get(counterparty) if isinstance(pinned, dict) else None
    if (not isinstance(keys, dict)
            or not all(isinstance(keys.get(k), str) and keys[k].strip() for k in ("signer", "witness"))):
        raise ValueError(f"record_bar_entry: no signer and twin keys are pinned for "
                         f"{counterparty!r} in {BAR_PINNED_KEYS_ENV}; nothing recorded")
    from bar_proofs import identity_counterparty, roster_problem
    if roster_problem(keys.get("roster")):
        raise ValueError(f"record_bar_entry: no genesis roster is pinned for {counterparty!r} "
                         f"in {BAR_PINNED_KEYS_ENV}; nothing recorded")
    if identity_counterparty(keys.get("lens")) != counterparty:
        raise ValueError(f"record_bar_entry: no watched lens is pinned for {counterparty!r} "
                         f"in {BAR_PINNED_KEYS_ENV}; nothing recorded")
    return {"signer": keys["signer"].strip(), "witness": keys["witness"].strip(),
            "roster": dict(keys["roster"]), "lens": keys["lens"]}


class UnvouchedRowError(ValueError):
    """A row an answer depends on is not one this ledger can say it wrote."""

    breaker_not_at_fault = True  # the database answered; circuit_breaker.py


class PostgreSQLLedger:
    """Production ledger backed by PostgreSQL"""

    # Trigger names ledger_immutability.sql installs. Verified present
    # after applying the file so a missing or failed apply halts
    # construction instead of silently leaving the ledger mutable.
    _REQUIRED_IMMUTABILITY_TRIGGERS = tuple(LOCKS)

    # A writer needs no owner login: provisioning is scripts/bootstrap_ledger.py's.
    # Giving one (user=, password=) provisions in this process first, which a
    # production profile refuses. There is no default password and no fallback.
    def __init__(self, host: str = "localhost", port: int = 5432,
                 dbname: str = "iceberg", user: str = "iceberg",
                 password: Optional[str] = None, min_connections: int = 1, max_connections: int = 10,
                 connect_timeout_s: Optional[float] = None,
                 statement_timeout_s: Optional[float] = None,
                 runtime_user: str = None, runtime_password: str = None,
                 append_policy_marker: bool = True, read_only: bool = False,
                 defer_anchor_check: bool = False):
        """Initialize connection pool.

        `user`/`password` are an owner login, and leaving `password` out is
        the normal case: the ledger then opens with the runtime account only,
        proves the database was provisioned for this version, and refuses to
        start when it was not. With an owner login it provisions first, in
        this process (`provision`), for tests and development. With
        FORTRESS_ENV=production an owner login is refused: run
        scripts/bootstrap_ledger.py instead. A `user` that is the runtime
        account is not an owner login, whatever its password.

        `runtime_user`/`runtime_password` (or the ICEBERG_LEDGER_RUNTIME_USER /
        ICEBERG_LEDGER_RUNTIME_PASSWORD env vars) are what every append/read
        after startup actually connects as. This should be a restricted role
        (see ledger_immutability.sql's `ledger_reader`: SELECT + INSERT only,
        no UPDATE/DELETE/DDL) so the app itself cannot tamper with or drop the
        immutability triggers even if compromised or misused. Required: there
        is no privileged fallback if unset (see the RuntimeError below), and
        a resolved identity that turns out to be the table owner or a
        superuser is rejected too (see _verify_runtime_user_is_not_privileged).

        `append_policy_marker` (default True, unchanged behaviour) lets a
        read-only caller such as scripts/verify_ledger.py open the ledger
        without the boot-time attestation_policy marker append, so an audit
        run never adds a row to the chain it is checking.

        `read_only` (default False, unchanged behaviour) lets that same audit
        caller open a ledger on a server that refuses writes, such as a hot
        standby. A writer never sets this. An audit opener
        also does not refuse a ledger whose locks are off or altered: it is the
        tool that reports it (verify_chain, UNLOCKED), and it repairs nothing.
        Its own session is read-only, so it can add nothing to such a ledger.

        `defer_anchor_check` (default False) skips only the start-up comparison
        with the head anchor, for scripts/accept_and_reseal_anchor.py. Every
        ordinary append still makes it.
        """
        self._append_policy_marker = append_policy_marker
        self._read_only = read_only
        self._defer_anchor_check = defer_anchor_check
        runtime_user = runtime_user or os.getenv("ICEBERG_LEDGER_RUNTIME_USER")
        runtime_password = runtime_password or os.getenv("ICEBERG_LEDGER_RUNTIME_PASSWORD")
        if not runtime_user:
            raise RuntimeError(
                "ICEBERG_LEDGER_RUNTIME_USER is not set. The ledger refuses to "
                "start without an explicitly declared runtime identity -- there "
                "is no privileged fallback. Set ICEBERG_LEDGER_RUNTIME_USER / "
                "ICEBERG_LEDGER_RUNTIME_PASSWORD to a restricted role (e.g. the "
                "ledger_reader role created by ledger_immutability.sql: SELECT + "
                "INSERT only, no UPDATE/DELETE/DDL) so the app connection itself "
                "cannot UPDATE/DELETE/DROP TRIGGER even if compromised or misused."
            )

        check_profile() if read_only else check_settings()

        # Attestation enforcement is opt-in and OFF by default (D3). But if
        # it has been turned ON, a signing key MUST be configured -- there is
        # no default or fallback key (D4). A signing system with a publicly
        # known key provides no security while appearing to, so refuse to
        # start rather than proceed with enforcement that cannot be honoured.
        # A read-only process that holds SIGNET's registry needs no key: it
        # signs nothing, and the registry is all it takes to check.
        if (enforcement_required() and attestation_key() is None
                and not (read_only and attestation_keyset().signet)):
            if os.getenv("FORTRESS_ENV") == "production":
                raise RuntimeError(REQUIRED_IN_PRODUCTION)
            raise RuntimeError(
                "authorized_by attestation is enforced by default "
                "(ICEBERG_LEDGER_ATTESTATION_DEV_OVERRIDE is the only opt-out) but "
                "ICEBERG_LEDGER_ATTESTATION_KEY is not. The ledger refuses to "
                "start: authorized_by attestation enforcement requires a real "
                "service signing key supplied by the environment. There is no "
                "default key and no fallback -- see "
                "governance/authorized_by_attestation.py."
            )
        # FORTRESS_ENV=production is the repo's production switch (sage_k,
        # GsaUniversalAdapter and api_key_auth use it the same way). Without
        # a head anchor, verify_chain reports an emptied ledger as OK, so a
        # production ledger refuses to start without one, before it opens a
        # database connection. Outside production nothing changes.
        if os.getenv("FORTRESS_ENV") == "production" and not self._head_anchor_path():
            raise RuntimeError(
                f"Security Exception: a production profile (FORTRESS_ENV=production) "
                f"requires {HEAD_ANCHOR_ENV}. Without a head anchor an emptied ledger "
                f"verifies OK. Set it to a writable path outside the database. "
                f"Refusing to start."
            )
        # The two developer-only overrides switch off the conservation boundary
        # and row signing. A production profile never accepts either, so a
        # leftover variable in a deployment fails here, by name, not silently.
        if os.getenv("FORTRESS_ENV") == "production":
            _set = [name for name, is_set in (
                (ENV_CONSERVATION_DEV_OVERRIDE, _conservation_override_set()),
                (_ATT_ENV_DEV_OVERRIDE, _attestation_dev_override_set()),
            ) if is_set]
            if _set:
                raise RuntimeError(
                    f"Security Exception: a production profile (FORTRESS_ENV=production) "
                    f"does not accept the developer-only override(s) {', '.join(_set)}. "
                    f"Unset them. Refusing to start."
                )
        owner_login = bool(password) and user != runtime_user
        if password and not owner_login:
            runtime_password = runtime_password or password
        # A production writer neither uses the owner login nor holds it. The
        # variable is refused even unused: whoever takes this process over
        # reads its environment.
        if os.getenv("FORTRESS_ENV") == "production":
            _held = "" if read_only else " and ".join(
                name for name in ("POSTGRES_PASSWORD", "PGPASSWORD")
                if os.getenv(name) and os.getenv(name) != runtime_password)
            if owner_login or _held:
                raise RuntimeError(
                    "Security Exception: a production profile (FORTRESS_ENV=production) "
                    "does not accept the database owner login in a process that opens "
                    "the ledger" + ("" if owner_login else f" ({_held} is set)")
                    + f". Remove it and {HOW_TO_PROVISION}. Refusing to start."
                )
        # A production writer holds no key, so it cannot sign without SIGNET's
        # own log showing it. A reader may still hold an old shared key, to
        # check a ledger that was signed with one.
        if (os.getenv("FORTRESS_ENV") == "production" and not read_only
                and not isinstance(attestation_key(), SignetKey)):
            raise RuntimeError(REQUIRED_IN_PRODUCTION)
        # Build the verification key set once at startup so a broken
        # ATTESTATION_KEYS_PREVIOUS / _RETIRED file (set but unreadable) fails
        # here, not silently on the first verify_chain. No-op when nothing is
        # configured (the default): the set is simply empty.
        attestation_keyset()

        if owner_login:
            self._provision(host, port, dbname, user, password,
                            runtime_user, runtime_password)

        # Opt-in time limits for the ONGOING connection (not the one-off
        # schema connection above, and not audit scans like verify_chain
        # run from scripts, which leave both None). A hung Postgres must
        # fail a call in seconds, not hold a worker forever.
        _limits: Dict[str, Any] = {}
        if connect_timeout_s:
            _limits["connect_timeout"] = max(1, int(round(connect_timeout_s)))
        _options = [SESSION_OPTIONS]
        if statement_timeout_s:
            _options.append(f"-c statement_timeout={int(statement_timeout_s * 1000)}")
        if read_only:
            _options.append("-c default_transaction_read_only=on")
        _limits["options"] = " ".join(_options)
        # Start-up checks run as the runtime account too, on one connection of
        # its own: without the query limit, so a boot may wait its turn, but
        # not for ever. Any session of the runtime account can hold the append
        # lock, and a start that hangs says nothing to anybody.
        self._open_as_runtime(host, port, dbname, runtime_user, runtime_password,
                              options=f"-c lock_timeout={int(BOOT_LOCK_WAIT_S * 1000)}",
                              **{k: v for k, v in _limits.items() if k == "connect_timeout"})
        try:
            self._start_as_runtime(runtime_user, dbname, provisioned_here=owner_login)
        except psycopg2.errors.LockNotAvailable as exc:
            raise RuntimeError(
                f"Another session has held a lock this start needs for {BOOT_LOCK_WAIT_S:g} seconds, so "
                f"every append waits for it too. Refusing to start. {self._lock_holders()} A new "
                f"password does not end a session that is open: as the owner, look at it in "
                f"pg_stat_activity and end it with pg_terminate_backend.") from exc
        finally:
            self.pool.closeall()

        self.pool = SimpleConnectionPool(
            min_connections, max_connections,
            host=host, port=port, database=dbname,
            user=runtime_user, password=runtime_password,
            **_limits
        )

    # ---- the privileged setup: never reached without an owner login ----

    @classmethod
    def provision(cls, *, host: str, port: int, dbname: str, user: str, password: str,
                  runtime_user: str, runtime_password: str) -> None:
        """Set a ledger database up for the runtime account, as its owner, and
        end: schema, append-only triggers, grants and the account's password.

        Safe to run again: what is in place is left alone, and a trigger that
        is there but altered is refused, not repaired. It appends no row,
        signs nothing and touches no head anchor. scripts/bootstrap_ledger.py
        is the command; no writer calls this.
        """
        check_profile()
        missing = [name for name, value in (
            ("the owner account", user), ("the owner password", password),
            ("the runtime account", runtime_user),
            ("the runtime password", runtime_password)) if not value]
        if missing:
            raise RuntimeError(f"Provisioning needs {', '.join(missing)}. There is no default.")
        if user == runtime_user:
            raise RuntimeError(
                f"Provisioning refused: the runtime account '{runtime_user}' is the owner "
                f"account. The writer would hold every right this step exists to keep from it.")
        if password == runtime_password:
            raise RuntimeError(
                "Provisioning refused: the runtime password is the owner password. The "
                "writer would hold the owner login under another name.")
        ledger = cls.__new__(cls)
        ledger._read_only = False
        ledger._provision(host, port, dbname, user, password, runtime_user, runtime_password)
        ledger._open_as_runtime(host, port, dbname, runtime_user, runtime_password)
        try:
            ledger._prove_ready(runtime_user, dbname)
        finally:
            ledger.pool.closeall()

    def _provision(self, host, port, dbname, user, password, runtime_user, runtime_password):
        self.pool = SimpleConnectionPool(
            1, 1, host=host, port=port, database=dbname,
            user=user, password=password)
        try:
            if self._read_only and self._server_refuses_writes():
                return  # a standby carries what was done on the primary
            self._close_schema_to_the_runtime_account(runtime_user, dbname)
            self._initialize_schema()
            self._apply_immutability_and_verify()
            # Again, now that the account and the table surely exist: no
            # password for an account that holds more than it should.
            self._refuse_a_privileged_runtime_account(runtime_user, dbname)
            if runtime_password:
                self._provision_runtime_password(runtime_user, runtime_password)
        finally:
            self.pool.closeall()

    def _refuse_a_privileged_runtime_account(self, runtime_user: str, dbname: str) -> None:
        conn = self.pool.getconn()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (runtime_user,))
            problems = account_problems(cursor, runtime_user) if cursor.fetchone() else []
            if problems:
                self._refuse_privileged(runtime_user, dbname, problems)
        finally:
            conn.rollback()
            self.pool.putconn(conn)

    def _close_schema_to_the_runtime_account(self, runtime_user: str, dbname: str) -> None:
        """Before the owner runs anything else here: nobody but the owner may
        create objects in the ledger's schema, and the runtime account is
        unprivileged and owns nothing.

        An operator or function planted in `public` runs with the rights of
        whoever next queries the ledger (CVE-2018-1058), so a runtime account
        that could create one could become the owner. PostgreSQL 14 and older
        let every account create there, and an upgraded database keeps that.
        This step resolves names in pg_catalog only, so nothing planted
        earlier can run in it.
        """
        conn = self.pool.getconn()
        try:
            cursor = conn.cursor()
            cursor.execute("SET LOCAL search_path = pg_catalog")
            cursor.execute("SELECT pg_advisory_xact_lock(hashtext('ledger_schema_init'))")
            cursor.execute("""
                SELECT 1 FROM pg_namespace n,
                     aclexplode(COALESCE(n.nspacl, acldefault('n', n.nspowner))) a
                WHERE n.nspname = 'public' AND a.grantee = 0 AND a.privilege_type = 'CREATE'
            """)
            if cursor.fetchone():
                cursor.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
                conn.commit()  # stays closed even when what follows refuses
                cursor.execute("SET LOCAL search_path = pg_catalog")
            cursor.execute("""
                SELECT (SELECT COUNT(*) FROM pg_shdepend d
                        WHERE d.refclassid = 'pg_authid'::regclass AND d.refobjid = r.oid
                          AND d.deptype = 'o' AND d.dbid =
                              (SELECT oid FROM pg_database WHERE datname = current_database()))
                FROM pg_roles r WHERE r.rolname = %s
            """, (runtime_user,))
            owned = cursor.fetchone()
            if owned:
                problems = account_problems(cursor, runtime_user)
                if not problems and owned[0]:
                    problems = [f"the owner of {owned[0]} object(s) in this database, which "
                                f"run or answer with the rights of whoever uses them"]
                if problems:
                    self._refuse_privileged(runtime_user, dbname, problems)
            conn.commit()
        finally:
            self.pool.putconn(conn)  # rolls back what was not committed

    # ---- start-up, as the runtime account ----

    def _open_as_runtime(self, host, port, dbname, runtime_user, runtime_password, options="", **limits):
        try:
            self.pool = SimpleConnectionPool(
                1, 1, host=host, port=port, database=dbname, options=f"{SESSION_OPTIONS} {options}",
                user=runtime_user, password=runtime_password, **limits)
        except psycopg2.OperationalError as exc:
            raise RuntimeError(
                f"Cannot connect to the ledger as the runtime account "
                f"'{runtime_user}': {str(exc).strip()}. If the account or its password "
                f"was never set up on this server, {HOW_TO_PROVISION}.") from exc

    def _prove_ready(self, runtime_user: str, dbname: str) -> bool:
        """Raise unless the runtime account is unprivileged and the database
        holds everything this version needs. Reads catalogs and changes
        nothing. False only for an audit opener, on a ledger whose locks are
        not proven or a server that refuses writes: verify_chain reports it."""
        self._verify_runtime_user_is_not_privileged(runtime_user, dbname)
        refuses_writes = self._server_refuses_writes()
        if refuses_writes and not self._read_only:
            raise RuntimeError(
                f"The database '{dbname}' accepts no writes from '{runtime_user}' (a standby, "
                f"or a read-only setting). Refusing to start a writer on it.")
        conn = self.pool.getconn()
        try:
            cursor = conn.cursor()
            gaps = self._provisioning_gaps(cursor)
            if gaps:
                raise RuntimeError(
                    f"The ledger database '{dbname}' is not ready for the runtime account "
                    f"'{runtime_user}': {'; '.join(gaps)}. Refusing to start: this process "
                    f"holds no right to fix it. Stop the writers and {HOW_TO_PROVISION}.")
            problems = lock_problems(cursor)
        finally:
            conn.rollback()  # read-only; release the snapshot
            self.pool.putconn(conn)
        if problems and not self._read_only:
            raise RuntimeError(
                f"Ledger immutability not proven: {'; '.join(problems)}. The "
                f"ledger may be mutable. Refusing to start. {HOW_TO_RESTORE}.")
        return not (problems or refuses_writes)

    def _start_as_runtime(self, runtime_user: str, dbname: str, provisioned_here: bool) -> None:
        """Prove the database is ready, compare the head anchor, append the
        attestation marker."""
        if not self._prove_ready(runtime_user, dbname):
            return
        if not provisioned_here:  # provisioning has just said so itself
            self._warn_of_missing_episode_indexes()
        # The head anchor's location is proven writable now, not on the
        # first append: a ledger that cannot anchor its head does not start.
        self._check_head_anchor_path()
        if self._read_only:
            return  # a mismatch is verify_chain's to report (TRUNCATED)
        # One boot at a time from the comparison to the marker's seal: a
        # second boot must not see the first one's row before its anchor.
        # A session lock on the boot connection (this pool holds one).
        self._boot_anchor_lock("pg_advisory_lock")
        try:
            # accept_and_reseal_anchor could never be reached if it stopped here.
            if not self._defer_anchor_check:
                self._check_anchor_agrees()
            # The attestation_policy marker belongs after these checks and
            # nowhere earlier: a marker on a ledger that cannot prove its own
            # immutability would promise something the ledger cannot keep, and
            # the marker is itself an append that anchors the head.
            self._ensure_attestation_policy_marker()
        finally:
            self._boot_anchor_lock("pg_advisory_unlock")

    def _provisioning_gaps(self, cursor) -> List[str]:
        """What this version needs from the database and does not find."""
        cursor.execute("SELECT to_regclass('public.ledger_entries') IS NULL")
        if cursor.fetchone()[0]:
            return ["there is no ledger_entries table"]
        # INSERT is asked of every column but id and timestamp, which no writer may choose.
        cursor.execute("""
            SELECT 'SELECT' WHERE NOT has_table_privilege('public.ledger_entries', 'SELECT')
            UNION ALL
            SELECT 'INSERT' WHERE NOT %s AND EXISTS (
                SELECT 1 FROM pg_attribute WHERE attrelid = 'public.ledger_entries'::regclass
                   AND attnum > 0 AND NOT attisdropped AND attname NOT IN ('id', 'timestamp')
                   AND NOT has_column_privilege(attrelid, attnum, 'INSERT'))
        """, (self._read_only,))
        gaps = [f"it may not {row[0]} on ledger_entries (an account other than "
                f"ledger_reader needs GRANT ledger_reader TO it first)"
                for row in cursor.fetchall()]
        if gaps:
            return gaps  # the catalog views below hide what it may not read
        cursor.execute("SELECT row_security_active('public.ledger_entries')")
        if cursor.fetchone()[0]:
            gaps.append("row level security is on, which can hide rows from it")
        absent = sorted(set(SHIPPED_COLUMNS) - self._table_columns(cursor))
        if absent:
            gaps.append(f"ledger_entries has no column {', '.join(absent)}")
        if self._read_only:
            return gaps  # the rest is what a writer needs
        cursor.execute("""
            SELECT has_sequence_privilege(
                       pg_get_serial_sequence('public.ledger_entries', 'id'), 'USAGE'),
                   EXISTS (SELECT 1 FROM pg_attribute
                           WHERE attrelid = 'public.ledger_entries'::regclass
                             AND attname = 'id' AND (atthasdef OR attidentity <> ''))
        """)
        usable, numbered = cursor.fetchone()
        cursor.execute("SELECT has_column_privilege('public.ledger_entries', 'id', 'INSERT') "
                       "OR has_column_privilege('public.ledger_entries', 'timestamp', 'INSERT')")
        if cursor.fetchone()[0]:
            gaps.append("it may choose the number of a row or its time, so it could add one in "
                        "front of rows already there, or one no program can read (provisioning takes that from ledger_reader; take "
                        "INSERT on the whole table from any other account that was given it)")
        if not usable:
            gaps.append("it may not use the sequence that numbers the rows")
        if not numbered:
            gaps.append("column id has lost its default, so a new row gets no number")
        cursor.execute("""
            SELECT column_name FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = 'ledger_entries'
              AND ((column_name = 'authorized_by_sig' AND character_maximum_length < %s)
                OR (column_name = 'timestamp' AND data_type = 'timestamp without time zone'))
        """, (160 if isinstance(attestation_key(), SignetKey) else 96,))
        gaps += [f"column {row[0]} still has an older type" for row in cursor.fetchall()]
        cursor.execute("""
            SELECT 1 FROM pg_index
            WHERE indrelid = 'public.ledger_entries'::regclass AND indisunique AND indisvalid
              AND indexrelid = to_regclass('public.idx_unique_observed_event_id')
        """)
        if cursor.fetchone() is None:
            gaps.append("the index that keeps an observed event from being recorded twice is absent")
        return gaps

    def _warn_of_missing_episode_indexes(self) -> None:
        conn = self.pool.getconn()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT indexname FROM pg_indexes WHERE schemaname = 'public' "
                           "AND tablename = 'ledger_entries'")
            present = {row[0] for row in cursor.fetchall()}
        finally:
            conn.rollback()
            self.pool.putconn(conn)
        absent = [name for name, _ in _EPISODE_UNIQUE_INDEXES if name not in present]
        if absent:
            import sys
            print(f"WARNING: {', '.join(absent)} is absent from ledger_entries. Duplicate "
                  f"decisions are still refused under the ledger lock. "
                  f"scripts/bootstrap_ledger.py creates it, unless the ledger already holds "
                  f"duplicates; find_episode_duplicates() lists them.",
                  file=sys.stderr, flush=True)

    def _server_refuses_writes(self) -> bool:
        """True when this session's transactions are read-only (a hot standby, or
        a database set read-only). Used only by the read_only audit path."""
        conn = self.pool.getconn()
        try:
            cursor = conn.cursor()
            cursor.execute("SHOW transaction_read_only")
            return cursor.fetchone()[0] == "on"
        finally:
            conn.rollback()
            self.pool.putconn(conn)

    def _provision_runtime_password(self, runtime_user: str, runtime_password: str):
        """Set the runtime role's password on the owner connection, as part of
        provisioning, so no separate set_ledger_reader_password.py step is
        needed (that script still exists for a rotation on its own).
        Idempotent: resets the role's password to the value given.

        Only ever touches the resolved runtime_user's own password --
        never any other role. Uses sql.Identifier for the role name (it
        can't be parameterized as a literal in DDL) and a parameterized
        literal for the password itself, mirroring set_ledger_reader_password.py.

        Advisory-locked (same pattern as bind_cassette_version's own
        pg_advisory_xact_lock, keyed here per runtime_user rather than
        globally): ALTER ROLE modifies the shared pg_authid catalog, and
        concurrent ALTER ROLE statements on the SAME role from different
        sessions can raise Postgres's own "tuple concurrently updated" --
        confirmed live, not theoretical: 9 of 10 threads each
        constructing their own PostgreSQLLedger simultaneously (this
        method running once per construction) failed with exactly that
        error before this lock was added. The lock is transaction-scoped
        (released at the commit/rollback below), so it only serializes
        the brief ALTER ROLE window, not the whole harness construction.
        """
        from psycopg2 import sql
        conn = self.pool.getconn()
        try:
            cursor = conn.cursor()
            try:
                for attempt in range(5):
                    cursor.execute(
                        "SELECT pg_advisory_xact_lock(hashtext('ledger_runtime_password_' || %s));",
                        (runtime_user,)
                    )
                    try:
                        cursor.execute(
                            sql.SQL("ALTER ROLE {} WITH PASSWORD %s;").format(
                                sql.Identifier(runtime_user)
                            ),
                            (runtime_password,)
                        )
                        conn.commit()
                        break
                    except psycopg2.InternalError as exc:
                        # The lock is this database's own; the account is the
                        # server's. Another database's bootstrap got in between.
                        if attempt == 4 or "concurrently updated" not in str(exc):
                            raise
                        conn.rollback()
                        time.sleep(0.1 * (attempt + 1))
            except Exception as e:
                conn.rollback()
                raise RuntimeError(
                    f"Could not set the password for runtime role "
                    f"'{runtime_user}': {e}. If this role doesn't exist yet, "
                    f"it should have been created by ledger_immutability.sql "
                    f"(only true for the default 'ledger_reader' role -- a "
                    f"custom ICEBERG_LEDGER_RUNTIME_USER value must be "
                    f"created manually first)."
                ) from e
        finally:
            self.pool.putconn(conn)

    def _verify_runtime_user_is_not_privileged(self, runtime_user: str, dbname: str):
        """Hard floor: refuse to run if the *resolved* runtime identity turns
        out to hold more than read and add on ledger_entries (superuser, owner,
        a member of either, CREATEROLE, or any edit right: see
        ledger_locks.account_problems), even when
        ICEBERG_LEDGER_RUNTIME_USER was set explicitly. A privileged runtime
        connection can UPDATE/DELETE ledger rows or DROP the immutability
        triggers outright, defeating connection-level defense-in-depth no
        matter how carefully the env var was configured. This check runs on
        every startup, not just when the var is unset, because a
        misconfigured-but-present value is exactly the silent-privilege case
        this fix exists to close.
        """
        conn = self.pool.getconn()
        try:
            problems = account_problems(conn.cursor())
            conn.rollback()  # read-only; release the snapshot
            if self._read_only:
                # An audit still runs on a schema left open to everyone:
                # verify_chain reports it as UNLOCKED, beside what else it finds.
                problems = [p for p in problems if not p.endswith(SCHEMA_OPEN)]
            if problems:
                self._refuse_privileged(runtime_user, dbname, problems)
        finally:
            self.pool.putconn(conn)

    @staticmethod
    def _refuse_privileged(runtime_user: str, dbname: str, problems: List[str]) -> None:
        raise RuntimeError(
            f"ICEBERG_LEDGER_RUNTIME_USER='{runtime_user}' resolves to "
            f"{'; '.join(problems)} "
            f"on database '{dbname}'. Refusing to start: the runtime ledger "
            "connection must be a restricted, non-owner role (e.g. "
            "ledger_reader: SELECT + INSERT only) so the app cannot rewrite "
            "or wipe the ledger, or drop its immutability triggers, even if "
            "the app itself is compromised or misused. Revoke each right "
            "named above, or use a role that has none of them."
        )

    def _append_only_problems(self, cursor) -> List[str]:
        """What the connected runtime session can prove wrong about the locks
        and about its own account (ledger_locks). For verify_chain."""
        return (lock_problems(cursor)
                + [f"the runtime account is {p}" for p in account_problems(cursor)])
    
    def _table_columns(self, cursor) -> set:
        """Column names currently on ledger_entries. A plain
        information_schema query -- reads the system catalogs, takes only
        an AccessShareLock, never queues behind concurrent readers the way
        ALTER TABLE's ACCESS EXCLUSIVE lock does. Used to skip each
        migration block below when the schema is already current, so a
        normal boot against an up-to-date ledger never takes that
        exclusive lock at all.
        """
        cursor.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = 'ledger_entries';"
        )
        return {row[0] for row in cursor.fetchall()}

    def _initialize_schema(self):
        """Create ledger table if not exists"""
        
        conn = self.pool.getconn()
        try:
            cursor = conn.cursor()
            # Serialize concurrent boots. CREATE TABLE IF NOT EXISTS is not
            # safe against itself: two sessions on an empty database can both
            # pass the existence check, then collide on the catalog's unique
            # index (pg_type_typname_nsp_index). The loser raised
            # UniqueViolation out of this constructor and its worker never
            # started (found by test_multi_worker_breakers.py in CI, #128).
            # Transaction-scoped: released at the commit below, and it takes
            # no table lock, so a boot against a current schema still never
            # queues behind a lingering reader (see test_ledger_boot_lock.py).
            cursor.execute("SELECT pg_advisory_xact_lock(hashtext('ledger_schema_init'));")
            cursor.execute("""
                CREATE TABLE IF NOT EXISTS ledger_entries (
                    id BIGSERIAL PRIMARY KEY,
                    timestamp TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
                    action_type VARCHAR(50),
                    node VARCHAR(100),
                    previous_value FLOAT,
                    applied_value FLOAT,
                    reason TEXT,
                    previous_hash VARCHAR(64),
                    current_hash VARCHAR(64),
                    data JSONB,
                    UNIQUE(current_hash)
                );
                CREATE INDEX IF NOT EXISTS idx_timestamp ON ledger_entries(timestamp);
                CREATE INDEX IF NOT EXISTS idx_node ON ledger_entries(node);
                CREATE INDEX IF NOT EXISTS idx_hash ON ledger_entries(current_hash);
            """)
            # Every ALTER TABLE ... ADD COLUMN below is individually
            # idempotent (IF NOT EXISTS), but ALTER TABLE takes an ACCESS
            # EXCLUSIVE lock to even EVALUATE that IF NOT EXISTS check --
            # so re-running these unconditionally on every construction
            # meant a boot against an already-current schema could still
            # queue indefinitely behind any lingering reader holding
            # ACCESS SHARE on ledger_entries (idle-in-transaction
            # connections, a long-running query, etc.). existing_columns
            # is a one-time, lock-cheap read of the current schema;
            # each block below only runs -- and only then takes the
            # exclusive lock -- when it would actually change something.
            existing_columns = self._table_columns(cursor)

            # In-place migration for structured governance decisions.
            # Legacy rows keep their shape (columns stay NULL); new
            # decision rows fill them. The hash chain is shared: legacy
            # append() and structured append_decision() interleave on
            # one chain, each hashing its own canonical form.
            if not {"record_kind", "cassette_version", "input_data",
                    "policy_parameters", "decision_output"} <= existing_columns:
                cursor.execute("""
                    ALTER TABLE ledger_entries
                        ADD COLUMN IF NOT EXISTS record_kind VARCHAR(40) DEFAULT 'legacy',
                        ADD COLUMN IF NOT EXISTS cassette_version VARCHAR(200),
                        ADD COLUMN IF NOT EXISTS input_data JSONB,
                        ADD COLUMN IF NOT EXISTS policy_parameters JSONB,
                        ADD COLUMN IF NOT EXISTS decision_output JSONB;
                    CREATE INDEX IF NOT EXISTS idx_cassette_version
                        ON ledger_entries(cassette_version);
                """)
            # Forensic ledger item: cassette snapshots for regulatory audit.
            # Safe to run on existing ledgers (adds nullable columns, no data deleted).
            # Backfill: existing decisions have NULL cassette_snapshot/cassette_hash
            # (cannot be reconstructed, but chain remains intact and verifiable).
            if not {"cassette_snapshot", "cassette_hash"} <= existing_columns:
                cursor.execute("""
                    ALTER TABLE ledger_entries
                        ADD COLUMN IF NOT EXISTS cassette_snapshot JSONB,
                        ADD COLUMN IF NOT EXISTS cassette_hash VARCHAR(64);
                    CREATE INDEX IF NOT EXISTS idx_cassette_hash
                        ON ledger_entries(cassette_hash);
                """)
            # Phase 2 forensic columns. Same migration guarantee as above:
            # all nullable, no data deleted, legacy rows keep NULL and hash
            # exactly as before (the fields only enter the canonical form
            # when present). Deployable online against a populated ledger.
            #   cassette_code_hash -- Item 3 (decision-code integrity)
            #   model_identity     -- Item 5 (governing model per decision)
            #   authorized_by      -- Item 7 (authorizing identity)
            #   supersedes_id/hash -- Item 6 (formal supersession link)
            if not {"cassette_code_hash", "model_identity", "authorized_by",
                    "supersedes_id", "supersedes_hash"} <= existing_columns:
                cursor.execute("""
                    ALTER TABLE ledger_entries
                        ADD COLUMN IF NOT EXISTS cassette_code_hash VARCHAR(64),
                        ADD COLUMN IF NOT EXISTS model_identity VARCHAR(120),
                        ADD COLUMN IF NOT EXISTS authorized_by VARCHAR(120),
                        ADD COLUMN IF NOT EXISTS supersedes_id BIGINT,
                        ADD COLUMN IF NOT EXISTS supersedes_hash VARCHAR(64);
                    CREATE INDEX IF NOT EXISTS idx_model_identity
                        ON ledger_entries(model_identity);
                    CREATE INDEX IF NOT EXISTS idx_authorized_by
                        ON ledger_entries(authorized_by);
                    CREATE INDEX IF NOT EXISTS idx_supersedes_id
                        ON ledger_entries(supersedes_id);
                """)
            # OutcomeV1 column. Same migration guarantee as every optional
            # hashed field before it: nullable, no backfill, rows written
            # before it existed omit it from the canonical form and hash
            # byte-identically to what they hashed at write time. Indexed
            # because the twin's independent derivation of the open-obligation
            # set scans exactly this column.
            if "outcome_obligation" not in existing_columns:
                cursor.execute("""
                    ALTER TABLE ledger_entries
                        ADD COLUMN IF NOT EXISTS outcome_obligation VARCHAR(120);
                    CREATE INDEX IF NOT EXISTS idx_outcome_obligation
                        ON ledger_entries(outcome_obligation);
                """)
            # Idempotency: store the raw Twilio sid so duplicate
            # submissions can be rejected before processing. UNIQUE
            # constraint on the column itself is the last-resort guard
            # (catches races the application-level check can't); the
            # normal path rejects earlier via sid_exists(). Nullable
            # so legacy/non-Twilio rows don't collide.
            if not {"call_sid"} <= existing_columns:
                cursor.execute("""
                    ALTER TABLE ledger_entries
                        ADD COLUMN IF NOT EXISTS call_sid VARCHAR(100);
                    CREATE UNIQUE INDEX IF NOT EXISTS idx_unique_call_sid
                        ON ledger_entries(call_sid)
                        WHERE call_sid IS NOT NULL;
                """)
            # Replacement link (distinct from Item 6's supersedes_id/hash --
            # see GovernanceDecisionRecord.replaces_hash docstring). Same
            # migration guarantee: nullable, no backfill, legacy rows hash
            # byte-identically since the field is omitted from the canonical
            # form when absent. Partial index -- the vast majority of
            # decisions will never set this, same posture as call_sid's
            # unique partial index above.
            if "replaces_hash" not in existing_columns:
                cursor.execute("""
                    ALTER TABLE ledger_entries
                        ADD COLUMN IF NOT EXISTS replaces_hash VARCHAR(64);
                    CREATE INDEX IF NOT EXISTS idx_replaces_hash
                        ON ledger_entries(replaces_hash)
                        WHERE replaces_hash IS NOT NULL;
                """)
            # Item 8: AI cost tracking. JSONB, not a scalar -- the whole
            # cost dict (model/tokens/cost_usd/unpriced_reason) rides as
            # one unit, same posture as decision_output. Nullable, no
            # backfill, legacy rows hash byte-identically -- same
            # migration guarantee every field above already has.
            if "ai_cost" not in existing_columns:
                cursor.execute("""
                    ALTER TABLE ledger_entries
                        ADD COLUMN IF NOT EXISTS ai_cost JSONB;
                """)
            # Item 9: which shadow run a shadow score is scoring -- its
            # own field, see canonical_fields.py's comment for why this
            # is deliberately NOT a reuse of replaces_hash.
            if "shadow_run_hash" not in existing_columns:
                cursor.execute("""
                    ALTER TABLE ledger_entries
                        ADD COLUMN IF NOT EXISTS shadow_run_hash VARCHAR(64);
                    CREATE INDEX IF NOT EXISTS idx_shadow_run_hash
                        ON ledger_entries(shadow_run_hash)
                        WHERE shadow_run_hash IS NOT NULL;
                """)
            # F2 (2026-08-07): which governance_decision a human_selection
            # row is reviewing. Own column, own index -- see
            # canonical_fields.py's comment on decision_hash for why this
            # is deliberately not a reuse of shadow_run_hash/replaces_hash.
            if "decision_hash" not in existing_columns:
                cursor.execute("""
                    ALTER TABLE ledger_entries
                        ADD COLUMN IF NOT EXISTS decision_hash VARCHAR(64);
                    CREATE INDEX IF NOT EXISTS idx_decision_hash
                        ON ledger_entries(decision_hash)
                        WHERE decision_hash IS NOT NULL;
                """)
            # Keyed attestation over the authorized_by claim. Nullable, no
            # backfill: rows written before this column existed -- and every
            # row written while no ICEBERG_LEDGER_ATTESTATION_KEY is
            # configured -- keep NULL here and hash byte-identically to what
            # they hashed at write time (an absent optional field is omitted
            # from the canonical form). VARCHAR(160) holds SIGNET's envelope,
            # "abv4.<key id, up to 64>.<86 base64url>" (up to 156 chars), and
            # the v2 one, "abv2.<16-hex keyfp>.<64-hex digest>" (~86), that
            # carries the signing key's fingerprint for rotation; a legacy
            # bare 64-hex digest still fits and still verifies. No index: this
            # column is read back alongside the row it attests, and the
            # rotation dashboard query filters on a LIKE 'abv%' prefix. See
            # governance/authorized_by_attestation.py.
            if "authorized_by_sig" not in existing_columns:
                cursor.execute("""
                    ALTER TABLE ledger_entries
                        ADD COLUMN IF NOT EXISTS authorized_by_sig VARCHAR(160);
                """)
            else:
                # A ledger created before v2 has this column at VARCHAR(64),
                # and one created before SIGNET's form at VARCHAR(96).
                # Widening a varchar is a catalog-only change in PG 9.2+ (no
                # table rewrite); guarded on the current length so a normal
                # boot never issues the ALTER. Existing 64-char bare digests
                # are untouched and still verify.
                cursor.execute(
                    "SELECT character_maximum_length FROM information_schema.columns "
                    "WHERE table_schema = 'public' AND table_name = 'ledger_entries' "
                    "AND column_name = 'authorized_by_sig';"
                )
                _abs_len = cursor.fetchone()
                if _abs_len and _abs_len[0] is not None and _abs_len[0] < 160:
                    cursor.execute(
                        "ALTER TABLE ledger_entries "
                        "ALTER COLUMN authorized_by_sig TYPE VARCHAR(160);"
                    )
            # TACK Layer 5 verdict receipts: two hashed columns, both entering
            # the canonical form through OPTIONAL_HASHED_FIELDS. Nullable, no
            # backfill; every earlier row omits them and hashes
            # byte-identically. subject_digest is the 64-hex SHA-256 from
            # cns.gate.subject_digest over the stored input_data; shuffle_seed
            # is a 64-hex HMAC-SHA256 reserved for Layer 1, NULL on every row
            # written today.
            if not {"subject_digest", "shuffle_seed"} <= existing_columns:
                cursor.execute("""
                    ALTER TABLE ledger_entries
                        ADD COLUMN IF NOT EXISTS subject_digest VARCHAR(64),
                        ADD COLUMN IF NOT EXISTS shuffle_seed VARCHAR(64);
                """)
            # observed_event rows (the persisted EventV1 stream, written in
            # the same transaction as the governance_decision they feed --
            # see append_decision's observed_events arg). No new column: the
            # event body lives in input_data JSONB. This partial unique index
            # is the DB-level backstop against a re-delivered event being
            # double-recorded -- event_id is stable-at-creation and contains
            # the episode id, so it is globally unique in practice. Same
            # posture as idx_unique_call_sid: the normal path never hits it
            # (append_decision writes each episode's events exactly once),
            # it only catches a retry race. Guarded on a catalog read so a
            # normal boot never issues the CREATE.
            cursor.execute(
                "SELECT 1 FROM pg_indexes WHERE schemaname = 'public' "
                "AND tablename = 'ledger_entries' "
                "AND indexname = 'idx_unique_observed_event_id';"
            )
            if cursor.fetchone() is None:
                cursor.execute("""
                    CREATE UNIQUE INDEX IF NOT EXISTS idx_unique_observed_event_id
                        ON ledger_entries ((input_data->>'event_id'))
                        WHERE record_kind = 'observed_event';
                """)
            # Finds an earlier copy of a finding (record_regulatory_disclosure).
            cursor.execute(
                "SELECT 1 FROM pg_indexes WHERE schemaname = 'public' "
                "AND tablename = 'ledger_entries' "
                "AND indexname = 'idx_regulatory_disclosure_subject';"
            )
            if cursor.fetchone() is None:
                cursor.execute("""
                    CREATE INDEX IF NOT EXISTS idx_regulatory_disclosure_subject
                        ON ledger_entries ((data->>'subject'))
                        WHERE record_kind = 'regulatory_disclosure';
                """)
            # The first marker of a kind and the first row of a key are looked
            # up before every read that acts on a row (counted_rows.RowJudge).
            # Without these two the answers are the same and take longer.
            for index_name, over in (("idx_ledger_record_kind", "record_kind, id"),
                                     ("idx_ledger_signed_by", f"({SIGNED_BY}), id")):
                cursor.execute("SELECT 1 FROM pg_indexes WHERE schemaname = 'public' "
                               "AND tablename = 'ledger_entries' AND indexname = %s", (index_name,))
                if cursor.fetchone() is None:
                    cursor.execute(f"CREATE INDEX IF NOT EXISTS {index_name} "  # nosec B608 (fixed names)
                                   f"ON ledger_entries ({over})")
            # Episode uniqueness backstop, same posture as the two above:
            # append_decision refuses a duplicate under its lock (see
            # _decision_block); these indexes catch any writer that skips
            # that path. One original decision per episode id, and each
            # decision replaced at most once. A ledger that already holds
            # such duplicates cannot take the index: boot goes on, warns,
            # and the lock check still refuses new ones. What to do about
            # the old duplicates is an owner decision, never made here.
            for index_name, index_ddl in _EPISODE_UNIQUE_INDEXES:
                cursor.execute(
                    "SELECT 1 FROM pg_indexes WHERE schemaname = 'public' "
                    "AND tablename = 'ledger_entries' AND indexname = %s;",
                    (index_name,))
                if cursor.fetchone() is not None:
                    continue
                cursor.execute("SAVEPOINT episode_unique_index;")
                try:
                    cursor.execute(index_ddl)
                except psycopg2.errors.UniqueViolation:
                    cursor.execute("ROLLBACK TO SAVEPOINT episode_unique_index;")
                    import sys
                    print(
                        f"WARNING: ledger_entries already holds duplicate governance "
                        f"decisions, so {index_name} was not created. New duplicates are "
                        f"still refused under the ledger lock. Find the existing ones with "
                        f"find_episode_duplicates().", file=sys.stderr, flush=True)
                else:
                    cursor.execute("RELEASE SAVEPOINT episode_unique_index;")
            # Item 10: timestamp column made timezone-aware. The original
            # TIMESTAMP (no zone) column stored CURRENT_TIMESTAMP under
            # whatever timezone the Postgres session happened to be
            # configured with. On any server/session not set to UTC, that
            # meant rows were stamped in local wall-clock time while every
            # caller (get_decisions_by_node_in_window, get_unscored_shadow_runs,
            # recommendation_impact.py) builds its since/until window in real
            # UTC -- a mismatch invisible until the window is narrow enough,
            # or the offset large enough, that real rows fall outside it.
            # That's what surfaced as get_decisions_by_node_in_window
            # returning zero rows for windows that should have matched.
            # A plain information_schema read (AccessShareLock only, same
            # lock-avoidance posture as existing_columns above) so a normal
            # boot against an already-migrated ledger never takes the
            # ACCESS EXCLUSIVE lock ALTER COLUMN TYPE requires.
            # USING reinterprets each existing naive value under the
            # CURRENT session timezone -- the same timezone CURRENT_TIMESTAMP
            # used to write it -- so already-written rows convert to the
            # correct absolute instant rather than silently shifting.
            # timestamp is never part of any hashed canonical_entry (see
            # append_decision/append), so this migration cannot affect any
            # decision's hash or break chain verification.
            cursor.execute("""
                SELECT data_type FROM information_schema.columns
                WHERE table_schema = 'public' AND table_name = 'ledger_entries'
                  AND column_name = 'timestamp';
            """)
            ts_row = cursor.fetchone()
            if ts_row and ts_row[0] == "timestamp without time zone":
                cursor.execute("""
                    ALTER TABLE ledger_entries
                        ALTER COLUMN timestamp TYPE TIMESTAMPTZ
                        USING timestamp AT TIME ZONE current_setting('TIMEZONE');
                """)
            conn.commit()
        finally:
            self.pool.putconn(conn)

    def _immutability_already_applied(self, cursor) -> bool:
        """True when the triggers, role, and grants ledger_immutability.sql
        sets up are already exactly in place -- i.e. reapplying the file
        would be a no-op. Every check here is a plain catalog read
        (AccessShareLock only); used to skip the file entirely on a
        normal boot against an already-protected ledger, since its
        DROP TRIGGER / CREATE TRIGGER and GRANT/REVOKE statements all
        take the same ACCESS EXCLUSIVE-class lock on ledger_entries
        that ALTER TABLE does -- the other half of the migration-lock
        stall alongside the column migrations in _initialize_schema.
        """
        cursor.execute("""
            SELECT tgname FROM pg_trigger t
            WHERE t.tgrelid = to_regclass('public.ledger_entries') AND NOT t.tgisinternal;
        """)
        installed = {row[0] for row in cursor.fetchall()}
        if not set(self._REQUIRED_IMMUTABILITY_TRIGGERS) <= installed:
            return False

        cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = 'ledger_reader';")
        if cursor.fetchone() is None:
            return False

        cursor.execute("""
            SELECT privilege_type FROM information_schema.role_table_grants
            WHERE table_schema = 'public' AND table_name = 'ledger_entries'
              AND grantee = 'ledger_reader';
        """)
        grants = {row[0] for row in cursor.fetchall()}
        if grants != {"SELECT"}:
            return False
        # INSERT is granted by column: every one but the row's number and time.
        cursor.execute("""
            SELECT bool_and(has_column_privilege('ledger_reader', attrelid, attnum, 'INSERT')
                            = (attname NOT IN ('id', 'timestamp')))
            FROM pg_attribute WHERE attrelid = 'public.ledger_entries'::regclass
              AND attnum > 0 AND NOT attisdropped
        """)
        if not cursor.fetchone()[0]:
            return False
        cursor.execute("SELECT has_sequence_privilege('ledger_reader', "
                       "'public.ledger_entries_id_seq', 'USAGE')")
        return cursor.fetchone()[0]

    def _apply_immutability_and_verify(self):
        """Apply ledger_immutability.sql and verify it actually took effect.

        Previously this file was applied ONLY by the test fixture
        (Tests/conftest.py) -- nothing in the application startup path
        ever ran it. A real deployment got a ledger_entries table with
        zero immutability triggers: UPDATE/DELETE/TRUNCATE all succeed
        against a production-constructed ledger (confirmed live). This
        runs on the same privileged connection that creates the schema,
        applies the same file the test fixture used, then proves
        from the catalogs that the protective triggers are there, on
        and unaltered (ledger_locks.lock_problems) -- refusing to construct
        the ledger otherwise. No fallback: a
        ledger that cannot prove its own immutability does not start.

        Skips actually reapplying the file when
        _immutability_already_applied() says everything is already in
        place -- see that method's docstring for why unconditional
        reapplication was a real bug, not just belt-and-suspenders.
        Verification (lock_problems below) still runs either way,
        so a ledger that's missing protection for any other reason still
        refuses to start.
        """
        sql_path = Path(__file__).resolve().parent.parent / "ledger_immutability.sql"
        if not sql_path.exists():
            raise RuntimeError(
                f"Cannot apply ledger immutability: {sql_path} not found. "
                "Refusing to start an unprotected ledger."
            )

        conn = self.pool.getconn()
        try:
            conn.autocommit = False
            cursor = conn.cursor()
            # Same boot lock as _initialize_schema, taken BEFORE the "already
            # applied" check so a boot that had to wait re-checks after the
            # other one commits. Two boots that both see "not applied" and both
            # run the file collide in CREATE OR REPLACE FUNCTION
            # (pg_proc_proname_args_nsp_index). Released at the commit below,
            # or when the connection goes back to the pool.
            cursor.execute("SELECT pg_advisory_xact_lock(hashtext('ledger_schema_init'));")

            # A lock that is there but switched off or altered is refused, not
            # repaired: applying the file would re-create it and hide that
            # rows could have been changed. Only an absent one is installed.
            problems = lock_problems(cursor, only_installed=True)
            if not problems:
                if not self._immutability_already_applied(cursor):
                    cursor.execute(sql_path.read_text())
                    conn.commit()
                problems = lock_problems(cursor)
            if problems and self._read_only:
                return
            if problems:
                raise RuntimeError(
                    f"Ledger immutability not proven: {'; '.join(problems)}. The "
                    f"ledger may be mutable. Refusing to start. {HOW_TO_RESTORE}."
                )
        except Exception:
            conn.rollback()
            raise
        finally:
            self.pool.putconn(conn)

    # ---- the external head anchor (TACK Layer 5, step 2.6) ----

    def _lock_holders(self) -> str:
        """Who holds the two locks a start waits for, as far as this account
        may see. For a message; it never raises."""
        try:
            conn = self.pool.getconn()
            try:
                conn.rollback()
                cursor = conn.cursor()
                # hashtext() is 32 bits wide: sign-extended into the high half, itself in the low half
                cursor.execute("""
                    SELECT DISTINCT pid FROM pg_locks WHERE locktype = 'advisory' AND granted
                       AND pid <> pg_backend_pid() AND objsubid = 1
                       AND database = (SELECT oid FROM pg_database WHERE datname = current_database())
                       AND objid::bigint IN (hashtext('ledger_entries')::bigint & 4294967295,
                                             hashtext('ledger_anchor_boot')::bigint & 4294967295)
                    ORDER BY pid""")
                held_by = [str(row[0]) for row in cursor.fetchall()]
                conn.rollback()
            finally:
                self.pool.putconn(conn)
            return f"Held by database process {', '.join(held_by)}." if held_by else "It has since been released."
        except Exception:
            return "Who holds it could not be read."

    def _boot_anchor_lock(self, function: str) -> None:
        conn = self.pool.getconn()
        try:
            conn.cursor().execute(f"SELECT {function}(hashtext('ledger_anchor_boot'))")  # nosec B608 -- two fixed names
            conn.commit()
        finally:
            self.pool.putconn(conn)

    @staticmethod
    def _head_anchor_path() -> Optional[str]:
        return _os_for_anchor.environ.get(HEAD_ANCHOR_ENV) or None

    def _check_head_anchor_path(self) -> None:
        """Fail closed at boot when ICEBERG_LEDGER_ANCHOR_PATH names a
        location this process cannot write, or when it is set with no
        signing key (an unsigned anchor anchors nothing)."""
        path = self._head_anchor_path()
        if not path:
            return
        if attestation_key() is None and not (self._read_only and attestation_keyset().signet):
            raise RuntimeError(
                f"{HEAD_ANCHOR_ENV} is set but no ICEBERG_LEDGER_ATTESTATION_KEY "
                f"is configured; the head anchor is signed with that key and an "
                f"unsigned anchor proves nothing. Refusing to start.")
        directory = _os_for_anchor.path.dirname(_os_for_anchor.path.abspath(path)) or "."
        if not _os_for_anchor.path.isdir(directory) or not _os_for_anchor.access(directory, _os_for_anchor.W_OK):
            raise RuntimeError(
                f"{HEAD_ANCHOR_ENV}={path!r}: directory {directory!r} is missing "
                f"or not writable by this process. Refusing to start a ledger "
                f"whose head cannot be anchored.")

    def _anchor_head(self, conn, resealing: bool = False) -> None:
        """After a successful append: seal the chain's head and row count
        into the external anchor, signed with the attestation key. Called
        by every writer right after its commit, on the same connection, so
        the anchor never runs ahead of a row that did not commit. The
        anchor code is the witness's (twin_custody); this only hands it the
        head. A no-op when no anchor location is configured.

        The anchor on disk is compared with the chain first. When they do
        not agree the file is left untouched and LedgerAnchorError is raised:
        sealing over it would turn a rewrite or a lost tail into the new
        truth. `resealing` is accept_and_reseal_anchor's, and only its.

        Reading the chain, checking the old anchor and writing the new one
        are one step among writers, under the lock the appends use. Without
        it an older head could land over a newer one.
        """
        path = self._head_anchor_path()
        if not path:
            return
        conn.cursor().execute("SELECT pg_advisory_xact_lock(hashtext('ledger_entries'))")
        try:
            problem, count, last = self._anchor_state(conn, path)
            if problem and not resealing:
                raise LedgerAnchorError(
                    f"The ledger does not match its head anchor {path!r}: {problem}. "
                    f"The row just saved is entry {last['id']} (hash {last['current_hash']}); "
                    f"it stays, and nothing was sealed over the anchor. {ANCHOR_HOW_TO_GO_ON}")
            if last:
                write_head_anchor(path, last["current_hash"], count, attestation_key())
        finally:
            conn.rollback()  # read-only; release the snapshot and the lock

    def _anchor_state(self, conn, path: str, before_write: bool = False,
                      ) -> Tuple[Optional[str], int, Optional[Dict[str, Any]]]:
        """(problem, row count, newest row): why the anchor on disk cannot be
        sealed over, or None. The rule is the verifier's own
        (twin_custody.check_anchored_position).

        No anchor file is fine only for the ledger's true first write: an
        empty table `before_write`, or after one, a table whose every row
        came from one transaction. Otherwise the record of where the head
        was has gone missing, and a fresh seal would hide it.

        The file is read before the table, and the table in one statement:
        a concurrent writer can only have sealed rows this snapshot holds.
        The caller ends the transaction.
        """
        anchor, problem = None, None
        try:
            anchor = read_head_anchor(path)
            entries = int(anchor["entries"])
        except CustodyError as exc:
            entries = 0
            if isinstance(exc.__cause__, FileNotFoundError):
                problem = "there is no anchor file, but the ledger already holds rows"
            else:
                problem = str(exc)
        except (TypeError, ValueError):
            entries, problem = 0, f"anchor {path} holds no usable row count"
        cursor = conn.cursor()
        cursor.execute("""
            SELECT (SELECT COUNT(*) FROM ledger_entries),
                   newest.id, newest.current_hash, sealed.id, sealed.current_hash
            FROM (SELECT 1) AS one
            LEFT JOIN (SELECT id, current_hash FROM ledger_entries
                       ORDER BY id DESC LIMIT 1) AS newest ON TRUE
            LEFT JOIN (SELECT id, current_hash FROM ledger_entries
                       ORDER BY id ASC OFFSET %s LIMIT 1) AS sealed ON TRUE
        """, (max(entries - 1, 0),))
        count, last_id, last_hash, sealed_id, sealed_hash = cursor.fetchone()
        last = {"id": last_id, "current_hash": last_hash} if count else None
        if anchor is not None and problem is None:
            keys = attestation_keyset()
            failing = check_anchored_position(
                anchor, keys, int(count), last,
                lambda _n: {"id": sealed_id, "current_hash": sealed_hash},
                min(self._judge().signet_firsts(cursor).values(), default=None))
            problem = failing[2] if failing else None
        elif anchor is None and problem.startswith("there is no anchor file"):
            if not before_write:
                cursor.execute("SELECT COUNT(DISTINCT xmin::text) FROM ledger_entries")
                if cursor.fetchone()[0] <= 1:
                    problem = None
            elif not count:
                problem = None
        return problem, int(count), last

    def _check_anchor_agrees(self) -> None:
        """At start-up, before anything is appended: a ledger that does not
        match its head anchor does not start."""
        path = self._head_anchor_path()
        if not path:
            return
        conn = self.pool.getconn()
        try:
            problem, _, _ = self._anchor_state(conn, path, before_write=True)
        finally:
            conn.rollback()  # read-only; release the snapshot
            self.pool.putconn(conn)
        if problem:
            raise LedgerAnchorError(
                f"The ledger does not match its head anchor {path!r}: {problem}. "
                f"Refusing to start. {ANCHOR_HOW_TO_GO_ON}")

    def anchor_problem(self) -> Optional[str]:
        """Why the chain cannot be sealed over its head anchor, or None."""
        path = self._head_anchor_path()
        if not path:
            raise ValueError(f"{HEAD_ANCHOR_ENV} is not set: there is no anchor to compare")
        conn = self.pool.getconn()
        try:
            return self._anchor_state(conn, path, before_write=True)[0]
        finally:
            conn.rollback()  # read-only; release the snapshot
            self.pool.putconn(conn)

    def accept_and_reseal_anchor(self, accepted_by: str, reason: str) -> Dict[str, Any]:
        """A named person's act: accept the chain as it stands although it
        does not match its head anchor, and seal it again from here.

        For a promoted standby that was behind, a restored backup, or a
        ledger given an anchor location for the first time, once somebody
        has looked and decided to go on. The old anchor file is kept as a
        dated copy next to it, and an `anchor_reseal` row records what it
        said (its head, its row count, the file's SHA-256), how many rows
        the ledger held, who accepted it and why. Refused when the two
        already agree. Nothing in this library calls it.
        """
        for name, value in (("accepted_by", accepted_by), ("reason", reason)):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"accept_and_reseal_anchor requires {name}")
        found = self.anchor_problem()
        if found is None:
            return {"status": "unchanged"}
        path = self._head_anchor_path()
        from datetime import datetime, timezone  # lazy: keeps the cold path clean
        now = datetime.now(timezone.utc)
        old: Dict[str, Any] = {}
        raw, kept = None, None
        try:
            raw = Path(path).read_bytes()
        except FileNotFoundError:
            pass
        if raw is not None:
            kept = f"{path}.superseded-{now.strftime('%Y%m%dT%H%M%S.%fZ')}"
            with open(kept, "xb") as copy:
                copy.write(raw)
            try:
                old = read_head_anchor(path)
            except CustodyError:
                pass  # `found` and the file's hash say what it was
        conn = self.pool.getconn()
        try:
            _, count, _ = self._anchor_state(conn, path)
        finally:
            conn.rollback()  # read-only; release the snapshot
            self.pool.putconn(conn)
        result = self._append_contract_row(
            record_kind=ANCHOR_RESEAL_RECORD_KIND, cassette_version=None,
            canonical_extra={
                "found": found,
                "old_anchor_sha256": hashlib.sha256(raw).hexdigest() if raw is not None else None,
                "old_head": old.get("head"), "old_entries": old.get("entries"),
                "entries_found": count, "why": reason.strip(),
                "resealed_at": now.isoformat()},
            finding=None, node="ledger",
            reason="head anchor accepted and sealed again from this row",
            cassette_hash=None, authorized_by=accepted_by.strip(), resealing=True)
        result["kept_anchor"] = kept
        return result

    def _ensure_attestation_policy_marker(self) -> None:
        """Append the chain-native marker that attestation is enforced from
        here on, when enforcement is on and a signing key is configured and
        the chain's latest marker does not already name this key. Boot-time
        and idempotent: a normal restart appends nothing; a key rotation
        appends one marker naming the new key. See
        canonical_fields.attestation_policy_canonical. Then, once per chain,
        the evidence_attestation row (_require_signed_evidence).
        """
        if not getattr(self, "_append_policy_marker", True):
            return
        if not enforcement_required():
            return
        key = attestation_key()
        if key is None:
            return
        self.record_attestation_policy(_key_fingerprint(key))
        self._require_signed_evidence()

    def record_attestation_policy(self, key_fingerprint: str,
                                  enforced_at: Optional[str] = None) -> bool:
        """Append an attestation_policy marker for ``key_fingerprint`` unless
        the chain's newest marker already names it. Returns True when a row
        was written. Serialized under the same advisory lock every writer
        takes, so concurrent boots cannot each append their own marker.

        From this row forward, any row that carries authorized_by and no
        signature is an UNATTESTED violation in verify_chain and in the
        witness. Rows before it are untouched.
        """
        if enforced_at is None:
            from datetime import datetime, timezone  # lazy: keeps the cold path clean
            enforced_at = datetime.now(timezone.utc).isoformat()
        conn = self.pool.getconn()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT pg_advisory_xact_lock(hashtext('ledger_entries'))")
            cursor.execute("""
                SELECT data->>'key_fingerprint' FROM ledger_entries
                WHERE record_kind = %s ORDER BY id DESC LIMIT 1
            """, (ATTESTATION_POLICY_RECORD_KIND,))
            latest = cursor.fetchone()
            if latest and latest[0] == key_fingerprint:
                conn.rollback()
                return False
            cursor.execute("""
                SELECT current_hash FROM ledger_entries
                ORDER BY id DESC LIMIT 1
            """)
            row = cursor.fetchone()
            previous_hash = row[0] if row else "genesis"
            body = {
                "record_kind": ATTESTATION_POLICY_RECORD_KIND,
                "parameter_changed": False,
                "key_fingerprint": key_fingerprint,
                "enforced_at": enforced_at,
            }
            reason = (f"authorized_by attestation enforced from this row "
                      f"under key {key_fingerprint}")
            canonical_entry = attestation_policy_canonical(body, reason, previous_hash)
            current_hash = hashlib.sha256(
                json.dumps(canonical_entry, sort_keys=True, default=str).encode()
            ).hexdigest()
            cursor.execute("""
                INSERT INTO ledger_entries
                (action_type, node, reason, previous_hash, current_hash,
                 data, record_kind)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
            """, (ATTESTATION_POLICY_RECORD_KIND, "ledger", reason,
                  previous_hash, current_hash, json.dumps(body),
                  ATTESTATION_POLICY_RECORD_KIND))
            conn.commit()
            self._anchor_head(conn)
            return True
        except Exception:
            conn.rollback()
            raise
        finally:
            self.pool.putconn(conn)

    def require_signed_decisions(self, service: str) -> bool:
        """Append the decision_attestation row, once per chain: from it on, a
        governance_decision with no service identity or no signature is
        UNATTESTED in verify_chain, in the witness and in the offline
        verifier. Rows before it are untouched. `service` is the program
        that signs its decisions; a program's name, never a person's.
        Returns True when the row was written. Nothing is written when rows
        are not signed (no key, or the dev-only override).

        Raises while people's acts from before SIGNET's purpose for them
        would silently stop counting."""
        self._refuse_lost_acts()
        return self._begin_signing(
            DECISION_ATTESTATION_RECORD_KIND, service,
            lambda cursor: self._signed_from(cursor, DECISION_ATTESTATION_RECORD_KIND),
            "every decision from this row on names its service and is signed")

    def _refuse_lost_acts(self) -> None:
        """A registry that now lists a purpose for what a person did makes
        every such act signed as an ordinary row worthless: a reviewer struck
        off counts again, an enforced floor is off. Raise and name them, until
        a person has recorded something under the purpose."""
        key = attestation_key() if enforcement_required() else None
        if not isinstance(key, SignetKey) or key.verifier.person_purpose is None:
            return
        keys, ordinary, lost = attestation_keyset(), key.verifier.row_purpose, []
        conn = self.pool.getconn()
        try:
            cursor = conn.cursor()
            cursor.execute(f"SELECT {', '.join(SHIPPED_COLUMNS)} FROM ledger_entries "
                           f"WHERE record_kind = ANY(%s) AND authorized_by_sig LIKE 'abv4.%%' ORDER BY id",
                           (list(PERSON_RECORD_KINDS),))
            for found in cursor:
                row = dict(zip(SHIPPED_COLUMNS, found))
                if signet_row_key(row, keys):
                    return
                if signet_row_key(row, keys, ordinary):
                    lost.append(f"row {row['id']} ({row['record_kind']} by {row['authorized_by']})")
        finally:
            conn.rollback()
            self.pool.putconn(conn)
        if lost:
            raise RuntimeError(
                f"SIGNET's registry now lists {key.verifier.person_purpose} for what a person did, and this ledger holds "
                f"such acts signed for {ordinary}, so they no longer count: {'; '.join(lost[:20])}"
                f"{f' and {len(lost) - 20} more' if len(lost) > 20 else ''}. Refusing to start the worker. Have the "
                f"people record again those that should still hold; the first one lets it start.")

    def _require_signed_bindings(self) -> bool:
        """Append the binding_attestation row, once per chain: the same promise
        for cassette_binding rows. A marker whose signature does not hold is
        not counted, so one added by hand cannot stand in for this one."""
        return self._begin_signing(
            BINDING_ATTESTATION_RECORD_KIND, BINDING_SERVICE, self._bindings_signed_from,
            "every cassette binding from this row on names who made it and is signed")

    def _require_signed_evidence(self) -> bool:
        """Append the evidence_attestation row, once per chain: the same promise
        for SIGNED_EVIDENCE_KINDS. At every writer's start, not before the first
        such row, so a forged one cannot come first."""
        return self._begin_signing(
            EVIDENCE_ATTESTATION_RECORD_KIND, EVIDENCE_SERVICE + "evidence_attestation",
            lambda cursor: self._signed_from(cursor, EVIDENCE_ATTESTATION_RECORD_KIND),
            "every contract and disclosure row from this row on names who recorded it "
            "and is signed over its content")

    def _begin_signing(self, record_kind: str, service: str,
                       there: Callable[[Any], Any], reason: str) -> bool:
        """Append a signing marker unless `there(cursor)`, asked under the
        append lock, finds one. True when the row was written."""
        if not enforcement_required() or attestation_key() is None:
            return False

        class _AlreadyThere(Exception):
            pass

        def absent(cursor):
            if there(cursor):
                raise _AlreadyThere()

        from datetime import datetime, timezone  # lazy: keeps the cold path clean
        try:
            self._append_contract_row(
                record_kind=record_kind, cassette_version=None,
                canonical_extra={"required_from": datetime.now(timezone.utc).isoformat()},
                finding=None, node="ledger", reason=reason,
                cassette_hash=None, authorized_by=service, precheck=absent)
        except _AlreadyThere:
            return False
        return True

    @staticmethod
    def _rows_of_kind(cursor, record_kind: str,
                      cassette_version: Optional[str] = None) -> List[Dict[str, Any]]:
        """Whole rows of one kind (and version), oldest first, as the witness holds them."""
        cursor.execute(
            f"SELECT {', '.join(SHIPPED_COLUMNS)} FROM ledger_entries "  # nosec B608 (fixed names)
            "WHERE record_kind = %s AND (%s::text IS NULL OR cassette_version = %s) ORDER BY id",
            (record_kind, cassette_version, cassette_version))
        return [dict(zip(SHIPPED_COLUMNS, values)) for values in cursor.fetchall()]

    def _judge(self) -> RowJudge:
        """One judge for as long as the keys stay what they are."""
        keys = attestation_keyset()
        held = (tuple(keys.trusted), tuple(keys.retired), keys.signet)
        if getattr(self, "_judge_under", (None, None))[0] != held:
            def told(row, answer, why):
                if answer in (NOT_OURS, UNKNOWN_KEY):
                    _log.error("SECURITY: %s row %s is not counted (%s); run verify_chain",
                               row["record_kind"], row["id"], why)
            self._judge_under = (held, RowJudge(keys, told))
        return self._judge_under[1]

    def _judged(self, cursor, rows) -> Dict[int, Tuple[str, Optional[str]]]:
        """RowJudge.judge for whole rows of this ledger, or their ids."""
        return self._judge().judge(cursor, rows)

    def _less(self, cursor, rows: List[Dict[str, Any]],
              left_out: Tuple[str, ...] = (NOT_OURS, UNKNOWN_KEY)) -> List[Dict[str, Any]]:
        """Whole rows, less those this ledger did not write or cannot place.
        Each one left out is logged once, stays on the chain, and
        verify_chain reports it for good."""
        verdicts = self._judged(cursor, rows)
        return [row for row in rows if verdicts[row["id"]][0] not in left_out]

    def _decision_to_act_on(self, cursor, where: str, value: Any) -> Optional[Dict[str, Any]]:
        """The decision somebody is about to replace, overrule or agree with,
        or None when there is none. UnvouchedRowError when it is there and
        this ledger cannot say that it wrote it."""
        rows = whole_rows(cursor, f"record_kind = 'governance_decision' AND {where}", (value,))
        if rows and not self._less(cursor, rows):
            raise UnvouchedRowError(
                f"decision row {rows[0]['id']} is not one this ledger can say it wrote; nothing may be "
                f"recorded about it. Run scripts/verify_ledger.py")
        return rows[0] if rows else None

    def _bindings_signed_from(self, cursor) -> Optional[int]:
        return self._signed_from(cursor, BINDING_ATTESTATION_RECORD_KIND)

    def _signed_from(self, cursor, marker_kind: str) -> Optional[int]:
        """The id of the first marker of a kind whose signature holds under a
        key held here, or None: signing has not begun, or this process cannot
        tell, and then every row the marker is about counts as it always did."""
        judge = self._judge()
        firsts = judge.signet_firsts(cursor)
        check = judge.checker(cursor)
        return judge.first(cursor, "record_kind = %s", marker_kind, ("signed", marker_kind, str(firsts)),
                           lambda row: check(row)[0] in (_SEED_STATUS_OK, _ATT_STATUS_RETIRED_KEY))

    def record_floor_policy(self, floor: str, level: str,
                            set_by: str,
                            set_at: Optional[str] = None) -> Dict[str, Any]:
        """Record that a verifier floor is enforced, or only reported, from
        this row forward (governance/floor_policy.py).

        level "enforced": a breach of `floor` on a later row is a violation
        in verify_chain. level "report": it is reported again and fails
        nothing. Rows before the marker are untouched either way. `set_by`
        names who decided and is the row's authorized_by, signed like any
        other accountable claim.

        A person's act, never a boot-time default: nothing in this ledger
        calls it. Writes nothing when the chain already says `level` for
        this floor (a floor nobody has enforced is at "report").
        """
        if floor not in KNOWN_FLOORS:
            raise ValueError(f"Unknown floor {floor!r}; known: {list(KNOWN_FLOORS)}")
        if level not in FLOOR_LEVELS:
            raise ValueError(f"level must be one of {list(FLOOR_LEVELS)}, got {level!r}")
        if not isinstance(set_by, str) or not set_by.strip():
            raise ValueError("record_floor_policy requires set_by: a floor "
                             "moved by no one is the act this row exists to rule out")
        if (floor, level) == (SOURCE_FLOOR, LEVEL_REPORT) and os.getenv("FORTRESS_ENV") == "production":
            raise ValueError("a production profile (FORTRESS_ENV=production) records only cases their source signed, so "
                             "this floor is not taken down there: no decision could be recorded after it")
        if (floor, level) == (SOURCE_FLOOR, LEVEL_ENFORCED):
            signet = attestation_keyset().signet
            if signet is None or not sources_of(signet):
                raise ValueError("the registry lists no source for this ledger, so no case could ever be recorded "
                                 "again. Register one first (scripts/evidence_source.py)")
        since = self.floor_enforced_since(floor, certain=True)
        if (since is None) == (level == LEVEL_REPORT):
            return {"status": "unchanged", "floor": floor, "level": level,
                    "enforced_since": since}
        if set_at is None:
            from datetime import datetime, timezone  # lazy: keeps the cold path clean
            set_at = datetime.now(timezone.utc).isoformat()
        return self._append_contract_row(
            record_kind=FLOOR_POLICY_RECORD_KIND, cassette_version=None,
            canonical_extra={"floor": floor, "level": level, "set_at": set_at},
            finding=None, node="ledger",
            reason=f"{floor} floor is at level {level} from this row",
            cassette_hash=None, authorized_by=set_by)

    def record_reviewer_revocation(self, lens_identity: str, reviewer: str,
                                   revoked_by: str,
                                   revoked_at: Optional[str] = None) -> Dict[str, Any]:
        """Record that `reviewer`'s key stops counting for one Binding
        Precedent lens identity from this row forward.

        The sealed roster is not edited (that would be a different lens):
        acknowledgments the reviewer signed before this row replay as they
        were, and the casebook is kept. `revoked_by` names who decided and
        is the row's authorized_by. A person's act: nothing in this ledger
        calls it. Writes nothing when the chain already revokes that
        reviewer for that identity. There is no un-revoke; a reviewer who
        should count again is declared in a new lens version.
        """
        for name, value in (("lens_identity", lens_identity), ("reviewer", reviewer),
                            ("revoked_by", revoked_by)):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"record_reviewer_revocation requires {name}")
        for name, value in (("lens_identity", lens_identity), ("reviewer", reviewer)):
            if value != value.strip():
                # matched exactly against the roster and the lens identity:
                # a stray space would record a revocation of no one
                raise ValueError(f"record_reviewer_revocation: {name} {value!r} has "
                                 f"leading or trailing spaces")
        if reviewer in self.revoked_reviewers(lens_identity, certain=True):
            return {"status": "unchanged", "lens_identity": lens_identity,
                    "reviewer": reviewer}
        if revoked_at is None:
            from datetime import datetime, timezone  # lazy: keeps the cold path clean
            revoked_at = datetime.now(timezone.utc).isoformat()
        return self._append_contract_row(
            record_kind=REVIEWER_REVOCATION_RECORD_KIND, cassette_version=lens_identity,
            canonical_extra={"lens_identity": lens_identity, "reviewer": reviewer,
                             "revoked_at": revoked_at},
            finding=None, node="ledger",
            reason=f"reviewer {reviewer} is revoked for {lens_identity} from this row",
            cassette_hash=None, authorized_by=revoked_by)

    def revoked_reviewers(self, lens_identity: str, certain: bool = False) -> List[str]:
        """The reviewers this chain revokes for `lens_identity`, in row
        order. Read-only. Only a row that names who revoked counts, and not
        one this ledger did not write. One signed by a key not held here
        does count: it may be real, and leaving out a real one would let the
        reviewer sign again. `certain` leaves those out too."""
        conn = self.pool.getconn()
        try:
            cursor = conn.cursor()
            rows = self._less(cursor, self._rows_of_kind(cursor, REVIEWER_REVOCATION_RECORD_KIND),
                              (NOT_OURS, UNKNOWN_KEY) if certain else (NOT_OURS,))
            conn.rollback()
        finally:
            self.pool.putconn(conn)
        revoked: List[str] = []
        for row in rows:
            who, data = row["authorized_by"], row["data"]
            if (isinstance(who, str) and who.strip() and isinstance(data, dict)
                    and data.get("lens_identity") == lens_identity
                    and isinstance(data.get("reviewer"), str) and data["reviewer"]
                    and data["reviewer"] not in revoked):
                revoked.append(data["reviewer"])
        return revoked

    def record_custodian_checkpoint(self, checkpoint: Dict[str, Any], log_sign_pub: str,
                                    recorded_by: str) -> Dict[str, Any]:
        """Keep a copy of one signed checkpoint of the neutral custodian's
        audit log (twin_custodian.py, GET /checkpoint) on this chain.

        `log_sign_pub` is the custodian log key Sentinel's operator recorded
        when the custodian was set up, never one read from the custodian at
        the time; a checkpoint it did not sign is refused. The copy is what
        lets the customer's probe catch a custodian that later shortens or
        rewrites its log: the custodian holds its log key and can re-sign
        anything, but it cannot reach this row (check_checkpoints). A
        checkpoint that contradicts an earlier copy is recorded all the
        same: it is the evidence. Writes nothing when the newest copy for
        that chain already names the same position and head. `recorded_by`
        names who ran it and is the row's authorized_by.
        """
        from twin_custodian import verify_checkpoint  # lazy: custodian-side module

        if not isinstance(recorded_by, str) or not recorded_by.strip():
            raise ValueError("record_custodian_checkpoint requires recorded_by")
        if not isinstance(log_sign_pub, str) or not log_sign_pub:
            raise ValueError("record_custodian_checkpoint requires the pinned custodian log key")
        if not verify_checkpoint(checkpoint, log_sign_pub):
            raise ValueError("checkpoint is not signed by the pinned custodian log key")
        chain = checkpoint["chain"]
        conn = self.pool.getconn()
        try:
            cursor = conn.cursor()
            copies = self._less(cursor, whole_rows(
                cursor, "record_kind = %s AND data->>'custodian_chain' = %s",
                (CUSTODIAN_CHECKPOINT_RECORD_KIND, chain)))
            conn.rollback()
        finally:
            self.pool.putconn(conn)
        if copies:
            kept = copies[-1]["data"].get("checkpoint") or {}
            if (kept.get("seq"), kept.get("head_hash")) == (checkpoint["seq"],
                                                             checkpoint["head_hash"]):
                return {"status": "unchanged", "chain": chain, "seq": checkpoint["seq"]}
        kept_copy = {k: checkpoint[k] for k in
                     ("purpose", "chain", "seq", "head_hash", "issued_at", "sig")}
        return self._append_contract_row(
            record_kind=CUSTODIAN_CHECKPOINT_RECORD_KIND, cassette_version=None,
            canonical_extra={"custodian_chain": chain, "checkpoint": kept_copy},
            finding=None, node="ledger",
            reason=f"custodian checkpoint of chain {chain} at seq {checkpoint['seq']}",
            cassette_hash=None, authorized_by=recorded_by.strip())

    def record_bar_entry(self, entry: Dict[str, Any], authorized_by: str) -> Dict[str, Any]:
        """Append one signed entry of a counterparty's bar chain
        (Precedent Transparency, bar_proofs.py): a commitment, a notice or a
        roster change.

        The entry is stored whole and hashed through the shared fixed form
        in canonical_fields, so verify_chain and the twin recompute it with
        no per-kind code. Refused unless it is the next entry of that
        counterparty's chain: numbered one past the last, linked to its
        digest, with an honest digest of its own. And refused unless the
        counterparty's whole chain, ending with it, passes
        bar_proofs.check_chain under the signer and twin keys pinned for
        that counterparty in the ledger's own configuration
        (ICEBERG_BAR_PINNED_KEYS); with no keys pinned for it, nothing is
        recorded (RT-13). Both checks run under the append lock, and the
        chain is read from its tail only: the last commitment and the entries
        after it, folded by the same per-entry step as check_chain (round 6,
        lock step). `authorized_by` names the signer service.
        """
        from bar_proofs import (COMMITMENT_SCHEMA, NOTICE_SCHEMA,  # lazy: cold path
                                ROSTER_SCHEMA, check_entry, counterparty_problem, entry_digest,
                                pins_problem)
        if not isinstance(authorized_by, str) or not authorized_by.strip():
            raise ValueError("record_bar_entry requires authorized_by")
        kinds = {COMMITMENT_SCHEMA: BAR_COMMITMENT_RECORD_KIND,
                 NOTICE_SCHEMA: BAR_NOTICE_RECORD_KIND, ROSTER_SCHEMA: BAR_ROSTER_RECORD_KIND}
        if not isinstance(entry, dict) or entry.get("schema") not in kinds:
            raise ValueError("record_bar_entry: not a bar commitment, notice or roster change")
        counterparty, seq = entry.get("counterparty"), entry.get("seq")
        if counterparty_problem(counterparty):
            raise ValueError(f"record_bar_entry: {counterparty_problem(counterparty)}")
        if entry_digest(entry) != entry.get("digest"):
            raise ValueError("record_bar_entry: the entry's digest does not match its body")
        pins = dict(bar_pinned_keys(counterparty), counterparty=counterparty)
        problem = pins_problem(pins)
        if problem:
            raise ValueError(f"record_bar_entry: BAD_PINS: {problem}")

        def next_entry_check(cursor) -> None:
            # Runs under the ledger's append lock, so two writers cannot both
            # pass it for the same position (RT-12).
            state, expected_seq, broken = self._bar_tail_with(cursor, counterparty, pins)
            if broken:
                raise ValueError(f"record_bar_entry: {broken}")
            expected_prev = state["prev"]
            if seq != expected_seq or entry.get("prev_digest") != expected_prev:
                raise ValueError(
                    f"record_bar_entry: not the next entry of {counterparty}'s bar chain "
                    f"(expected seq {expected_seq} after {expected_prev[:16]})")
            broken = check_entry(state, entry, expected_seq, pins)
            if broken:
                raise ValueError(f"record_bar_entry: {broken}")
        kind = kinds[entry["schema"]]
        identity = entry.get("lens_identity") or entry.get("to_identity") or counterparty
        return self._append_contract_row(
            record_kind=kind, cassette_version=str(identity),
            canonical_extra={"bar_counterparty": counterparty, "seq": seq, "entry": entry},
            finding=None, node="bar_signer",
            reason=f"{kind} {seq} for {counterparty}",
            cassette_hash=None, authorized_by=authorized_by,
            precheck=next_entry_check)

    def _bar_chain_with(self, cursor, counterparty: str) -> List[Dict[str, Any]]:
        return [entry for _, entry in self._bar_rows(cursor, counterparty)]

    def _bar_rows(self, cursor, counterparty: str, kinds: Tuple[str, ...] = BAR_RECORD_KINDS,
                  where: str = "TRUE", params: Tuple[Any, ...] = (),
                  newest: bool = False) -> List[Tuple[int, Dict[str, Any]]]:
        """(row id, entry) of the bar rows that count, oldest first, or only
        the newest one. A row signed by a key not held here counts when the
        entry inside it is one the pinned bar signer and twin signed."""
        from bar_proofs import entry_body, entry_digest, verify, witness_payload  # lazy: cold path

        def signed(entry):
            try:
                keys = bar_pinned_keys(counterparty)
            except ValueError:
                return False
            return (entry_digest(entry) == entry.get("digest")
                    and verify(entry_body(entry), entry.get("signer_sig"), keys["signer"])
                    and verify(witness_payload(entry), entry.get("witness_sig"), keys["witness"]))

        before, page = 2 ** 62, 8 if newest else None
        while True:
            # The ids first: a row judged before is not read again, and only what counts is.
            cursor.execute(
                "SELECT id FROM ledger_entries WHERE record_kind = ANY(%s) "  # nosec B608 (fixed text)
                f"AND data->>'bar_counterparty' = %s AND id < %s AND {where} ORDER BY id DESC LIMIT %s",
                (list(kinds), counterparty, before, *params, page))
            ids = [row[0] for row in cursor.fetchall()]
            verdicts = self._judged(cursor, ids)
            kept = whole_rows(cursor, "id = ANY(%s)", ([i for i in ids if verdicts[i][0] != NOT_OURS],))
            found = [(row["id"], row["data"]["entry"]) for row in kept
                     if isinstance(row["data"].get("entry"), dict)
                     and (verdicts[row["id"]][0] != UNKNOWN_KEY or signed(row["data"]["entry"]))]
            if found or not newest or not ids:
                return found[-1:] if newest else found
            before, page = ids[-1], 1000

    def _bar_tail_with(self, cursor, counterparty: str, pins: Dict[str, Any]) -> tuple:
        """The state check_entry leaves after the chain so far, the number of
        entries (the position of the next one), and the first problem found
        in the stored tail, or None. Read from the tail only (round 6, lock
        step): the last commitment, the roster in force at it, and the
        entries after it, which are notices and roster changes. Everything
        before the last commitment was checked when it was recorded, by this
        same step, so it is not read again."""
        from bar_proofs import check_entry, initial_state  # lazy: cold path
        found = self._bar_rows(cursor, counterparty, (BAR_COMMITMENT_RECORD_KIND,), newest=True)
        state, position, start = initial_state(), 0, 0
        if found:
            start, last = found[0]
            roster = last.get("roster")
            if roster is None:
                # a commitment may name no roster; the one in force is the last named
                earlier = self._bar_rows(cursor, counterparty, newest=True, params=(start,),
                                         where="id < %s AND data->'entry'->>'roster' IS NOT NULL")
                roster = earlier[0][1]["roster"] if earlier else None
            state = {"prev": last["digest"], "grid": last["grid"], "roster": roster,
                     "lens": last["lens_identity"], "last_row": last["last_row_id"]}
            position = last["seq"] + 1
        for _, entry in self._bar_rows(cursor, counterparty, where="id > %s", params=(start,)):
            broken = check_entry(state, entry, position, pins)
            if broken:
                return state, position, broken
            position += 1
        return state, position, None

    def _bar_heads_with(self, cursor, live_lenses: Any) -> Dict[str, Dict[str, Any]]:
        """{counterparty: {"seq", "digest"}} of the last bar chain entry of
        each counterparty a live lens identity names, for those with a chain."""
        if not isinstance(live_lenses, dict) or not live_lenses:
            return {}
        from regulatory_cassettes.binding_precedent import counterparty_of  # lazy: lens module
        heads: Dict[str, Dict[str, Any]] = {}
        for counterparty in sorted({counterparty_of(i) for i in live_lenses} - {None}):
            found = self._bar_rows(cursor, counterparty, newest=True)
            if found:
                entry = found[0][1]
                heads[counterparty] = {"seq": entry["seq"], "digest": entry["digest"]}
        return heads

    def _bar_not_current_with(self, cursor, counterparties: Any) -> List[str]:
        """The counterparties, of `counterparties`, with a binding approval
        under the lens in force that their last commitment does not hold:
        recorded after its last_row_id. A decision stamped now is judged
        against a bar that does not hold that approval (round 4, R4-4; owner
        decision 3(a)). Round 6 (R6-1, R6-2; Step 47): only the lens in force
        counts, since the watch is pinned and a commitment cannot name another
        lens, so an approval under another lens of the counterparty neither
        raises nor hides a flag. Round 6 (R6-4; Step 48): an approval counts
        when the bar counts it (precedent_transparency.implied_binding, the
        status and reason, not the recorded binding), with the bar-moving
        reasons the last commitment's signed grid holds. Report mode never
        blocks, so this is a flag on the decision, not a refusal."""
        from bar_proofs import lens_now  # lazy: cold path
        from precedent_transparency import implied_binding  # lazy: cold path
        stale: List[str] = []
        for counterparty in sorted(counterparties):
            found = self._bar_rows(cursor, counterparty, (BAR_COMMITMENT_RECORD_KIND,), newest=True)
            if not found:
                continue
            last_id, last = found[0]
            sealed_to = last.get("last_row_id")
            sealed_to = sealed_to if isinstance(sealed_to, int) else 0
            grid = last.get("grid")
            profile = {"bar_moving_reasons": (grid.get("bar_moving_reasons") or [])
                       if isinstance(grid, dict) else []}
            # The lens in force: the chain from its last commitment on, folded.
            lens = lens_now([entry for _, entry in self._bar_rows(
                cursor, counterparty, where="id >= %s", params=(last_id,))], counterparty)
            if lens is None:
                continue
            for row in whole_rows(cursor, "record_kind = 'governance_decision' AND id > %s "
                                          "AND decision_output->'live_lenses' ? %s", (sealed_to, lens)):
                lenses = (row["decision_output"] or {}).get("live_lenses")
                entry = lenses.get(lens) if isinstance(lenses, dict) else None
                if (isinstance(entry, dict) and entry.get("outcome") == "favourable"
                        and implied_binding(entry, profile) and self._less(cursor, [row])):
                    stale.append(counterparty)
                    break
        return stale

    def bar_chain(self, counterparty: str) -> List[Dict[str, Any]]:
        """Every bar chain entry for `counterparty`, in row order. Read-only."""
        conn = self.pool.getconn()
        try:
            chain = self._bar_chain_with(conn.cursor(), counterparty)
            conn.rollback()
        finally:
            self.pool.putconn(conn)
        return chain

    def floor_enforced_since(self, floor: str, certain: bool = False) -> Optional[int]:
        """The id of the floor_policy row from which `floor` is enforced on
        this chain now, or None when it is only reported. Read-only. A row
        this ledger did not write sets nothing, and one signed by a key not
        held here can raise a floor but never lower it. `certain`: only rows
        known to be this ledger's own."""
        conn = self.pool.getconn()
        try:
            cursor = conn.cursor()
            rows = self._less(cursor, self._rows_of_kind(cursor, FLOOR_POLICY_RECORD_KIND), (NOT_OURS,))
            verdicts = self._judged(cursor, rows)
            conn.rollback()
        finally:
            self.pool.putconn(conn)
        return floor_enforced_since(
            [row for row in rows if verdicts[row["id"]][0] != UNKNOWN_KEY
             or (not certain and _fields(row["data"]).get("level") != LEVEL_REPORT)], floor)

    def _refuse_replaced_key(self, cursor, key: SignetKey, record_kind: str) -> None:
        """No checker counts a row signed with a key another had replaced by
        then, so none is written. Raises SignerUnavailable, refused."""
        firsts = self._judge().signet_firsts(cursor)
        purpose = key.verifier.purpose_of(record_kind)
        current = key.current_key_id(purpose)
        later = {first: other for other, first in firsts.items()
                 if first > firsts.get(current, first) and key.verifier.key_purpose(other) == purpose}
        if later:
            raise SignerUnavailable(
                f"SIGNET signs rows with key {current}, which {later[min(later)]} replaced on this ledger at "
                f"row {min(later)}. A key that was replaced cannot come back: make a new one", refused=True)

    def _authorized_by_sig(self, cursor, authorized_by: Optional[str],
                           previous_hash: str,
                           record_kind: str,
                           content_prehash: Optional[str] = None,
                           entry: Optional[Dict[str, Any]] = None) -> Optional[str]:
        """Compute the keyed attestation for a row's authorized_by claim.

        ``entry`` is the row's canonical entry, complete but for the
        signature, for a writer that has not taken its pre-hash itself. Every
        row is signed over its content: a signature over the name and the
        place alone fits any other content put in that place.

        Returns the hex HMAC (a component holding ICEBERG_LEDGER_ATTESTATION_KEY
        wrote this claim and it has not changed since) or None when there is
        no claim or no key configured -- in which case the row is written with
        a NULL signature and is honestly unattested (D3/D4).

        When enforcement is ON (ICEBERG_LEDGER_REQUIRE_ATTESTATION) and a
        present authorized_by claim could not be signed, this refuses the
        write rather than record an unattested authorization claim. The
        ledger will not even start with enforcement on and no key (see
        __init__), so in practice this fires only if signing itself fails.

        This attests writer-authenticity and integrity of one string. It does
        NOT verify that the named party holds the authority claimed -- see
        governance/authorized_by_attestation.py.
        """
        key = attestation_key()
        if content_prehash is None and entry is not None:
            content_prehash = _content_prehash(entry)
        if authorized_by and isinstance(key, SignetKey):
            self._refuse_replaced_key(cursor, key, record_kind)
        sig = sign_authorized_by(authorized_by, previous_hash, record_kind,
                                 key, content_prehash)
        if authorized_by and enforcement_required() and not sig:
            raise RuntimeError(
                f"authorized_by attestation enforcement is on but no signature "
                f"was produced for the authorized_by claim on this "
                f"{record_kind} row. Refusing to record an unattested "
                f"authorization claim."
            )
        return sig

    def append(self, action_type: str, node: str, previous_value: float,
               applied_value: float, reason: str, data: Dict) -> bool:
        """Append entry to ledger (transaction).

        Hashes are computed internally -- callers cannot supply
        previous_hash/current_hash. A ledger that trusted a caller's
        own fingerprint would just be a table with a hash-shaped
        column, not a tamper-evident chain.

        An advisory lock, held for the transaction, serializes the
        read-last-entry / compute-next-hash / insert sequence, so two
        callers appending at nearly the same instant can't both read
        the same "last entry" and each honestly build a next link
        that only one of them should have won.
        """
        previous_value, applied_value = _stored_number(previous_value), _stored_number(applied_value)
        data = _stored(data, "data", "Ledger entry")

        conn = self.pool.getconn()
        try:
            cursor = conn.cursor()

            cursor.execute("SELECT pg_advisory_xact_lock(hashtext('ledger_entries'))")

            cursor.execute("""
                SELECT current_hash FROM ledger_entries
                ORDER BY id DESC LIMIT 1
            """)
            row = cursor.fetchone()
            previous_hash = row[0] if row else "genesis"

            canonical_entry = {
                "action_type": action_type,
                "node": node,
                "previous_value": previous_value,
                "applied_value": applied_value,
                "reason": reason,
                "data": data,
                "previous_hash": previous_hash,
            }
            current_hash = hashlib.sha256(
                json.dumps(canonical_entry, sort_keys=True, default=str).encode()
            ).hexdigest()

            cursor.execute("""
                INSERT INTO ledger_entries 
                (action_type, node, previous_value, applied_value, reason, 
                 previous_hash, current_hash, data)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """, (action_type, node, previous_value, applied_value, reason,
                  previous_hash, current_hash, json.dumps(data)))
            conn.commit()
            self._anchor_head(conn)
            return True
        except LedgerAnchorError:
            raise  # the row is saved; what failed is not this write
        except Exception as e:
            conn.rollback()
            print(f"Ledger append failed: {e}")
            return False
        finally:
            self.pool.putconn(conn)
    
    def _decision_block(self, cursor, record: GovernanceDecisionRecord) -> Optional[Tuple[str, str, str]]:
        """(reason, episode_id, existing_hash) when this decision may not be
        written, else None. Called with the ledger lock held, so the answer
        cannot change before the insert. A record with no episode id is not
        an episode decision and is never blocked here. UnvouchedRowError when
        the row in its place is one this ledger did not write: the database
        holds one row per place, so only a person can go on from there."""
        episode_id = record.input_data.get("episode_id")
        if not isinstance(episode_id, str) or not episode_id:
            return None
        if record.replaces_hash is None:
            cursor.execute(
                "SELECT current_hash, id FROM ledger_entries "
                "WHERE record_kind = 'governance_decision' "
                "AND input_data->>'episode_id' = %s AND replaces_hash IS NULL "
                "ORDER BY id LIMIT 1;", (episode_id,))
            reason = BLOCKED_DUPLICATE
        else:
            cursor.execute(
                "SELECT current_hash, id FROM ledger_entries "
                "WHERE record_kind = 'governance_decision' AND replaces_hash = %s "
                "ORDER BY id LIMIT 1;", (record.replaces_hash,))
            reason = BLOCKED_REPLACED
        row = cursor.fetchone()
        if row is None:
            return None
        answer, why = self._judged(cursor, [row[1]])[row[1]]
        if answer in (NOT_OURS, UNKNOWN_KEY):
            raise UnvouchedRowError(f"decision row {row[1]} stands where this decision goes, and it is not one "
                                    f"this ledger can say it wrote ({why}). Run scripts/verify_ledger.py")
        return reason, episode_id, row[0]

    def _record_blocked_attempt(self, conn, cursor, record: GovernanceDecisionRecord,
                                reason: str, episode_id: str,
                                existing_hash: str) -> "DecisionBlocked":
        """Chain a note that a decision write was refused, in the same
        transaction and under the same lock as the refusal, so the refusal
        and its note stand or fall together. A base row (the same canonical
        form append() writes), so every verifier already recomputes it; the
        detail rides in the hashed data. Never a new column."""
        cursor.execute("SELECT current_hash FROM ledger_entries ORDER BY id DESC LIMIT 1")
        head = cursor.fetchone()
        previous_hash = head[0] if head else "genesis"
        note = {
            "record_kind": BLOCKED_ATTEMPT_ACTION,
            "parameter_changed": False,
            "blocked_as": reason,
            "episode_id": episode_id,
            "existing_decision_hash": existing_hash,
            "attempted_replaces_hash": record.replaces_hash,
            "attempted_output": record.output,
        }
        note = json.loads(json.dumps(note, sort_keys=True, default=str))
        text = (f"decision write refused ({reason}) for episode {episode_id}; "
                f"the decision already on the chain is {existing_hash}")
        canonical_entry = {
            "action_type": BLOCKED_ATTEMPT_ACTION,
            "node": record.node,
            "previous_value": None,
            "applied_value": None,
            "reason": text,
            "data": note,
            "previous_hash": previous_hash,
        }
        current_hash = hashlib.sha256(
            json.dumps(canonical_entry, sort_keys=True, default=str).encode()
        ).hexdigest()
        cursor.execute("""
            INSERT INTO ledger_entries
            (action_type, node, previous_value, applied_value, reason,
             previous_hash, current_hash, data)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        """, (BLOCKED_ATTEMPT_ACTION, record.node, None, None, text,
              previous_hash, current_hash, json.dumps(note)))
        conn.commit()
        self._anchor_head(conn)
        return DecisionBlocked(reason=reason, episode_id=episode_id,
                               existing_hash=existing_hash, note_hash=current_hash)

    @staticmethod
    def _source_fault(statements: Any, episode_id: Any, digest: Any, bodies: List[Dict[str, Any]],
                      replaces_hash: Optional[str], node: Any) -> Optional[str]:
        """Why these statements are not the case given, or None."""
        answer, why = check_sources(
            {"input_data": {"episode_id": episode_id}, "replaces_hash": replaces_hash, "node": node, "decision_output": {
                "episode_digest": digest, RECORDED_EVENTS_KEY: [body["event_id"] for body in bodies],
                SOURCE_STATEMENTS_KEY: statements}}, bodies, attestation_keyset().signet)
        if answer != SOURCED:
            return why
        latest = max(envelope["statement"]["issued_at"] for envelope in statements)
        if latest > time.time() * 1000 + SOURCE_CLOCK_SKEW_MS:
            return f"a source statement is dated {latest}, which has not come yet"
        return None

    def _source_fault_on_chain(self, cursor, statements: Any, episode_id: Any,
                               replaces_hash: Optional[str]) -> Optional[str]:
        """The questions only the chain answers, asked under the lock a write holds."""
        required = self._judge().source_required(cursor)
        if not required and os.getenv("FORTRESS_ENV") == "production":
            return SOURCE_FLOOR_IN_PRODUCTION
        if statements is None:
            if required:
                return "this ledger records only a case its source signed, and no source signed this one"
            return None
        if replaces_hash:
            cursor.execute("SELECT input_data->>'episode_id' FROM ledger_entries WHERE current_hash = %s "
                           "AND record_kind = 'governance_decision'", (replaces_hash,))
            if cursor.fetchone() != (episode_id,):
                return "it replaces no earlier decision of this ledger about the same episode"
        said = whole_case({"decision_output": {SOURCE_STATEMENTS_KEY: statements}})
        return said and out_of_order(said, self._judge().last_statement(cursor, said))

    def source_required(self) -> bool:
        """Whether a person's signed row says that every case has to be signed by its source."""
        conn = self.pool.getconn()
        try:
            return self._judge().source_required(conn.cursor())
        finally:
            conn.rollback()
            self.pool.putconn(conn)

    def source_fault(self, statements: Any, episode_id: str, digest: str, events: List[Any],
                     replaces_hash: Optional[str] = None, node: Any = None) -> Optional[str]:
        """Why append_decision would refuse this case for want of its source's
        signature, or None. For a caller that wants to know before the work is
        done; append_decision asks again."""
        if statements is not None:
            fault = self._source_fault(statements, episode_id, digest,
                                       [event_v1_to_body(event) for event in events], replaces_hash, node)
            if fault:
                return fault
        conn = self.pool.getconn()
        try:
            fault = self._source_fault_on_chain(conn.cursor(), statements, episode_id, replaces_hash)
            conn.rollback()
            return fault
        finally:
            self.pool.putconn(conn)

    def append_decision(self, record: GovernanceDecisionRecord,
                       governance_params: Optional[Any] = None,
                       observed_events: "Optional[Any]" = None,
                       episode: "Optional[Any]" = None) -> "bool | DecisionBlocked":
        """Append one structured governance decision (transaction).

        MANDATORY CONSERVATION BOUNDARY, enforced here and not only in the
        harness: the ledger is the point of durability, so it is the one place
        no caller can route around. `episode` is the Episode the decision was
        judged from. When it is given, conservation.boundary verifies
        episode -> judgment before anything is written, and the decision is
        refused (ConservationBoundaryRejected, or RuntimeError if the check
        itself failed) if the kernel does not accept it. When it is absent the
        decision is refused with ValueError, because nothing can be verified
        without it, unless the dev-only override
        ICEBERG_LEDGER_CONSERVATION_DEV_OVERRIDE is set. The override only
        permits a missing episode; a given episode is always verified.

        TRIPWIRE: a decision without a cassette_version is an error,
        not a warning. The whole point of the record is "which policy
        governed this" -- a row that cannot answer that is refused
        before it ever touches the chain. Same for the policy snapshot
        itself.

        NEW: governance_params (GovernanceParameters from cassette_schema.py)
        is required. We serialize and hash the cassette at decision time
        so regulators can reconstruct it and prove it hasn't been changed.

        observed_events (optional): an iterable of EventV1 (event_v1.py) --
        the raw observations this decision was assembled from. When given,
        each event is written as its own observed_event row IN THE SAME
        TRANSACTION AND UNDER THE SAME ADVISORY LOCK as the decision, chained
        immediately AFTER the decision row (decision.current_hash -> event 1
        -> event 2 -> ...). Chain position is not chronology: the
        observations happened first, but the decision row references them by
        id in input_data and the rows carry occurred_at. Default None keeps
        every existing caller a no-op. A decision either commits with all its
        events or not at all -- a half-written stream is never left behind.

        All forensic fields are inside the canonical form that gets
        hashed, so editing any of them after the fact breaks the chain.
        """

        if not isinstance(record, GovernanceDecisionRecord):
            raise TypeError(
                f"append_decision requires GovernanceDecisionRecord, got {type(record).__name__}"
            )
        if not record.cassette_version or not isinstance(record.cassette_version, str):
            raise ValueError(
                "Governance decision rejected: cassette_version is required on every "
                "decision record (ledger tripwire -- no decision may be recorded "
                "without the policy version that governed it)"
            )
        if not isinstance(record.policy_parameters, dict) or not record.policy_parameters:
            raise ValueError(
                "Governance decision rejected: policy_parameters snapshot is required "
                "(the record must carry the parameters that governed it)"
            )
        if not isinstance(record.input_data, dict):
            raise ValueError("Governance decision rejected: input_data must be a dict")
        if not isinstance(record.output, dict) or not record.output:
            raise ValueError("Governance decision rejected: output must be a non-empty dict")

        # TACK Layer 5: bind the verdict to what it judged. The digest is the
        # CNS canonical digest of input_data exactly as it will be stored,
        # computed by the writer and never taken from the record. cns.gate
        # refuses NaN, the infinities and any type it cannot encode
        # unambiguously. That refusal is a defect in the gate that produced
        # the input, so the write is refused here, before any row is
        # written, rather than papered over with a digest of something else.
        # A JSON round trip is not what the witness reads back: jsonb
        # rewrites some values and refuses others (see jsonb_unfaithful), so
        # those are refused next, for the same reason. The same holds for
        # every jsonb field the content hash covers, so all four are taken
        # in their stored form here, before the conservation boundary or the
        # hash sees them. The digest is unchanged by that: the one value the
        # stored form rewrites, -0.0, CNS already encodes as 0.0.
        try:
            stored_input = json.loads(json.dumps(record.input_data))
            subject_digest = cns_subject_digest(stored_input)
            if not re.fullmatch(r"[0-9a-f]{64}", str(subject_digest)):
                # it would be on the chain for good, and no verifier could agree with it
                raise TypeError("CNS returned something that is not a digest")
        except (TypeError, ValueError) as exc:
            raise ValueError(
                "Governance decision rejected: input_data is not canonically "
                f"encodable, so the verdict cannot be bound to it ({exc})"
            ) from exc
        record = dataclasses.replace(
            record, previous_value=_stored_number(record.previous_value),
            applied_value=_stored_number(record.applied_value))
        record = dataclasses.replace(
            record,
            input_data=jsonb_stored_form(record.input_data, "input_data"),
            policy_parameters=jsonb_stored_form(
                record.policy_parameters, "policy_parameters"),
            output=jsonb_stored_form(record.output, "output"),
            ai_cost=(jsonb_stored_form(record.ai_cost, "ai_cost")
                     if record.ai_cost else record.ai_cost))

        # The gate identity rides inside the hashed output mapping, not in
        # a column: which gate judged, at which end, and what it said in the
        # CNS vocabulary. A cassette judges produced input, so the position
        # is OMEGA. A caller-supplied "gate" entry is refused rather than
        # overwritten: the ledger, not the agent, names the gate.
        if "gate" in record.output:
            raise ValueError(
                "Governance decision rejected: output already carries a "
                "'gate' entry; the ledger records the gate identity itself")
        # The bar heads are stamped below, under the append lock, by the
        # ledger; a caller-supplied entry is refused for the same reason as
        # "gate" above (Precedent Transparency, RT-1).
        for stamped in ("bar_heads", "bar_not_current"):
            if stamped in record.output:
                raise ValueError(
                    f"Governance decision rejected: output already carries a "
                    f"'{stamped}' entry; the ledger records the bar heads itself")
        for stamped in (DECISION_READING_KEY, SUBMISSION_JOB_ID_KEY, RECORDED_EVENTS_KEY,
                        RECORDED_EVENT_DIGESTS_KEY, SOURCE_STATEMENTS_KEY, SOURCE_RECEIVED_AT_KEY):
            if stamped in record.output:
                raise ValueError(
                    f"Governance decision rejected: output already carries a "
                    f"'{stamped}' entry; the ledger records it itself")
        # One decision, one reading: an output the gate and a truthiness
        # reader would see differently is refused rather than resolved by
        # key order (see canonical_fields.declaration_fault).
        fault = declaration_fault(record.output)
        if fault:
            raise ValueError(f"Governance decision rejected: {fault}")
        output = dict(record.output)
        output["gate"] = gate_record(record.output, record.cassette_version)
        output[DECISION_READING_KEY] = DECISION_READING_GATE
        # Which submission this row answers for, where its episode_id does not
        # say (twin_custody.hashed_job_id reads it).
        job_id, episode_id = _current_job_id.get(), record.input_data.get("episode_id")
        if job_id and episode_id and (record.replaces_hash or job_id != episode_id):
            output[SUBMISSION_JOB_ID_KEY] = job_id

        # observed_events: validate the whole batch BEFORE the transaction
        # opens, same fail-early posture as the record checks above. One bad
        # event rejects the decision -- a governed call whose observation
        # stream will not validate is a finding, not something to silently
        # record half of.
        event_bodies: List[Dict[str, Any]] = []
        if observed_events:
            from event_v1 import validate_event  # lazy: keeps the cold path clean
            events_list = list(observed_events)
            seen_ids: set = set()
            episode_ids: set = set()
            for ev in events_list:
                validate_event(ev)
                if ev.event_id in seen_ids:
                    raise ValueError(
                        f"Governance decision rejected: duplicate observed event_id "
                        f"{ev.event_id!r} in this batch"
                    )
                seen_ids.add(ev.event_id)
                episode_ids.add(ev.episode_id)
                event_bodies.append(jsonb_stored_form(
                    event_v1_to_body(ev), f"observed event {ev.event_id!r}"))
            if len(episode_ids) > 1:
                raise ValueError(
                    f"Governance decision rejected: observed_events span multiple "
                    f"episodes {sorted(episode_ids)!r} -- one decision's stream is "
                    f"one episode"
                )
            output[RECORDED_EVENTS_KEY] = [body["event_id"] for body in event_bodies]
            output[RECORDED_EVENT_DIGESTS_KEY] = [observed_event_digest(body) for body in event_bodies]

        # Who signed the case this decision rests on. Held to it here, before
        # anything is written, by the check every verifier makes.
        statements = _current_statements.get()
        if statements is not None:
            fault = self._source_fault(statements, episode_id, output.get("episode_digest"), event_bodies,
                                       record.replaces_hash, record.node)
            if fault:
                raise SourceRefused(f"Governance decision rejected: {fault}")
            output[SOURCE_STATEMENTS_KEY] = jsonb_stored_form(statements, "source_statements")
            output[SOURCE_RECEIVED_AT_KEY] = int(time.time() * 1000)

        # MANDATORY CONSERVATION BOUNDARY (see the docstring). Fail-closed and
        # before any connection is taken: no durable state without verification.
        if episode is not None:
            from conservation.boundary import (  # lazy: keeps the cold path clean
                verify_governed_decision,
                ConservationBoundaryRejected,
            )
            try:
                if event_bodies:
                    verify_governed_decision(episode, record, observed_events=events_list)
                else:
                    verify_governed_decision(episode, record)
            except ConservationBoundaryRejected:
                raise
            except Exception as exc:
                raise RuntimeError(
                    f"Conservation boundary failed, decision not persisted: {exc}"
                ) from exc
        elif not conservation_boundary_waived():
            raise ValueError(
                "Governance decision rejected: no episode was supplied, so the "
                "conservation boundary cannot verify it, and the boundary is "
                "mandatory at the ledger (pass episode=; the only exception is "
                f"{ENV_CONSERVATION_DEV_OVERRIDE}, for development machines)")

        # NEW: Capture cassette snapshot for forensic reconstruction
        cassette_snapshot = None
        cassette_hash = None

        if governance_params is not None:
            if serialize_cassette_for_ledger is None:
                raise RuntimeError(
                    "cassette_forensics module not available; "
                    "cannot capture cassette snapshot"
                )
            cassette_snapshot = serialize_cassette_for_ledger(governance_params)
            cassette_hash = compute_cassette_hash(cassette_snapshot)
        else:
            # Warnings only if governance_params explicitly None;
            # migration allows pre-snapshot decisions to coexist
            pass

        conn = self.pool.getconn()
        try:
            cursor = conn.cursor()

            # Fail-closed, same posture as supersede_decision's existence
            # check: a replaces_hash naming a decision that isn't actually on
            # the chain is refused BEFORE this row is appended, never
            # recorded as if the claim were verified. Checked inside the
            # same transaction/connection as the insert below so there is no
            # window for the referenced row to vanish between the check and
            # the write (this table is append-only, so it can't be edited
            # out from under us, but a consistent read is still the honest
            # thing to do here).
            if record.replaces_hash:
                if self._decision_to_act_on(cursor, "current_hash = %s", record.replaces_hash) is None:
                    conn.rollback()
                    raise ValueError(
                        f"Governance decision rejected: replaces_hash "
                        f"{record.replaces_hash!r} does not match any "
                        f"governance_decision on the chain -- a replacement "
                        f"link must reference a real prior decision, never "
                        f"an unverifiable claim"
                    )

            cursor.execute("SELECT pg_advisory_xact_lock(hashtext('ledger_entries'))")

            # One original decision per episode, and each decision replaced
            # once. The worker's episode_decision_exists() pre-check runs
            # outside this lock, so two workers can both pass it; the check
            # that counts is this one, made under the lock the write holds.
            blocked = self._decision_block(cursor, record)
            if blocked is not None:
                return self._record_blocked_attempt(conn, cursor, record, *blocked)
            fault = self._source_fault_on_chain(cursor, statements, episode_id, record.replaces_hash)
            if fault:
                raise SourceRefused(f"Governance decision rejected: {fault}")

            # Precedent Transparency (RT-1): for each counterparty whose
            # lens screened this decision and that has a bar chain, the last
            # entry of that chain now, read under the lock so no bar entry
            # can land between this read and this row. It rides in the
            # hashed output, so the decided person's receipt carries the bar
            # their decision was made against, and a slip must use it.
            bar_heads = self._bar_heads_with(cursor, output.get("live_lenses"))
            if bar_heads:
                output["bar_heads"] = bar_heads
                stale = self._bar_not_current_with(cursor, bar_heads)
                if stale:
                    output["bar_not_current"] = stale

            cursor.execute("""
                SELECT current_hash FROM ledger_entries
                ORDER BY id DESC LIMIT 1
            """)
            row = cursor.fetchone()
            previous_hash = row[0] if row else "genesis"

            data = {
                "record_kind": "governance_decision",
                "parameter_changed": bool(record.parameter_changed),
            }

            canonical_entry = {
                "record_kind": "governance_decision",
                "action_type": record.action_type,
                "node": record.node,
                "cassette_version": record.cassette_version,
                "input_data": record.input_data,
                "policy_parameters": record.policy_parameters,
                "reasoning": record.reasoning,
                "output": output,
                "previous_value": record.previous_value,
                "applied_value": record.applied_value,
                "parameter_changed": bool(record.parameter_changed),
                "previous_hash": previous_hash,
            }

            # Optional hashed fields (cassette_hash + Phase-2 fields) enter
            # the canonical form ONLY when present, via the one contract the
            # twin's recompute_current_hash also uses -- so old rows (all
            # fields NULL) hash exactly as before and stay verifiable, and
            # writer/witness cannot drift. cassette_hash is computed above
            # from governance_params; the rest ride on the record.
            optional_source = {
                "cassette_hash": cassette_hash,
                "cassette_code_hash": record.cassette_code_hash,
                "model_identity": record.model_identity,
                "authorized_by": record.authorized_by,
                "supersedes_hash": record.supersedes_hash,
                "outcome_obligation": record.outcome_obligation,
                "replaces_hash": record.replaces_hash,
                "ai_cost": record.ai_cost,
                "subject_digest": subject_digest,
                # Reserved for TACK Layer 1. Never read from the record or
                # the request: the writer derives it (see
                # authorized_by_attestation.derive_shuffle_seed) or leaves
                # the field absent, and today no chain is shuffled.
                "shuffle_seed": None,
            }
            apply_optional_hashed_fields(canonical_entry, optional_source)

            # abv3: the signature covers the content pre-hash, the canonical
            # entry as it stands with every other field in place and before
            # the signature itself joins it. Signed last, applied last, so
            # the row never contains a signature over itself.
            authorized_by_sig = self._authorized_by_sig(
                cursor, record.authorized_by, previous_hash, "governance_decision",
                content_prehash=_content_prehash(canonical_entry))
            apply_optional_hashed_fields(
                canonical_entry, {_AUTHORIZED_BY_SIG_FIELD: authorized_by_sig})

            current_hash = hashlib.sha256(
                json.dumps(canonical_entry, sort_keys=True, default=str).encode()
            ).hexdigest()

            cursor.execute("""
                INSERT INTO ledger_entries
                (action_type, node, previous_value, applied_value, reason,
                 previous_hash, current_hash, data,
                 record_kind, cassette_version, input_data, policy_parameters,
                 decision_output, cassette_snapshot, cassette_hash, call_sid,
                 cassette_code_hash, model_identity, authorized_by,
                 supersedes_id, supersedes_hash, outcome_obligation, replaces_hash,
                 ai_cost, authorized_by_sig, subject_digest, shuffle_seed)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
                        %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """, (record.action_type, record.node, record.previous_value,
                  record.applied_value, record.reasoning,
                  previous_hash, current_hash, json.dumps(data),
                  "governance_decision", record.cassette_version,
                  json.dumps(record.input_data),
                  json.dumps(record.policy_parameters),
                  json.dumps(output),
                  json.dumps(cassette_snapshot) if cassette_snapshot else None,
                  cassette_hash,
                  record.input_data.get("call_sid"),
                  record.cassette_code_hash, record.model_identity,
                  record.authorized_by,
                  getattr(record, "supersedes_id", None), record.supersedes_hash,
                  record.outcome_obligation, record.replaces_hash,
                  json.dumps(record.ai_cost) if record.ai_cost else None,
                  authorized_by_sig, subject_digest, None))

            # observed_event rows: chained after the decision row, still
            # inside this transaction and still holding the advisory lock, so
            # the decision and its whole observation stream commit together
            # or not at all. Each row hashes a FIXED canonical form (no
            # optional fields -- every observed_event row is new) via the
            # shared observed_event_canonical the verifier and witness use.
            event_prev = current_hash
            for body in event_bodies:
                ev_canonical = observed_event_canonical(body, event_prev)
                ev_hash = hashlib.sha256(
                    json.dumps(ev_canonical, sort_keys=True, default=str).encode()
                ).hexdigest()
                cursor.execute("""
                    INSERT INTO ledger_entries
                    (action_type, node, reason, previous_hash, current_hash,
                     data, record_kind, input_data)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """, (
                    body["kind"], body["episode_id"],
                    f"observed_event {body['event_id']} "
                    f"({body['provenance']}) for episode {body['episode_id']}",
                    event_prev, ev_hash,
                    json.dumps({"record_kind": "observed_event",
                                "parameter_changed": False}),
                    "observed_event", json.dumps(body),
                ))
                event_prev = ev_hash

            conn.commit()
            self._anchor_head(conn)
            return True
        except Exception:
            conn.rollback()
            raise
        finally:
            self.pool.putconn(conn)

    def _standing_binding(self, cursor, cassette_version: str
                          ) -> Tuple[Optional[Dict[str, Any]], bool]:
        """The binding that holds for a version, and whether its signing key is
        unknown here: the first one, leaving out any that this ledger provably
        did not write.

        Provably: it comes after signing began, and it has no name, no
        signature, a signature a held key contradicts, or one copied from
        another row in the same place. Counting one would let
        whoever may insert a row claim a label and keep the service from
        starting. A key not held here proves nothing (it may be ours, rotated
        out and not listed), and leaving out a real binding would let changed
        content take its label, so that row still counts. A row left out stays
        on the chain, and verify_chain reports it for good.
        """
        signed_from = self._bindings_signed_from(cursor)
        rows = self._rows_of_kind(cursor, "cassette_binding", cassette_version)
        verdicts = self._judged(cursor, rows)
        for row in rows:
            answer, why = verdicts[row["id"]]
            if signed_from is not None and row["id"] > signed_from and answer == NOT_OURS:
                _log.error("SECURITY: cassette binding %s for %s was not written by this ledger "
                           "(%s) and is not counted; run verify_chain", row["id"],
                           cassette_version, why)
                continue
            return row, answer == UNKNOWN_KEY
        return None, False

    def bind_cassette_version(self, cassette_version: str, cassette_hash: str,
                              cassette_code_hash: Optional[str] = None,
                              authorized_by: Optional[str] = None) -> Dict[str, Any]:
        """Item 2: content-bind a cassette_version to its hashes, in the chain.

        The problem: cassette_version ("domain:name:version") is a self-asserted
        label. An operator could change the cassette's parameters or code without
        changing the string, and historical queries by version would silently
        return rows governed by different content.

        The fix, WITHOUT a second source of truth: the binding lives in the
        ledger itself as a `cassette_binding` chain row. The FIRST time a version
        is bound, its (cassette_hash, cassette_code_hash) is committed into the
        hash chain. Any later bind of the SAME version with DIFFERENT hashes is
        refused loud -- the version string is now a commitment, not a claim.
        Because the registry IS the chain, there is no sidecar table or file that
        could disagree with the ledger (preserves cassette-as-single-source).

        Idempotent: re-binding a version with identical hashes returns the
        existing binding and appends nothing.

        Returns {"status": "created"|"exists", "cassette_version", "cassette_hash",
        "cassette_code_hash", "current_hash"|"existing_hash"}.

        Raises ValueError on a content-mismatch (same version, changed hashes) --
        this is the tripwire the whole item exists to trip. Legitimate content
        changes require a NEW version string; silent content changes are refused.

        Where rows are signed, so is every binding, under BINDING_SERVICE when
        the caller names no one, and the first call on a chain records that
        this has begun (_require_signed_bindings).
        """
        if not cassette_version or not isinstance(cassette_version, str):
            raise ValueError("bind_cassette_version requires a non-empty version string")
        if not cassette_hash or not isinstance(cassette_hash, str):
            raise ValueError("bind_cassette_version requires a cassette_hash")
        self._require_signed_bindings()
        if not authorized_by and attestation_key() is not None:
            authorized_by = BINDING_SERVICE

        conn = self.pool.getconn()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT pg_advisory_xact_lock(hashtext('ledger_entries'))")

            # Existing binding for this version?
            existing, unknown_key = self._standing_binding(cursor, cassette_version)
            if existing is not None:
                ex_hash, ex_code_hash, ex_current = (
                    existing["cassette_hash"], existing["cassette_code_hash"],
                    existing["current_hash"])
                # Content-mismatch tripwire: same label, different content.
                # Code-hash floor: once a version is bound WITH a code hash,
                # a later load that presents none is a conflict too. It used
                # to be skipped, which let the code check be switched off
                # by simply not sending the hash. A version first bound
                # without a code hash still accepts any (nothing was
                # committed to compare against).
                if ex_hash != cassette_hash or (
                    ex_code_hash is not None
                    and ex_code_hash != cassette_code_hash
                ):
                    conn.rollback()
                    raise ValueError(
                        f"Cassette version binding conflict for '{cassette_version}': "
                        f"already bound to cassette_hash={ex_hash} "
                        f"code_hash={ex_code_hash}, but load presents "
                        f"cassette_hash={cassette_hash} code_hash={cassette_code_hash}. "
                        "A version string is a content commitment -- changed content "
                        "requires a new version, not a silent re-bind."
                        + (f" Entry {existing['id']} is signed by a key this ledger does not "
                           "hold. If the key was yours, add it to the previous or retired "
                           "keys; if not, the row was not written here: keep it as evidence "
                           "and use a new version." if unknown_key else "")
                    )
                conn.commit()
                return {
                    "status": "exists",
                    "cassette_version": cassette_version,
                    "cassette_hash": ex_hash,
                    "cassette_code_hash": ex_code_hash,
                    "existing_hash": ex_current,
                }

            # New binding -> append a chain row.
            cursor.execute("""
                SELECT current_hash FROM ledger_entries ORDER BY id DESC LIMIT 1
            """)
            row = cursor.fetchone()
            previous_hash = row[0] if row else "genesis"

            canonical_entry = {
                "record_kind": "cassette_binding",
                "cassette_version": cassette_version,
                "previous_hash": previous_hash,
            }
            # cassette_hash + cassette_code_hash enter the hash via the SAME
            # shared contract used by decisions -- so a binding row's integrity
            # recomputes identically on the twin.
            apply_optional_hashed_fields(canonical_entry, {
                "cassette_hash": cassette_hash,
                "cassette_code_hash": cassette_code_hash,
                "authorized_by": authorized_by,
            })
            # abv3, as on a decision: the signature covers the version and its
            # hashes, so it cannot be copied onto a binding of other content.
            authorized_by_sig = self._authorized_by_sig(
                cursor, authorized_by, previous_hash, "cassette_binding",
                content_prehash=_content_prehash(canonical_entry))
            apply_optional_hashed_fields(
                canonical_entry, {_AUTHORIZED_BY_SIG_FIELD: authorized_by_sig})
            current_hash = hashlib.sha256(
                json.dumps(canonical_entry, sort_keys=True, default=str).encode()
            ).hexdigest()

            data = {"record_kind": "cassette_binding", "parameter_changed": False}
            cursor.execute("""
                INSERT INTO ledger_entries
                (action_type, node, previous_value, applied_value, reason,
                 previous_hash, current_hash, data,
                 record_kind, cassette_version, cassette_hash, cassette_code_hash,
                 authorized_by, authorized_by_sig)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """, ("cassette_binding", cassette_version, 0.0, 0.0,
                  "cassette version->content binding",
                  previous_hash, current_hash, json.dumps(data),
                  "cassette_binding", cassette_version, cassette_hash,
                  cassette_code_hash, authorized_by, authorized_by_sig))
            conn.commit()
            self._anchor_head(conn)
            return {
                "status": "created",
                "cassette_version": cassette_version,
                "cassette_hash": cassette_hash,
                "cassette_code_hash": cassette_code_hash,
                "current_hash": current_hash,
            }
        except Exception:
            conn.rollback()
            raise
        finally:
            self.pool.putconn(conn)

    # ------------------------------------------------------------------
    # Regulatory-cassette events (lens insertion / removal / disclosure)
    # ------------------------------------------------------------------

    _REGULATORY_CASSETTE_EVENTS = (
        "regulatory_cassette_inserted",
        "regulatory_cassette_removed",
    )

    def record_regulatory_cassette_event(self, event: str, cassette_version: str,
                                         cassette_hash: str,
                                         cassette_code_hash: Optional[str],
                                         mode: str, regulation: str,
                                         authorized_by: str) -> Dict[str, Any]:
        """Record a regulatory lens's insertion or removal as a
        FIRST-CLASS hash-chained event.

        A regulatory cassette is an auditor-inserted lens (see
        regulatory_cassette_interface); "when was the CFPB lens
        active, in which mode, inserted by whom, with what content
        hash" must be a direct ledger query -- not an inference from
        the generic authorized_by field on some other row. So
        insertion/removal get their own record_kind on the SAME chain
        as every other event (no parallel logging path), hashed
        through the same shared optional-field contract
        (canonical_fields) the writer, verify_chain, and the twin all
        use. The authorized_by COLUMN still stores who acted -- that
        is what the column is for -- but the event stands as its own
        queryable row, which is what "first-class" means here.

        mode and regulation live inside the canonical form (and the
        data JSONB, from which verification reconstructs them):
        whether a lens sat read-only or live in the decision path is
        exactly the kind of fact tampering would want to change.
        """
        if event not in self._REGULATORY_CASSETTE_EVENTS:
            raise ValueError(
                f"Unknown regulatory cassette event '{event}'; known: "
                f"{list(self._REGULATORY_CASSETTE_EVENTS)}"
            )
        if not cassette_version or not isinstance(cassette_version, str):
            raise ValueError("record_regulatory_cassette_event requires a "
                             "non-empty cassette_version")
        if not cassette_hash or not isinstance(cassette_hash, str):
            raise ValueError("record_regulatory_cassette_event requires a "
                             "cassette_hash (lens insertion without a content "
                             "hash is an unevidenced insertion)")
        if mode not in ("observer", "live"):
            raise ValueError(f"mode must be 'observer' or 'live', got {mode!r}")
        if not regulation or not str(regulation).strip():
            raise ValueError("record_regulatory_cassette_event requires the "
                             "regulation the lens claims to check")
        if not authorized_by or not str(authorized_by).strip():
            raise ValueError("record_regulatory_cassette_event requires "
                             "authorized_by: an anonymous lens insertion is "
                             "exactly the record an examiner cannot accept")

        conn = self.pool.getconn()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT pg_advisory_xact_lock(hashtext('ledger_entries'))")
            cursor.execute("""
                SELECT current_hash FROM ledger_entries ORDER BY id DESC LIMIT 1
            """)
            row = cursor.fetchone()
            previous_hash = row[0] if row else "genesis"

            canonical_entry = {
                "record_kind": event,
                "cassette_version": cassette_version,
                "mode": mode,
                "regulation": str(regulation),
                "previous_hash": previous_hash,
            }
            apply_optional_hashed_fields(canonical_entry, {
                "cassette_hash": cassette_hash,
                "cassette_code_hash": cassette_code_hash,
                "authorized_by": authorized_by,
            })
            authorized_by_sig = self._authorized_by_sig(
                cursor, authorized_by, previous_hash, event, entry=canonical_entry)
            apply_optional_hashed_fields(
                canonical_entry, {_AUTHORIZED_BY_SIG_FIELD: authorized_by_sig})
            current_hash = hashlib.sha256(
                json.dumps(canonical_entry, sort_keys=True, default=str).encode()
            ).hexdigest()

            # mode + regulation are stored in data so verify_chain and
            # the twin can rebuild the exact canonical form from the row.
            data = {"record_kind": event, "mode": mode,
                    "regulation": str(regulation), "parameter_changed": False}
            verb = "inserted" if event.endswith("inserted") else "removed"
            cursor.execute("""
                INSERT INTO ledger_entries
                (action_type, node, previous_value, applied_value, reason,
                 previous_hash, current_hash, data,
                 record_kind, cassette_version, cassette_hash, cassette_code_hash,
                 authorized_by, authorized_by_sig)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """, (event, str(regulation)[:100], 0.0, 0.0,
                  f"regulatory lens {verb} ({mode} mode)",
                  previous_hash, current_hash, json.dumps(data),
                  event, cassette_version, cassette_hash,
                  cassette_code_hash, authorized_by, authorized_by_sig))
            conn.commit()
            self._anchor_head(conn)
            return {
                "status": "created",
                "event": event,
                "cassette_version": cassette_version,
                "mode": mode,
                "regulation": str(regulation),
                "cassette_hash": cassette_hash,
                "current_hash": current_hash,
            }
        except Exception:
            conn.rollback()
            raise
        finally:
            self.pool.putconn(conn)

    def record_regulatory_disclosure(self, cassette_version: str, regulation: str,
                                     check: str, action: str, subject_id: str,
                                     finding: Dict[str, Any],
                                     cassette_hash: Optional[str] = None,
                                     authorized_by: Optional[str] = None
                                     ) -> Dict[str, Any]:
        """Record that a LIVE regulatory lens flagged/blocked a decision
        -- the disclosure event itself.

        THE safeguard of the regulatory framework: any time a live lens
        causes a flag, block, or (if ever built) adjustment, THAT
        ACTION is written to the chain naming which regulation and
        which specific check triggered it, before the action takes
        effect (regulatory_deck calls this first and does not catch
        failures). Undisclosed compliance-driven steering of outputs
        is the failure mode this event type exists to make structurally
        impossible -- the same conduct the FTC's July 2026 Section 5
        proposal treats as potentially deceptive. There is no silent
        path and no parallel log: this is a chain row like every other.

        The full finding body (JSON-safe, from RegulatoryFinding.as_dict)
        is stored in decision_output and included in the canonical hash
        -- the evidence an examiner reads is the evidence the chain
        protects. It is normalized through a JSON round-trip before
        hashing so the bytes hashed at write time are exactly the bytes
        recomputed from the JSONB column at verify time.
        """
        if not cassette_version or not isinstance(cassette_version, str):
            raise ValueError("record_regulatory_disclosure requires cassette_version")
        if not regulation or not str(regulation).strip():
            raise ValueError("record_regulatory_disclosure requires the regulation")
        if not check or not str(check).strip():
            raise ValueError("record_regulatory_disclosure requires the specific "
                             "check that triggered -- 'something fired' is not a "
                             "disclosure")
        if action not in ("flag", "block", "adjust"):
            raise ValueError(f"action must be 'flag', 'block', or 'adjust', "
                             f"got {action!r}")
        if not subject_id or not str(subject_id).strip():
            raise ValueError("record_regulatory_disclosure requires the subject "
                             "(episode/decision id) the action applies to")
        if not isinstance(finding, dict):
            raise ValueError("record_regulatory_disclosure requires the finding "
                             "body as a dict")
        # Normalize NOW so write-time hash bytes == verify-time hash
        # bytes after the JSONB round-trip (tuples->lists, etc).
        finding = _stored(finding, "finding", "Ledger row")
        if not authorized_by and attestation_key() is not None:
            authorized_by = EVIDENCE_SERVICE + "regulatory_disclosure"

        conn = self.pool.getconn()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT pg_advisory_xact_lock(hashtext('ledger_entries'))")
            # A job can be delivered more than once and its findings are
            # written before its decision, so the same finding on the same
            # subject by the same lens is recorded once. A forged one does
            # not stand in for it, or it could keep the real one off the chain.
            cursor.execute(
                f"SELECT {', '.join(SHIPPED_COLUMNS)} FROM ledger_entries "  # nosec B608 (fixed names)
                """
                WHERE record_kind = 'regulatory_disclosure'
                  AND data->>'subject' = %s AND data->>'check' = %s
                  AND data->>'action' = %s AND data->>'regulation' = %s
                  AND cassette_version = %s AND decision_output = %s::jsonb
                ORDER BY id
            """, (str(subject_id), str(check), action, str(regulation),
                  cassette_version, json.dumps(finding)))
            recorded = self._evidence_that_counts(
                cursor, [dict(zip(SHIPPED_COLUMNS, r)) for r in cursor.fetchall()])
            if recorded:
                conn.rollback()
                return {
                    "status": "already_recorded",
                    "cassette_version": cassette_version,
                    "regulation": str(regulation),
                    "check": str(check),
                    "action": action,
                    "subject": str(subject_id),
                    "current_hash": recorded[0]["current_hash"],
                }
            cursor.execute("""
                SELECT current_hash FROM ledger_entries ORDER BY id DESC LIMIT 1
            """)
            row = cursor.fetchone()
            previous_hash = row[0] if row else "genesis"

            canonical_entry = {
                "record_kind": "regulatory_disclosure",
                "cassette_version": cassette_version,
                "regulation": str(regulation),
                "check": str(check),
                "action": action,
                "subject": str(subject_id),
                "finding": finding,
                "previous_hash": previous_hash,
            }
            apply_optional_hashed_fields(canonical_entry, {
                "cassette_hash": cassette_hash,
                "authorized_by": authorized_by,
            })
            authorized_by_sig = self._authorized_by_sig(
                cursor, authorized_by, previous_hash, "regulatory_disclosure",
                content_prehash=_content_prehash(canonical_entry))
            apply_optional_hashed_fields(
                canonical_entry, {_AUTHORIZED_BY_SIG_FIELD: authorized_by_sig})
            current_hash = hashlib.sha256(
                json.dumps(canonical_entry, sort_keys=True, default=str).encode()
            ).hexdigest()

            data = {"record_kind": "regulatory_disclosure",
                    "regulation": str(regulation), "check": str(check),
                    "action": action, "subject": str(subject_id),
                    "parameter_changed": False}
            cursor.execute("""
                INSERT INTO ledger_entries
                (action_type, node, previous_value, applied_value, reason,
                 previous_hash, current_hash, data,
                 record_kind, cassette_version, decision_output, cassette_hash,
                 authorized_by, authorized_by_sig)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """, ("regulatory_disclosure", str(check)[:100], 0.0, 0.0,
                  f"regulatory lens {action}: {check} ({str(regulation)[:120]})",
                  previous_hash, current_hash, json.dumps(data),
                  "regulatory_disclosure", cassette_version,
                  json.dumps(finding), cassette_hash, authorized_by,
                  authorized_by_sig))
            conn.commit()
            self._anchor_head(conn)
            return {
                "status": "created",
                "cassette_version": cassette_version,
                "regulation": str(regulation),
                "check": str(check),
                "action": action,
                "subject": str(subject_id),
                "current_hash": current_hash,
            }
        except Exception:
            conn.rollback()
            raise
        finally:
            self.pool.putconn(conn)

    def record_recommendation_shadow_run(
            self, recommendation_kind: str, subject: str, cassette_version: str,
            inputs: Dict[str, Any], recommendation: Dict[str, Any],
            authorized_by: Optional[str] = None) -> Dict[str, Any]:
        """Record one AI-generated recommendation in SHADOW MODE.

        Wm's 'recommendation impact testing' roadmap item (2026-07-31),
        scoped to predictive-accuracy measurement: this NEVER causes
        anything to be acted on -- it exists purely so a later pass
        (record_recommendation_shadow_score) can compare `recommendation`'s
        predicted values against what actually happened and score the
        AI's predictive accuracy. Scoped this way, rather than true A/B
        impact testing, because none of the three recommendation methods
        this covers (decide_healing_bounds, decide_queue_reordering;
        decide_staffing_adjustment deliberately excluded, see
        recommendation_impact.py's module docstring) are wired into the
        live decision path today -- only safety_check is.

        `inputs` is the real data the recommendation was computed from
        (recommendation_impact.py pulls it from get_decisions_by_node_in_window,
        never simulated). `recommendation` is decide_healing_bounds'/
        decide_queue_reordering's own return dict, unmodified.

        Scoring is a SEPARATE row (record_recommendation_shadow_score),
        never an update to this one -- an append-only chain has no other
        way to attach a fact that wasn't knowable until later.
        """
        if not recommendation_kind or not str(recommendation_kind).strip():
            raise ValueError("record_recommendation_shadow_run requires "
                             "recommendation_kind")
        if not subject or not str(subject).strip():
            raise ValueError("record_recommendation_shadow_run requires subject "
                             "(the queue/node this recommendation is about)")
        if not cassette_version or not isinstance(cassette_version, str):
            raise ValueError("record_recommendation_shadow_run requires "
                             "cassette_version")
        if not isinstance(inputs, dict) or not isinstance(recommendation, dict):
            raise ValueError("record_recommendation_shadow_run requires inputs "
                             "and recommendation as dicts")
        inputs = _stored(inputs, "inputs", "Ledger row")
        recommendation = _stored(recommendation, "recommendation", "Ledger row")

        conn = self.pool.getconn()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT pg_advisory_xact_lock(hashtext('ledger_entries'))")
            cursor.execute("""
                SELECT current_hash FROM ledger_entries ORDER BY id DESC LIMIT 1
            """)
            row = cursor.fetchone()
            previous_hash = row[0] if row else "genesis"

            canonical_entry = {
                "record_kind": "recommendation_shadow_run",
                "cassette_version": cassette_version,
                "recommendation_kind": str(recommendation_kind),
                "subject": str(subject),
                "inputs": inputs,
                "recommendation": recommendation,
                "previous_hash": previous_hash,
            }
            apply_optional_hashed_fields(canonical_entry, {
                "authorized_by": authorized_by,
            })
            authorized_by_sig = self._authorized_by_sig(
                cursor, authorized_by, previous_hash, "recommendation_shadow_run", entry=canonical_entry)
            apply_optional_hashed_fields(
                canonical_entry, {_AUTHORIZED_BY_SIG_FIELD: authorized_by_sig})
            current_hash = hashlib.sha256(
                json.dumps(canonical_entry, sort_keys=True, default=str).encode()
            ).hexdigest()

            data = {"record_kind": "recommendation_shadow_run",
                    "recommendation_kind": str(recommendation_kind),
                    "subject": str(subject), "parameter_changed": False}
            cursor.execute("""
                INSERT INTO ledger_entries
                (action_type, node, previous_value, applied_value, reason,
                 previous_hash, current_hash, data,
                 record_kind, cassette_version, input_data, decision_output,
                 authorized_by, authorized_by_sig)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """, ("recommendation_shadow_run", str(subject)[:100], 0.0, 0.0,
                  f"shadow recommendation ({recommendation_kind}) for {subject}, "
                  "never acted on -- predictive-accuracy measurement only",
                  previous_hash, current_hash, json.dumps(data),
                  "recommendation_shadow_run", cassette_version,
                  json.dumps(inputs), json.dumps(recommendation), authorized_by,
                  authorized_by_sig))
            conn.commit()
            self._anchor_head(conn)
            return {
                "status": "created",
                "recommendation_kind": str(recommendation_kind),
                "subject": str(subject),
                "current_hash": current_hash,
            }
        except Exception:
            conn.rollback()
            raise
        finally:
            self.pool.putconn(conn)

    def record_recommendation_shadow_score(
            self, shadow_run_hash: str, actual: Dict[str, Any],
            score: Dict[str, Any], authorized_by: Optional[str] = None,
            ) -> Dict[str, Any]:
        """Record what actually happened against one shadow run's
        prediction, and the computed accuracy/error -- a NEW row that
        references shadow_run_hash, never a mutation of the original.

        `actual` is the real outcome data pulled from
        get_decisions_by_node_in_window for the window AFTER the
        recommendation was made. `score` is recommendation_impact.py's
        own comparison output (e.g. {"predicted_wait": ..., "actual_wait":
        ..., "error": ..., "within_confidence": ...}) -- this method
        stores it, it does not compute it; see
        recommendation_impact.score_healing_bounds_run /
        score_queue_reordering_run for the actual comparison logic.
        """
        if not shadow_run_hash or not str(shadow_run_hash).strip():
            raise ValueError("record_recommendation_shadow_score requires "
                             "shadow_run_hash")
        if not isinstance(actual, dict) or not isinstance(score, dict):
            raise ValueError("record_recommendation_shadow_score requires "
                             "actual and score as dicts")
        actual = _stored(actual, "actual", "Ledger row")
        score = _stored(score, "score", "Ledger row")

        conn = self.pool.getconn()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT pg_advisory_xact_lock(hashtext('ledger_entries'))")
            cursor.execute("""
                SELECT current_hash FROM ledger_entries
                WHERE current_hash = %s AND record_kind = 'recommendation_shadow_run'
            """, (shadow_run_hash,))
            if cursor.fetchone() is None:
                raise ValueError(
                    f"shadow_run_hash {shadow_run_hash!r} does not match any "
                    "recommendation_shadow_run row -- refusing to score "
                    "something that was never actually recommended")

            cursor.execute("""
                SELECT current_hash FROM ledger_entries ORDER BY id DESC LIMIT 1
            """)
            row = cursor.fetchone()
            previous_hash = row[0] if row else "genesis"

            canonical_entry = {
                "record_kind": "recommendation_shadow_score",
                "actual": actual,
                "score": score,
                "previous_hash": previous_hash,
            }
            apply_optional_hashed_fields(canonical_entry, {
                "authorized_by": authorized_by,
                "shadow_run_hash": shadow_run_hash,
            })
            authorized_by_sig = self._authorized_by_sig(
                cursor, authorized_by, previous_hash, "recommendation_shadow_score", entry=canonical_entry)
            apply_optional_hashed_fields(
                canonical_entry, {_AUTHORIZED_BY_SIG_FIELD: authorized_by_sig})
            current_hash = hashlib.sha256(
                json.dumps(canonical_entry, sort_keys=True, default=str).encode()
            ).hexdigest()

            data = {"record_kind": "recommendation_shadow_score",
                    "shadow_run_hash": shadow_run_hash, "parameter_changed": False}
            cursor.execute("""
                INSERT INTO ledger_entries
                (action_type, node, previous_value, applied_value, reason,
                 previous_hash, current_hash, data,
                 record_kind, shadow_run_hash, input_data, decision_output,
                 authorized_by, authorized_by_sig)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """, ("recommendation_shadow_score", shadow_run_hash[:100], 0.0, 0.0,
                  f"scored shadow recommendation {shadow_run_hash[:12]}",
                  previous_hash, current_hash, json.dumps(data),
                  "recommendation_shadow_score", shadow_run_hash,
                  json.dumps(actual), json.dumps(score), authorized_by,
                  authorized_by_sig))
            conn.commit()
            self._anchor_head(conn)
            return {"status": "created", "shadow_run_hash": shadow_run_hash,
                    "current_hash": current_hash}
        except Exception:
            conn.rollback()
            raise
        finally:
            self.pool.putconn(conn)

    def record_human_selection(
            self, decision_hash: str, human_selection: str, selected_by: str,
            rationale: Optional[str] = None) -> Dict[str, Any]:
        """Record a human's response to ONE governance_decision row's verdict.

        F2 (2026-08-07): the founding idea that had never been built --
        nothing captured which recommendation a human accepted, overrode,
        or rejected. Piloted on exactly one surface: GovernanceDecider.
        safety_check's verdict on a governed episode, the only
        recommendation confirmed live in the whole system (see
        record_recommendation_shadow_run's own docstring, and
        governance/human_selection_v1.py's module docstring for the full
        survey that ruled out every other candidate). Every other
        recommendation surface (queue-reordering, healing-bounds,
        staffing) is untouched by this method.

        `recommendation_shown` is never accepted from the caller -- same
        "never trust the actor's self-report" posture as episode.py's
        Provenance Rule. It is looked up here from the actual
        governance_decision row decision_hash names, so a human_selection
        row can never misrepresent what was actually recommended.

        This is capture only. Nothing here feeds simple_rl_trainer.py or
        any other learner -- that trainer is simulator-only and slated
        for GSA-815; wiring a real signal into it is a separate, later
        decision this method deliberately does not make.
        """
        if not decision_hash or not str(decision_hash).strip():
            raise ValueError("record_human_selection requires decision_hash")
        if human_selection not in HUMAN_SELECTIONS:
            raise ValueError(
                f"record_human_selection requires human_selection to be one "
                f"of {sorted(HUMAN_SELECTIONS)}, got {human_selection!r}")
        if not selected_by or not str(selected_by).strip():
            raise ValueError("record_human_selection requires selected_by "
                             "(who reviewed this decision)")

        conn = self.pool.getconn()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT pg_advisory_xact_lock(hashtext('ledger_entries'))")

            parent = self._decision_to_act_on(cursor, "current_hash = %s", decision_hash)
            if parent is None:
                raise ValueError(
                    f"decision_hash {decision_hash!r} does not match any "
                    "governance_decision row -- refusing to record a human "
                    "selection against something that was never actually "
                    "decided")
            cassette_version = parent["cassette_version"]
            recommendation_shown = {
                "reasoning": parent["reason"],
                "output": parent["decision_output"],
            }

            cursor.execute("""
                SELECT current_hash FROM ledger_entries ORDER BY id DESC LIMIT 1
            """)
            row = cursor.fetchone()
            previous_hash = row[0] if row else "genesis"

            canonical_entry = {
                "record_kind": "human_selection",
                "cassette_version": cassette_version,
                "human_selection": human_selection,
                "rationale": rationale,
                "recommendation_shown": recommendation_shown,
                "previous_hash": previous_hash,
            }
            apply_optional_hashed_fields(canonical_entry, {
                "authorized_by": selected_by,
                "decision_hash": decision_hash,
            })
            authorized_by_sig = self._authorized_by_sig(
                cursor, selected_by, previous_hash, "human_selection", entry=canonical_entry)
            apply_optional_hashed_fields(
                canonical_entry, {_AUTHORIZED_BY_SIG_FIELD: authorized_by_sig})
            current_hash = hashlib.sha256(
                json.dumps(canonical_entry, sort_keys=True, default=str).encode()
            ).hexdigest()

            data = {"record_kind": "human_selection",
                    "human_selection": human_selection,
                    "rationale": rationale, "parameter_changed": False}
            cursor.execute("""
                INSERT INTO ledger_entries
                (action_type, node, previous_value, applied_value, reason,
                 previous_hash, current_hash, data,
                 record_kind, cassette_version, decision_hash, decision_output,
                 authorized_by, authorized_by_sig)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """, ("human_selection", decision_hash[:100], 0.0, 0.0,
                  f"human selection ({human_selection}) on decision "
                  f"{decision_hash[:12]}",
                  previous_hash, current_hash, json.dumps(data),
                  "human_selection", cassette_version, decision_hash,
                  json.dumps(recommendation_shown), selected_by,
                  authorized_by_sig))
            conn.commit()
            self._anchor_head(conn)
            return {
                "status": "created",
                "human_selection": human_selection,
                "decision_hash": decision_hash,
                "current_hash": current_hash,
            }
        except Exception:
            conn.rollback()
            raise
        finally:
            self.pool.putconn(conn)

    def get_human_selections(self, decision_hash: Optional[str] = None,
                             limit: int = 100) -> List[Dict[str, Any]]:
        """human_selection rows, newest first. `decision_hash`, when given,
        filters to selections reviewing that one governance_decision row --
        mirrors get_decisions'/get_unscored_shadow_runs' filter posture.
        """
        conn = self.pool.getconn()
        try:
            cursor = conn.cursor()
            rows = self._less(cursor, whole_rows(
                cursor, "record_kind = 'human_selection' AND (%s::text IS NULL OR decision_hash = %s)",
                (decision_hash, decision_hash), "ORDER BY id DESC"))[:limit]
            return [{
                "id": row["id"],
                "timestamp": row["timestamp"].isoformat() if row["timestamp"] else None,
                "cassette_version": row["cassette_version"],
                "decision_hash": row["decision_hash"],
                "selected_by": row["authorized_by"],
                "current_hash": row["current_hash"],
                "previous_hash": row["previous_hash"],
                "human_selection": _fields(row["data"]).get("human_selection"),
                "rationale": _fields(row["data"]).get("rationale"),
                "recommendation_shown": row["decision_output"],
            } for row in rows]
        finally:
            self.pool.putconn(conn)

    def get_unscored_shadow_runs(self, older_than_iso: Optional[str] = None,
                                 limit: int = 100) -> List[Dict[str, Any]]:
        """Shadow runs (recommendation_shadow_run rows) that have no
        matching recommendation_shadow_score row yet -- what the scoring
        pass (recommendation_impact.py / the CLI) should process next.
        `older_than_iso`: only shadow runs made before this timestamp --
        the caller's job to pick a value that guarantees the outcome
        window has fully elapsed; this method has no opinion on how long
        that should be.
        """
        conn = self.pool.getconn()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT id FROM ledger_entries WHERE record_kind IN "
                           "('recommendation_shadow_run', 'recommendation_shadow_score')")
            written = list(self._decisions_written_here(cursor, [row[0] for row in cursor.fetchall()]))
            query = """
                SELECT r.current_hash, r.timestamp, r.cassette_version,
                       r.data, r.input_data, r.decision_output
                FROM ledger_entries r
                WHERE r.record_kind = 'recommendation_shadow_run' AND r.id = ANY(%s)
                  AND NOT EXISTS (
                      SELECT 1 FROM ledger_entries s
                      WHERE s.record_kind = 'recommendation_shadow_score'
                        AND s.shadow_run_hash = r.current_hash AND s.id = ANY(%s)
                  )
            """
            params: list = [written, written]
            if older_than_iso is not None:
                query += " AND r.timestamp < %s"
                params.append(older_than_iso)
            query += " ORDER BY r.id ASC LIMIT %s"
            params.append(limit)
            cursor.execute(query, tuple(params))
            out = []
            for row in cursor.fetchall():
                data = _fields(row[3])
                out.append({
                    "shadow_run_hash": row[0],
                    "timestamp": row[1].isoformat() if row[1] else None,
                    "cassette_version": row[2],
                    "recommendation_kind": data.get("recommendation_kind"),
                    "subject": data.get("subject"),
                    "inputs": self._as_json(row[4]),
                    "recommendation": self._as_json(row[5]),
                })
            return out
        finally:
            self.pool.putconn(conn)

    def record_outcome_harm_event(self, cassette_version: str,
                                 decision_hash: str, harm_kind: str,
                                 subject_id: str, finding: Dict[str, Any],
                                 discovered_at: Optional[str] = None,
                                 authorized_by: Optional[str] = None,
                                 cassette_hash: Optional[str] = None) -> Dict[str, Any]:
        """Record a HARM event against a closed decision. OutcomeV1.

        The exception carved out of "per-decision outcomes are business
        reporting, not governance". A defaulted loan on a calibrated
        model is expected loss and stays out of the chain; a denial
        reversed on appeal is different in kind, because what it
        establishes is that the decision PROCESS failed, not that the
        odds came in badly. That is a governance fact and it belongs
        where governance facts live.

        Deliberately NOT a decision_supersession. A supersession says
        "a reviewer looked at the decision and replaced its output". A
        harm event says "the world established, later, that this
        decision caused harm" -- possibly with no replacement output at
        all, possibly years afterward, possibly discovered by someone
        with no authority to supersede anything. Filing both under one
        record_kind would leave an examiner unable to count either.

        The decision itself is NOT touched. decision_hash points at the
        row from here; the row keeps pointing nowhere, which is what
        lets it stay closed forever.
        """
        if not cassette_version or not isinstance(cassette_version, str):
            raise ValueError("record_outcome_harm_event requires cassette_version")
        if not decision_hash or not str(decision_hash).strip():
            raise ValueError("record_outcome_harm_event requires the current_hash of "
                             "the decision harmed -- a harm event with nothing to "
                             "point at is an allegation, not a record")
        if not harm_kind or not str(harm_kind).strip():
            raise ValueError("record_outcome_harm_event requires harm_kind (e.g. "
                             "'denial_reversed_on_appeal'); 'harm occurred' is not "
                             "a finding an examiner can act on")
        if not subject_id or not str(subject_id).strip():
            raise ValueError("record_outcome_harm_event requires the subject the "
                             "harm applies to")
        if not isinstance(finding, dict) or not finding:
            raise ValueError("record_outcome_harm_event requires a non-empty finding "
                             "body as a dict")
        finding = _stored(finding, "finding", "Ledger row")

        conn = self.pool.getconn()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT pg_advisory_xact_lock(hashtext('ledger_entries'))")
            cursor.execute("""
                SELECT current_hash FROM ledger_entries ORDER BY id DESC LIMIT 1
            """)
            row = cursor.fetchone()
            previous_hash = row[0] if row else "genesis"

            canonical_entry = {
                "record_kind": "outcome_harm_event",
                "cassette_version": cassette_version,
                "harmed_decision": str(decision_hash),
                "harm_kind": str(harm_kind),
                "subject": str(subject_id),
                "discovered_at": str(discovered_at or ""),
                "finding": finding,
                "previous_hash": previous_hash,
            }
            apply_optional_hashed_fields(canonical_entry, {
                "cassette_hash": cassette_hash,
                "authorized_by": authorized_by,
            })
            authorized_by_sig = self._authorized_by_sig(
                cursor, authorized_by, previous_hash, "outcome_harm_event", entry=canonical_entry)
            apply_optional_hashed_fields(
                canonical_entry, {_AUTHORIZED_BY_SIG_FIELD: authorized_by_sig})
            current_hash = hashlib.sha256(
                json.dumps(canonical_entry, sort_keys=True, default=str).encode()
            ).hexdigest()

            data = {"record_kind": "outcome_harm_event",
                    "harmed_decision": str(decision_hash),
                    "harm_kind": str(harm_kind), "subject": str(subject_id),
                    "discovered_at": str(discovered_at or ""),
                    "parameter_changed": False}
            cursor.execute("""
                INSERT INTO ledger_entries
                (action_type, node, previous_value, applied_value, reason,
                 previous_hash, current_hash, data,
                 record_kind, cassette_version, decision_output, cassette_hash,
                 authorized_by, authorized_by_sig)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """, ("outcome_harm_event", str(harm_kind)[:100], 0.0, 0.0,
                  f"outcome harm event: {str(harm_kind)[:80]} on decision "
                  f"{str(decision_hash)[:16]}",
                  previous_hash, current_hash, json.dumps(data),
                  "outcome_harm_event", cassette_version,
                  json.dumps(finding), cassette_hash, authorized_by,
                  authorized_by_sig))
            conn.commit()
            self._anchor_head(conn)
            return {
                "status": "created",
                "cassette_version": cassette_version,
                "harmed_decision": str(decision_hash),
                "harm_kind": str(harm_kind),
                "subject": str(subject_id),
                "current_hash": current_hash,
            }
        except Exception:
            conn.rollback()
            raise
        finally:
            self.pool.putconn(conn)

    # -- Contract compliance attestation --------------------------------
    #
    # Four record kinds, all on the SAME chain as every other event, all
    # hashed through the shared canonical_fields contract. They exist as
    # distinct kinds rather than one "contract_event" with a subtype for
    # the reason record_outcome_harm_event states: filing distinguishable
    # events under one record_kind leaves an examiner unable to count
    # either. "How many egresses went to subcontractors" and "how many
    # deletions were attested late" are different questions and must be
    # different queries.
    #
    # REMINDER, learned the hard way on outcome_harm_event: a new record
    # kind is not done until all THREE recompute sites agree -- the
    # writer here, verify_chain below, and twin_custody.recompute_current_hash.

    _CONTRACT_EGRESS_DECISIONS = ("authorized", "refused")
    _CONTRACT_APPROVAL_STATES = ("granted", "revoked")
    _CONTRACT_DELETION_SCOPES = ("active", "backup")

    def record_contract_ingest(self, contract_version: str, counterparty: str,
                               ingest_id: str, data_scope: str,
                               received_at: str,
                               cassette_hash: Optional[str] = None,
                               authorized_by: Optional[str] = None
                               ) -> Dict[str, Any]:
        """Record that data arrived under a contract, as a chained event.

        Retention cannot be checked without a start date. An ingest row
        is that start date, on the chain, so the clock a deletion is
        measured against is not something the operator can quietly
        restate later. A deletion event points back at ingest_id.

        Deliberately NOT a governance_decision: nothing was decided
        here. Data arrived.
        """
        if not contract_version or not isinstance(contract_version, str):
            raise ValueError("record_contract_ingest requires contract_version")
        if not counterparty or not str(counterparty).strip():
            raise ValueError("record_contract_ingest requires the counterparty "
                             "whose contract governs this data")
        if not ingest_id or not str(ingest_id).strip():
            raise ValueError("record_contract_ingest requires ingest_id -- a "
                             "deletion with nothing to point back at cannot "
                             "retire anything")
        if not data_scope or not str(data_scope).strip():
            raise ValueError("record_contract_ingest requires data_scope")
        if not received_at or not str(received_at).strip():
            raise ValueError("record_contract_ingest requires received_at; the "
                             "retention clock has to start somewhere explicit")

        return self._append_contract_row(
            record_kind="contract_ingest",
            cassette_version=contract_version,
            canonical_extra={
                "counterparty": str(counterparty),
                "ingest_id": str(ingest_id),
                "data_scope": str(data_scope),
                "received_at": str(received_at),
            },
            finding=None,
            node=str(counterparty)[:100],
            reason=f"contract ingest {str(ingest_id)[:60]}",
            cassette_hash=cassette_hash,
            authorized_by=authorized_by,
        )

    def record_contract_egress(self, contract_version: str, counterparty: str,
                               decision: str, data_scope: str, recipient: str,
                               recipient_class: str, purpose: str,
                               occurred_at: str, finding: Dict[str, Any],
                               approval_reference: Optional[str] = None,
                               cassette_hash: Optional[str] = None,
                               authorized_by: Optional[str] = None
                               ) -> Dict[str, Any]:
        """Record one egress authorization decision -- granted or refused.

        Both outcomes are chained. A refusal that left no trace would
        make the log a record of successes, which is the one shape of
        egress log nobody should trust. `decision` is a first-class
        hashed field, so "authorized" cannot be edited to look like a
        refusal or vice versa without breaking the chain.

        HONEST SCOPE, and it must stay stated wherever this data is
        shown: this proves the egress log is complete relative to the
        chokepoint. It cannot prove nothing left by a path that never
        called the chokepoint at all.
        """
        if not contract_version or not isinstance(contract_version, str):
            raise ValueError("record_contract_egress requires contract_version")
        if decision not in self._CONTRACT_EGRESS_DECISIONS:
            raise ValueError(
                f"decision must be one of {list(self._CONTRACT_EGRESS_DECISIONS)}, "
                f"got {decision!r}")
        for name, value in (("counterparty", counterparty),
                            ("data_scope", data_scope),
                            ("recipient", recipient),
                            ("recipient_class", recipient_class),
                            ("purpose", purpose),
                            ("occurred_at", occurred_at)):
            if not value or not str(value).strip():
                raise ValueError(f"record_contract_egress requires {name}")
        if not isinstance(finding, dict) or not finding:
            raise ValueError("record_contract_egress requires a non-empty finding "
                             "body stating the basis for the decision")
        finding = _stored(finding, "finding", "Ledger row")

        return self._append_contract_row(
            record_kind="contract_egress",
            cassette_version=contract_version,
            canonical_extra={
                "counterparty": str(counterparty),
                "decision": str(decision),
                "data_scope": str(data_scope),
                "recipient": str(recipient),
                "recipient_class": str(recipient_class),
                "purpose": str(purpose),
                "approval_reference": str(approval_reference or ""),
                "occurred_at": str(occurred_at),
            },
            finding=finding,
            node=str(recipient_class)[:100],
            reason=(f"contract egress {decision}: {str(purpose)[:40]} -> "
                    f"{str(recipient)[:40]}"),
            cassette_hash=cassette_hash,
            authorized_by=authorized_by,
        )

    def record_contract_approval(self, contract_version: str, counterparty: str,
                                 approval_id: str, state: str, approver: str,
                                 recipient: str, recipient_class: str,
                                 scope: str, granted_at: str,
                                 expires_at: Optional[str] = None,
                                 revoked_at: Optional[str] = None,
                                 cassette_hash: Optional[str] = None
                                 ) -> Dict[str, Any]:
        """Record an approval grant or revocation as a chained event.

        Approval is first-class, not an attribute of the egress that
        used it: an egress references an approval, and whether that
        approval was live and unrevoked AT EGRESS TIME is then a
        question answerable from two chained rows rather than from one
        row's self-description.

        Revocation is its own row with state="revoked", never an edit
        of the grant row. The grant happened; the chain says so
        permanently, and the revocation says when that stopped being
        true.

        approver rides in the authorized_by column, the same column
        every other authorizing identity in this ledger uses.
        """
        if not contract_version or not isinstance(contract_version, str):
            raise ValueError("record_contract_approval requires contract_version")
        if state not in self._CONTRACT_APPROVAL_STATES:
            raise ValueError(
                f"state must be one of {list(self._CONTRACT_APPROVAL_STATES)}, "
                f"got {state!r}")
        for name, value in (("counterparty", counterparty),
                            ("approval_id", approval_id),
                            ("approver", approver),
                            ("recipient", recipient),
                            ("recipient_class", recipient_class),
                            ("scope", scope),
                            ("granted_at", granted_at)):
            if not value or not str(value).strip():
                raise ValueError(f"record_contract_approval requires {name}")
        if state == "revoked" and not str(revoked_at or "").strip():
            raise ValueError("a revocation requires revoked_at; 'revoked at some "
                             "point' cannot be compared against an egress time")

        return self._append_contract_row(
            record_kind="contract_approval",
            cassette_version=contract_version,
            canonical_extra={
                "counterparty": str(counterparty),
                "approval_id": str(approval_id),
                "state": str(state),
                "recipient": str(recipient),
                "recipient_class": str(recipient_class),
                "scope": str(scope),
                "granted_at": str(granted_at),
                "expires_at": str(expires_at or ""),
                "revoked_at": str(revoked_at or ""),
            },
            finding=None,
            node=str(recipient_class)[:100],
            reason=f"contract approval {state}: {str(approval_id)[:60]}",
            cassette_hash=cassette_hash,
            authorized_by=str(approver),
        )

    def record_contract_deletion(self, contract_version: str, counterparty: str,
                                 ingest_id: str, deleted_at: str,
                                 scope: str, method: str,
                                 cassette_hash: Optional[str] = None,
                                 authorized_by: Optional[str] = None
                                 ) -> Dict[str, Any]:
        """Record a deletion as a POSITIVE event bound to the ingest it retires.

        Absence is never evidence of deletion. That is the whole reason
        this row exists: without a positive event, "no record of this
        data" and "deleted on time" are indistinguishable, and the
        latter is the one an operator would prefer you assume.

        PROVENANCE. This event is ATTESTED, never verified, and
        contract_retention.py stamps it that way in every report.
        Sentinel does not delete anything and does not watch the
        deletion happen; the processor deletes and then says so. A
        read-back check would still be the operator's own code
        reporting on the operator, which is attestation with extra
        steps. Real verification needs a signed tombstone from the
        storage layer -- outside instrumentation, explicitly out of
        scope. What gives the check teeth is not the stamp on a claim
        the operator did make, it is the treatment of the claim they
        did not: a missing deletion past the horizon is overdue or
        INDETERMINATE, never compliant.

        `method` names how the deletion was performed and is required
        -- an attestation that will not describe its own mechanism is
        the same failure event_v1 refuses for an estimate that will not
        name its method.
        """
        if not contract_version or not isinstance(contract_version, str):
            raise ValueError("record_contract_deletion requires contract_version")
        if scope not in self._CONTRACT_DELETION_SCOPES:
            raise ValueError(
                f"scope must be one of {list(self._CONTRACT_DELETION_SCOPES)}, "
                f"got {scope!r}")
        for name, value in (("counterparty", counterparty),
                            ("ingest_id", ingest_id),
                            ("deleted_at", deleted_at),
                            ("method", method)):
            if not value or not str(value).strip():
                raise ValueError(f"record_contract_deletion requires {name}")

        return self._append_contract_row(
            record_kind="contract_deletion",
            cassette_version=contract_version,
            canonical_extra={
                "counterparty": str(counterparty),
                "ingest_id": str(ingest_id),
                "deleted_at": str(deleted_at),
                "scope": str(scope),
                "method": str(method),
                "stamp": "attested",
            },
            finding=None,
            node=str(scope)[:100],
            reason=f"contract deletion ({scope}) of {str(ingest_id)[:50]}",
            cassette_hash=cassette_hash,
            authorized_by=authorized_by,
        )

    def _append_contract_row(self, record_kind: str, cassette_version: str,
                             canonical_extra: Dict[str, Any],
                             finding: Optional[Dict[str, Any]],
                             node: str, reason: str,
                             cassette_hash: Optional[str],
                             authorized_by: Optional[str],
                             precheck: Optional[Callable[[Any], None]] = None,
                             resealing: bool = False) -> Dict[str, Any]:
        """Shared append path for the four contract record kinds.

        One function rather than four near-identical bodies, because
        four hand-copied canonical-form builders is four chances for
        the writer to drift from verify_chain and the twin. The
        canonical form is always:

            record_kind, cassette_version, <the kind's own fields>,
            [finding, when the kind carries one], previous_hash

        plus the shared optional hashed fields. The kind's own fields
        are stored verbatim in the data JSONB under the same names, so
        both other recompute sites rebuild them by copying keys out of
        data with no per-kind mapping table to get wrong.

        `precheck`, when given, is called with the cursor once the append
        lock is held and before anything is read or written; raising from it
        refuses the row.

        Every named row is signed over its content. A SIGNED_EVIDENCE_KINDS
        row names this program when its caller names no one.
        """
        canonical_extra = _stored(canonical_extra, record_kind, "Ledger row")
        evidence = record_kind in SIGNED_EVIDENCE_KINDS
        if evidence and not authorized_by and attestation_key() is not None:
            authorized_by = EVIDENCE_SERVICE + record_kind
        conn = self.pool.getconn()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT pg_advisory_xact_lock(hashtext('ledger_entries'))")
            if precheck is not None:
                precheck(cursor)
            cursor.execute("""
                SELECT current_hash FROM ledger_entries ORDER BY id DESC LIMIT 1
            """)
            row = cursor.fetchone()
            previous_hash = row[0] if row else "genesis"

            canonical_entry: Dict[str, Any] = {
                "record_kind": record_kind,
                "cassette_version": cassette_version,
            }
            canonical_entry.update(canonical_extra)
            if finding is not None:
                canonical_entry["finding"] = finding
            canonical_entry["previous_hash"] = previous_hash
            apply_optional_hashed_fields(canonical_entry, {
                "cassette_hash": cassette_hash,
                "authorized_by": authorized_by,
            })
            authorized_by_sig = self._authorized_by_sig(
                cursor, authorized_by, previous_hash, record_kind, entry=canonical_entry)
            apply_optional_hashed_fields(
                canonical_entry, {_AUTHORIZED_BY_SIG_FIELD: authorized_by_sig})
            current_hash = hashlib.sha256(
                json.dumps(canonical_entry, sort_keys=True, default=str).encode()
            ).hexdigest()

            data = {"record_kind": record_kind, "parameter_changed": False}
            data.update(canonical_extra)
            cursor.execute("""
                INSERT INTO ledger_entries
                (action_type, node, previous_value, applied_value, reason,
                 previous_hash, current_hash, data,
                 record_kind, cassette_version, decision_output, cassette_hash,
                 authorized_by, authorized_by_sig)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """, (record_kind, node, 0.0, 0.0, reason,
                  previous_hash, current_hash, json.dumps(data),
                  record_kind, cassette_version,
                  json.dumps(finding) if finding is not None else None,
                  cassette_hash, authorized_by, authorized_by_sig))
            conn.commit()
            self._anchor_head(conn, resealing=resealing)
            result = {"status": "created", "record_kind": record_kind,
                      "cassette_version": cassette_version,
                      "current_hash": current_hash}
            result.update(canonical_extra)
            return result
        except Exception:
            conn.rollback()
            raise
        finally:
            self.pool.putconn(conn)

    # The canonical field lists live in canonical_fields.py, imported by
    # all three recompute sites. Bound here as class attributes so the
    # methods below read naturally, NOT redefined -- a second copy is
    # exactly the drift canonical_fields exists to prevent.
    CONTRACT_CANONICAL_FIELDS: Dict[str, Tuple[str, ...]] = CONTRACT_CANONICAL_FIELDS
    CONTRACT_KINDS_WITH_FINDING: Tuple[str, ...] = CONTRACT_KINDS_WITH_FINDING

    def get_contract_rows(self, counterparty: str,
                          record_kinds: Optional[Tuple[str, ...]] = None,
                          limit: Optional[int] = None) -> List[Dict[str, Any]]:
        """Every contract row for ONE counterparty, oldest first. `limit`
        keeps the oldest, so a caller that draws a conclusion gives none.

        Scoped at the query, not filtered after the fact in Python:
        a report generator that had to remember to filter is a report
        generator that will eventually forget. See
        contract_attestation.py for what is built on top of this.

        Rows this ledger did not write are left out (_evidence_that_counts):
        a conclusion must not rest on one. verify_chain reports them.
        """
        if not counterparty or not str(counterparty).strip():
            raise ValueError("get_contract_rows requires a counterparty")
        kinds = tuple(record_kinds or tuple(self.CONTRACT_CANONICAL_FIELDS))
        unknown = [k for k in kinds if k not in self.CONTRACT_CANONICAL_FIELDS]
        if unknown:
            raise ValueError(f"unknown contract record kinds: {unknown}")
        conn = self.pool.getconn()
        try:
            cursor = conn.cursor()
            cursor.execute(
                f"SELECT {', '.join(SHIPPED_COLUMNS)} FROM ledger_entries "  # nosec B608 (fixed names)
                """
                WHERE record_kind = ANY(%s)
                  AND data->>'counterparty' = %s
                ORDER BY id ASC
            """, (list(kinds), str(counterparty)))
            # The limit comes after, or enough forged rows would push real ones out.
            rows = self._evidence_that_counts(
                cursor, [dict(zip(SHIPPED_COLUMNS, r)) for r in cursor.fetchall()],
                None if limit is None else int(limit))
            return [{key: row[key] for key in (
                "id", "timestamp", "record_kind", "cassette_version", "data",
                "decision_output", "cassette_hash", "authorized_by",
                "previous_hash", "current_hash")} for row in rows]
        finally:
            self.pool.putconn(conn)

    def _evidence_that_counts(self, cursor, rows: List[Dict[str, Any]],
                              limit: Optional[int] = None) -> List[Dict[str, Any]]:
        """SIGNED_EVIDENCE_KINDS rows, oldest first, less any written after
        signing began that this ledger cannot vouch for. Each one left out is
        logged, stays on the chain, and verify_chain reports it for good.
        `limit` is on the rows it does vouch for.

        Left out: a row with no name or no signature over its content, one
        whose signature a held key contradicts, and one whose hash is wrong.

        A signature by a key not held here, or retired, proves nothing either
        way: it may be ours, rotated out and not listed. The same goes for an
        unsigned row after a marker signed by such a key and before one this
        ledger can check. Such a row never takes a duty away (data was deleted,
        or may leave) and may add one: data left, or data arrived that no row
        this ledger vouches for says arrived. Of several such arrivals of one
        record the earliest counts, so a false one cannot restart the clock. A
        revocation like that still takes its approval with it, because leaving
        out a real one would let data go. A new approval gets past a false one.
        """
        check = self._judge().checker(cursor)
        markers = [(row["id"], check(row)[0])
                   for row in self._rows_of_kind(cursor, EVIDENCE_ATTESTATION_RECORD_KIND)]
        ours = (_SEED_STATUS_OK, _ATT_STATUS_RETIRED_KEY)
        certain_from = min((i for i, status in markers if status in ours), default=None)
        signed_from = min((i for i, status in markers
                           if status in ours + (_ATT_STATUS_UNKNOWN_KEY,)), default=None)
        vouched, unproven, withdrawn = [], [], set()

        def named(row, field):
            data = row.get("data")
            return str(data.get(field)) if isinstance(data, dict) else ""

        def left_out(row, why):
            _log.error("SECURITY: %s row %s is not counted (%s); run verify_chain",
                       row["record_kind"], row["id"], why)

        for row in rows:
            if signed_from is None or row["id"] <= signed_from:
                vouched.append(row)
                continue
            why = unsigned_evidence(row, signed_from)
            open_question = certain_from is None or row["id"] <= certain_from
            if not why:
                status, detail = check(row)
                if status == _SEED_STATUS_OK:
                    vouched.append(row)
                    continue
                why, open_question = detail or status, status != _ATT_STATUS_INVALID
            if open_question and row["record_kind"] in ("contract_ingest", "contract_egress"):
                unproven.append((row, why))
                continue
            if (open_question and row["record_kind"] == "contract_approval"
                    and named(row, "state") == "revoked"):
                withdrawn.add(named(row, "approval_id"))
            left_out(row, why)

        arrived = {named(row, "ingest_id") for row in vouched
                   if row["record_kind"] == "contract_ingest"}
        kept = [row for row in vouched if row["record_kind"] != "contract_approval"
                or named(row, "approval_id") not in withdrawn][:limit]
        arrivals: Dict[str, Tuple[datetime, int]] = {}
        for row, _ in unproven:
            if row["record_kind"] == "contract_ingest" and named(row, "ingest_id") not in arrived:
                try:
                    stated = (_arrived_at(row), row["id"])
                except (ValueError, OverflowError):
                    continue
                ingest_id = named(row, "ingest_id")
                arrivals[ingest_id] = min(stated, arrivals.get(ingest_id, stated))
        counted = {row_id for _, row_id in arrivals.values()}
        for row, why in unproven:
            if row["record_kind"] == "contract_ingest" and row["id"] not in counted:
                left_out(row, why)
                continue
            _log.error("SECURITY: %s row %s is not proven (%s) and is counted only because it "
                       "adds a duty; run verify_chain", row["record_kind"], row["id"], why)
            kept.append(row)
        return sorted(kept, key=lambda row: row["id"])

    def get_regulatory_cassette_history(self,
                                        cassette_version: Optional[str] = None,
                                        limit: Optional[int] = None) -> List[Dict[str, Any]]:
        """The examiner query: every lens insertion/removal event, in
        chain order -- 'when was the CFPB lens active' read straight
        off record_kind, no inference required. A row this ledger did not write
        is left out. Every event, unless `limit` asks for the oldest ones."""
        conn = self.pool.getconn()
        try:
            cursor = conn.cursor()
            rows = self._less(cursor, whole_rows(
                cursor, "record_kind IN ('regulatory_cassette_inserted', 'regulatory_cassette_removed') "
                        "AND (%s::text IS NULL OR cassette_version = %s)",
                (cassette_version or None, cassette_version)))[:limit]
            return [{
                "id": row["id"],
                "timestamp": row["timestamp"].isoformat() if row["timestamp"] else None,
                "event": row["record_kind"],
                "cassette_version": row["cassette_version"],
                "mode": _fields(row["data"]).get("mode"),
                "regulation": _fields(row["data"]).get("regulation"),
                "cassette_hash": row["cassette_hash"],
                "cassette_code_hash": row["cassette_code_hash"],
                "authorized_by": row["authorized_by"],
                "current_hash": row["current_hash"],
            } for row in rows]
        finally:
            self.pool.putconn(conn)

    def supersede_decision(self, supersedes_id: int, authority: str, reason: str,
                           corrected_output: Dict[str, Any],
                           cassette_version: Optional[str] = None) -> Dict[str, Any]:
        """Item 6: formally supersede a prior decision WITHOUT altering it.

        The original row is immutable and stays exactly as written. A
        supersession is a NEW `decision_supersession` chain row that references
        the original by id AND by its current_hash -- proving the reviewer acted
        on the actual decision, not a tampered copy. The link (supersedes_hash)
        is inside the canonical form, so the reference itself is tamper-evident.

        This is not deletion, amendment, or a retroactive change. It is a new
        piece of evidence: "a human with authority X reviewed decision Y (whose
        hash was Z) and determined the corrected outcome was W."

        `authority` is the authorizing identity (a role/name, never PII) and is
        recorded in `authorized_by` -- reusing the Item 7 identity column, since
        a supersession is the human-initiated case of "authorized action on the
        governance record". It also enters the hash.

        Fail-closed: if the referenced decision does not exist, raises ValueError
        BEFORE appending -- a supersession that points at nothing is refused, not
        recorded as if valid.
        """
        if not isinstance(supersedes_id, int):
            raise ValueError("supersede_decision requires an integer supersedes_id")
        if not authority or not isinstance(authority, str):
            raise ValueError("supersede_decision requires an authority identity")
        if not isinstance(corrected_output, dict) or not corrected_output:
            raise ValueError("supersede_decision requires a non-empty corrected_output")
        corrected_output = _stored(corrected_output, "corrected_output", "Supersession")
        # A correction says one thing or it is refused, as a decision is. Here
        # only: a correction already on a chain verifies as it always has.
        fault = declaration_fault(corrected_output)
        if fault:
            raise ValueError(f"Supersession rejected: {fault}")

        conn = self.pool.getconn()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT pg_advisory_xact_lock(hashtext('ledger_entries'))")

            # The original must exist and be a governance decision.
            cursor.execute("""
                SELECT current_hash, cassette_version, record_kind
                FROM ledger_entries WHERE id = %s
            """, (supersedes_id,))
            orig = cursor.fetchone()
            if orig is None:
                conn.rollback()
                raise ValueError(
                    f"Cannot supersede decision id={supersedes_id}: no such row. "
                    "A supersession must reference an existing decision."
                )
            orig_hash, orig_version, orig_kind = orig
            if orig_kind != "governance_decision":
                conn.rollback()
                raise ValueError(
                    f"Cannot supersede row id={supersedes_id}: it is a "
                    f"'{orig_kind}', not a governance_decision."
                )
            self._decision_to_act_on(cursor, "id = %s", supersedes_id)
            # Inherit the original's cassette_version if none supplied -- the
            # supersession is about the same governed matter.
            version = cassette_version or orig_version or "supersession:none:0"

            cursor.execute("""
                SELECT current_hash FROM ledger_entries ORDER BY id DESC LIMIT 1
            """)
            row = cursor.fetchone()
            previous_hash = row[0] if row else "genesis"

            canonical_entry = {
                "record_kind": "decision_supersession",
                "supersedes_id": supersedes_id,
                "cassette_version": version,
                "authority": authority,
                "reason": reason,
                "corrected_output": corrected_output,
                "previous_hash": previous_hash,
            }
            # supersedes_hash (the original's current_hash) + authorized_by enter
            # the hash via the shared contract, so the link and the authorizing
            # identity are both tamper-evident and recompute identically on the twin.
            apply_optional_hashed_fields(canonical_entry, {
                "supersedes_hash": orig_hash,
                "authorized_by": authority,
            })
            authorized_by_sig = self._authorized_by_sig(
                cursor, authority, previous_hash, "decision_supersession", entry=canonical_entry)
            apply_optional_hashed_fields(
                canonical_entry, {_AUTHORIZED_BY_SIG_FIELD: authorized_by_sig})
            current_hash = hashlib.sha256(
                json.dumps(canonical_entry, sort_keys=True, default=str).encode()
            ).hexdigest()

            data = {"record_kind": "decision_supersession", "parameter_changed": False}
            cursor.execute("""
                INSERT INTO ledger_entries
                (action_type, node, previous_value, applied_value, reason,
                 previous_hash, current_hash, data,
                 record_kind, cassette_version, decision_output,
                 authorized_by, supersedes_id, supersedes_hash, authorized_by_sig)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """, ("decision_supersession", "supersession", 0.0, 0.0, reason,
                  previous_hash, current_hash, json.dumps(data),
                  "decision_supersession", version,
                  json.dumps(corrected_output),
                  authority, supersedes_id, orig_hash, authorized_by_sig))
            conn.commit()
            self._anchor_head(conn)
            return {
                "status": "superseded",
                "supersedes_id": supersedes_id,
                "supersedes_hash": orig_hash,
                "authority": authority,
                "current_hash": current_hash,
            }
        except Exception:
            conn.rollback()
            raise
        finally:
            self.pool.putconn(conn)

    @staticmethod
    def _as_json(raw):
        if raw is None:
            return None
        if not isinstance(raw, str):
            return raw  # the driver has read it already, a bare number included
        try:
            return json.loads(raw) if raw else {}
        except ValueError:
            return raw  # a jsonb text, read already

    def get_decisions(self, cassette_version: Optional[str] = None,
                      limit: int = 100) -> List[Dict]:
        """Retrieve structured governance decisions, newest first.

        "Show me every decision this cassette version governed" is one
        call (and one SQL query -- see CASSETTE_GOVERNS_INTEGRATION).
        
        NEW: Includes cassette_snapshot and cassette_hash for forensic
        reconstruction. Regulators can call reconstruct_cassette_for_decision()
        on each row to prove the policy.

        A decision this ledger did not write is left out, and the next one
        takes its place: what reads this list acts on it (a precedent, a
        pattern over many decisions). `limit` None is every decision."""

        conn = self.pool.getconn()
        try:
            cursor = conn.cursor()
            query = """
                SELECT id, timestamp, action_type, node, previous_value,
                       applied_value, reason, previous_hash, current_hash,
                       cassette_version, input_data, policy_parameters,
                       decision_output, cassette_snapshot, cassette_hash,
                       ai_cost
                FROM ledger_entries
                WHERE record_kind = 'governance_decision' AND id < %s
            """
            params: list = []
            if cassette_version is not None:
                query += " AND cassette_version = %s"
                params.append(cassette_version)
            query += " ORDER BY id DESC LIMIT %s"
            found, before = [], 2 ** 62
            size = limit
            while limit is None or len(found) < limit:
                cursor.execute(query, (before, *params, size))
                size = None if limit is None else max(limit, 500)  # many false rows cost few queries
                page = cursor.fetchall()
                if not page:
                    break
                before = page[-1][0]
                written = self._decisions_written_here(cursor, [row[0] for row in page])
                found.extend(row for row in page if row[0] in written)

            decisions = []
            for row in found[:limit]:
                decisions.append({
                    "id": row[0],
                    "timestamp": row[1].isoformat() if row[1] else None,
                    "action_type": row[2],
                    "node": row[3],
                    "previous_value": row[4],
                    "applied_value": row[5],
                    "reasoning": row[6],
                    "previous_hash": row[7],
                    "current_hash": row[8],
                    "cassette_version": row[9],
                    "input_data": self._as_json(row[10]),
                    "policy_parameters": self._as_json(row[11]),
                    "output": self._as_json(row[12]),
                    "cassette_snapshot": self._as_json(row[13]),
                    "cassette_hash": row[14],
                    "ai_cost": self._as_json(row[15]),
                })
            return decisions
        finally:
            self.pool.putconn(conn)

    def _decisions_written_here(self, cursor, ids: List[int]) -> set:
        """Which of these decision rows count. A row that did is not checked
        again by this ledger object under the same keys: rows are not changed,
        and verify_chain is what looks for one that was."""
        verdicts = self._judged(cursor, ids)
        return {i for i in ids if verdicts[i][0] not in (NOT_OURS, UNKNOWN_KEY)}

    def get_decisions_by_node_in_window(
            self, node: str, since_iso: str, until_iso: str,
            limit: int = 1000) -> List[Dict]:
        """Real governance_decision rows for one node/queue, timestamp
        BETWEEN [since_iso, until_iso). Built for recommendation_impact.py
        (2026-07-31): pulling real recent-window and baseline-window
        per-queue data to feed decide_healing_bounds/decide_queue_reordering
        with real numbers instead of simulated ones. Deliberately separate
        from get_decisions() (which has no time or node filter) rather than
        overloading that method's existing contract -- this one exists for
        one purpose, aggregation over the result is the caller's job, not
        this method's. A decision this ledger did not write is left out.
        """
        conn = self.pool.getconn()
        try:
            cursor = conn.cursor()
            found: List[Any] = []
            after = 0
            while len(found) < limit:
                cursor.execute("""
                    SELECT id, timestamp, node, input_data, decision_output
                    FROM ledger_entries
                    WHERE record_kind = 'governance_decision'
                      AND node = %s
                      AND timestamp >= %s AND timestamp < %s
                      AND id > %s
                    ORDER BY id ASC
                    LIMIT %s
                """, (node, since_iso, until_iso, after, max(limit, 500)))
                page = cursor.fetchall()
                if not page:
                    break
                after = page[-1][0]
                written = self._decisions_written_here(cursor, [row[0] for row in page])
                found.extend(row for row in page if row[0] in written)
            rows = []
            for row in found[:limit]:
                rows.append({
                    "id": row[0],
                    "timestamp": row[1].isoformat() if row[1] else None,
                    "node": row[2],
                    "input_data": self._as_json(row[3]),
                    "output": self._as_json(row[4]),
                })
            return rows
        finally:
            self.pool.putconn(conn)

    def get_entries(self, limit: int = 100) -> List[Dict]:
        """Retrieve recent entries"""
        
        conn = self.pool.getconn()
        try:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT id, timestamp, action_type, node, previous_value, applied_value,
                       reason, previous_hash, current_hash, data
                FROM ledger_entries
                ORDER BY id DESC
                LIMIT %s
            """, (limit,))
            
            entries = []
            for row in cursor.fetchall():
                # psycopg2 already deserializes JSONB columns into
                # Python objects; calling json.loads on the resulting
                # dict raised TypeError and made every read of the
                # ledger crash. Decode only if the driver hands back a
                # raw string (e.g. a TEXT-typed legacy column).
                data = self._as_json(row[9]) or {}
                entries.append({
                    "id": row[0],
                    "timestamp": row[1].isoformat() if row[1] else None,
                    "action_type": row[2],
                    "node": row[3],
                    "previous_value": row[4],
                    "applied_value": row[5],
                    "reason": row[6],
                    "previous_hash": row[7],
                    "current_hash": row[8],
                    "data": data
                })
            return entries
        finally:
            self.pool.putconn(conn)
    
    def get_decision_with_cassette(self, decision_id: int) -> Dict[str, Any]:
        """Retrieve a decision AND reconstruct the cassette that governed it.

        This is the "show me your proof" endpoint for regulators.

        Returns:
        {
            "decision": { ...full decision record... },
            "cassette_proof": {
                "decision_id": <id>,
                "cassette_snapshot": { ...full cassette config... },
                "cassette_hash": <SHA-256>,
                "cassette_version": <domain:name:version>,
                "timestamp": <ISO 8601>,
                "integrity_verified": True/False
            }
        }

        Raises ValueError if the cassette snapshot is missing or corrupted.
        """
        if reconstruct_cassette_for_decision is None:
            raise RuntimeError(
                "cassette_forensics module not available; "
                "cannot reconstruct cassettes"
            )

        conn = self.pool.getconn()
        try:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT id, timestamp, action_type, node, previous_value,
                       applied_value, reason, previous_hash, current_hash,
                       cassette_version, cassette_hash, cassette_snapshot,
                       input_data, policy_parameters, decision_output
                FROM ledger_entries
                WHERE id = %s AND record_kind = 'governance_decision'
            """, (decision_id,))

            row = cursor.fetchone()
            if not row:
                raise ValueError(f"Decision {decision_id} not found")

            decision_dict = {
                "id": row[0],
                "timestamp": row[1].isoformat() if row[1] else None,
                "action_type": row[2],
                "node": row[3],
                "previous_value": row[4],
                "applied_value": row[5],
                "reasoning": row[6],
                "previous_hash": row[7],
                "current_hash": row[8],
                "cassette_version": row[9],
                "cassette_hash": row[10],
                "cassette_snapshot": self._as_json(row[11]),
                "input_data": self._as_json(row[12]),
                "policy_parameters": self._as_json(row[13]),
                "output": self._as_json(row[14]),
            }

            # Reconstruct cassette and verify integrity
            cassette_proof = reconstruct_cassette_for_decision(decision_dict)

            # The cassette check above covers the cassette snapshot only. Recompute this
            # row's own hash too, so a decision edited in the database (triggers disabled
            # by an owner) is not served to a reviewer as verified.
            cursor.execute("SELECT * FROM ledger_entries WHERE id = %s", (decision_id,))
            full = dict(zip([c[0] for c in cursor.description], cursor.fetchone()))
            try:
                from twin_custody import recompute_current_hash
                row_ok = recompute_current_hash(full) == full.get("current_hash")
            except Exception:  # cannot recompute: not verified, never assumed fine
                row_ok = False
            cassette_proof["row_hash_verified"] = row_ok
            # The hash needs no key, so a row somebody put there has a right one too.
            # None: this process holds no key to ask with.
            answer = self._judged(cursor, whole_rows(cursor, "id = %s", (decision_id,)))[decision_id][0]
            cassette_proof["written_by_this_ledger"] = None if answer == UNCHECKED else answer == COUNTED
            if not row_ok or cassette_proof["written_by_this_ledger"] is False:
                cassette_proof["integrity_verified"] = False

            return {
                "decision": decision_dict,
                "cassette_proof": cassette_proof,
            }
        finally:
            self.pool.putconn(conn)

    def validate_cassette_snapshot_chain(self) -> Dict[str, Any]:
        """Audit the ledger to prove all cassette snapshots are
        consistent and uncorrupted.

        Used for regulatory audits: "Prove your cassette snapshots are real."

        Returns:
        {
            "total_decisions": N,
            "snapshots_verified": M,
            "corrupted": [],
            "pre_migration": [],
            "all_ok": True/False
        }
        """
        if reconstruct_cassette_for_decision is None:
            raise RuntimeError(
                "cassette_forensics module not available; "
                "cannot validate cassette snapshots"
            )
        
        if compute_cassette_hash is None:
            raise RuntimeError(
                "cassette_forensics module not available; "
                "cannot compute cassette hashes"
            )

        # Retrieve all decisions
        all_decisions = self.get_decisions(limit=None)

        result = {
            "total_decisions": len(all_decisions),
            "snapshots_verified": 0,
            "corrupted": [],
            "pre_migration": [],
            "all_ok": True,
        }

        for decision in all_decisions:
            decision_id = decision.get("id")
            stored_cassette_snapshot = decision.get("cassette_snapshot")
            stored_cassette_hash = decision.get("cassette_hash")

            if not stored_cassette_snapshot:
                result["pre_migration"].append(decision_id)
                continue

            try:
                # Reconstruct cassette from decision record
                reconstruct_cassette_for_decision(decision)
                
                # Explicit hash verification: compute hash of stored snapshot
                # and compare against stored cassette_hash
                computed_hash = compute_cassette_hash(stored_cassette_snapshot)
                if computed_hash != stored_cassette_hash:
                    result["corrupted"].append({
                        "decision_id": decision_id,
                        "error": f"cassette_hash mismatch: stored={stored_cassette_hash[:8]}..., computed={computed_hash[:8]}..."
                    })
                    result["all_ok"] = False
                else:
                    result["snapshots_verified"] += 1
                    
            except ValueError as e:
                result["corrupted"].append(
                    {"decision_id": decision_id, "error": str(e)}
                )
                result["all_ok"] = False

        return result

    def verify_chain(self, mode: str = "strict") -> Dict:
        """Verify ledger integrity: chain links AND content hash recomputation.

        Checks both that previous_hash links form an unbroken chain AND that
        each row's current_hash matches a fresh recomputation from its contents.
        Detects in-place tampering (e.g., flipping decision_output.approved).

        When any attestation key is configured (current, PREVIOUS, or
        RETIRED), ALSO checks the keyed attestation on each row's authorized_by
        claim: a row whose authorized_by string was altered after writing is
        reported as a violation even if current_hash was recomputed to keep the
        unkeyed SHA-256 chain self-consistent. A row signed by a key this
        deployment does not hold at all (UNKNOWN_KEY) is ALWAYS a violation; a
        row signed by a deliberately retired key (RETIRED_KEY) is a violation
        only when enforcement is on. This check attests writer-authenticity and
        integrity of the claim string only -- NOT that the named party held the
        authority claimed (see authorized_by_attestation.py). With no key
        configured, this method behaves exactly as before.
        """

        conn = self.pool.getconn()
        try:
            cursor = conn.cursor()
            _att_keys = attestation_keyset()
            _att_enforced = enforcement_required()
            # Fetch all columns needed to reconstruct canonical forms
            cursor.execute(f"SELECT {', '.join(_VERIFIED_COLUMNS)} FROM ledger_entries ORDER BY id ASC")  # nosec B608 (fixed names)
            
            rows = cursor.fetchall()
            
            # An empty table is OK only when no head anchor on disk says
            # the chain once held rows. An anchor present over an empty
            # table goes through the TRUNCATED check below like any other
            # chain. A configured location with no anchor file yet is a
            # ledger never appended to, and stays OK.
            _anchor_on_disk = self._head_anchor_path()
            # UNLOCKED: a lock is off or altered now, or this account can
            # change the ledger. The rows are still checked below; what can
            # no longer be said is that nothing could have changed them.
            unlocked = [f"Ledger: UNLOCKED ({p})" for p in self._append_only_problems(cursor)]
            if not rows and not unlocked and not (_anchor_on_disk and _os_for_anchor.path.exists(_anchor_on_disk)):
                return {"ok": True, "entries": 0, "violations": [], "unscreened": [],
                        "unevidenced": [], "downgraded": [], "unobligated": [],
                        "unlisted": []}
            
            violations = unlocked
            prev_hash = "genesis"
            # attestation_policy marker seen so far: from that row forward
            # an accountable claim without a signature is UNATTESTED.
            policy_from_row = None
            # decision_attestation row seen: from there on every decision is signed.
            signed_from_row = None
            # binding_attestation row seen: the same for cassette bindings.
            bindings_signed_from_row = None
            # evidence_attestation row seen: the same for contract and disclosure rows.
            evidence_signed_from_row = None
            signet_firsts_seen: Dict[str, Any] = {}
            not_ours: set = set()  # reported above all else; they set no floor for an honest row
            # First governance_decision carrying a subject_digest: from there
            # on an unbound decision is TRANSPLANTED (twin_custody.binding_downgrade).
            bound_from_row = None
            unbound: List[Any] = []
            events_walk, source_walk = EventWalk(), SourceWalk(_att_keys)
            cut_walk = CutWalk(_att_keys.signet)

            for row in rows:
                (row_id, record_kind, stored_prev, stored_current,
                 action_type, node, previous_value, applied_value, reason,
                 data, cassette_version, input_data, policy_parameters,
                 decision_output, cassette_hash,
                 cassette_code_hash, model_identity, authorized_by,
                 supersedes_id, supersedes_hash, outcome_obligation,
                 replaces_hash, ai_cost, shadow_run_hash, decision_hash,
                 authorized_by_sig, subject_digest, shuffle_seed) = row
                
                # Check chain link integrity
                if stored_prev != prev_hash:
                    violations.append(f"Entry {row_id}: chain broken (prev_hash mismatch)")
                
                # Reconstruct canonical form based on record type and recompute hash
                try:
                    # The witness's own rebuild, kind by kind, so the two cannot
                    # read one row two ways (twin_custody.canonical_form).
                    whole = dict(zip(_VERIFIED_COLUMNS, row))
                    canonical_entry = canonical_form(whole)
                    # The content pre-hash an abv3 signature covers: the
                    # entry without the signature.
                    row_prehash = _content_prehash(canonical_entry)
                    loose = no_writer_leaves(whole)
                    if loose:
                        violations.append(f"Entry {row_id}: TAMPERED ({loose})")

                    # Recompute hash from canonical form
                    recomputed_hash = hashlib.sha256(
                        json.dumps(canonical_entry, sort_keys=True, default=str).encode()
                    ).hexdigest()

                    # Check for tampering
                    if recomputed_hash != stored_current:
                        violations.append(
                            f"Entry {row_id}: content hash mismatch "
                            f"(stored={stored_current[:8]}..., "
                            f"recomputed={recomputed_hash[:8]}...)"
                        )

                    # TACK Layer 5 receipt checks, the same two the witness
                    # runs (twin_custody.verify_subject_binding and
                    # verify_shuffle_seed_row), so the primary verifier and
                    # the witness agree. Both are independent of the chain
                    # above: an attacker who recomputes current_hash after
                    # moving a digest or choosing a seed is still caught,
                    # because the digest is recomputed from the content and
                    # the seed is re-derived under the key.
                    subject_ok, subject_detail = verify_subject_binding(whole)
                    if not subject_ok:
                        violations.append(f"Entry {row_id}: {subject_detail}")
                    # The CNS gate record and the binding cutover: the same
                    # two functions the witness runs, so both verifiers reach
                    # the same interpretation of the same decision.
                    downgrade = None
                    if record_kind == "governance_decision":
                        gate_row = {"record_kind": record_kind,
                                    "cassette_version": cassette_version,
                                    "decision_output": decision_output,
                                    "subject_digest": subject_digest}
                        gate_ok, gate_detail = verify_gate_record(gate_row)
                        if not gate_ok:
                            violations.append(f"Entry {row_id}: {gate_detail}")
                        downgrade = binding_downgrade(gate_row, bound_from_row)
                        if bound_from_row is None and subject_digest:
                            bound_from_row = row_id
                        if not subject_digest:
                            unbound.append(row_id)
                    if shuffle_seed:
                        seed_status, seed_detail = _verify_shuffle_seed(
                            shuffle_seed, stored_prev, record_kind, _att_keys)
                        seed_ok = seed_status == _SEED_STATUS_OK or (
                            seed_status == _SEED_STATUS_RETIRED_KEY and not _att_enforced)
                        if not seed_ok:
                            violations.append(
                                f"Entry {row_id}: SEED_FORGED "
                                f"({seed_detail or seed_status})"
                            )

                    # Keyed attestation check on the authorized_by claim.
                    # Independent of the SHA-256 chain above: catches an
                    # authorized_by edit even when current_hash was recomputed
                    # to match. Only runs when this deployment holds at least
                    # one attestation key. A NULL signature (unattested row) is
                    # never a violation. INVALID (tampering) and UNKNOWN_KEY
                    # (signed by a key we do not hold in any role) are always
                    # violations; RETIRED_KEY (signed by a deliberately
                    # distrusted key) is a violation only under enforcement.
                    if not _att_keys.is_empty():
                        att_status, att_detail = verify_authorized_by_signature(
                            {
                                "authorized_by": authorized_by,
                                _AUTHORIZED_BY_SIG_FIELD: authorized_by_sig,
                                "previous_hash": stored_prev,
                                "record_kind": record_kind,
                                "id": row_id,
                            },
                            _att_keys,
                            content_prehash=row_prehash,
                        )
                        if att_status in (_ATT_STATUS_INVALID, _ATT_STATUS_UNKNOWN_KEY):
                            not_ours.add(row_id)
                        if att_status == _ATT_STATUS_INVALID:
                            violations.append(
                                f"Entry {row_id}: authorized_by attestation "
                                f"invalid ({att_detail})"
                            )
                        elif att_status == _ATT_STATUS_UNKNOWN_KEY:
                            violations.append(
                                f"Entry {row_id}: authorized_by signed by an "
                                f"unrecognised key ({att_detail})"
                            )
                        elif (att_status == _ATT_STATUS_RETIRED_KEY
                              and _att_enforced):
                            violations.append(
                                f"Entry {row_id}: authorized_by signed by a "
                                f"retired key and attestation is enforced "
                                f"({att_detail})"
                            )
                    if downgrade:  # after the signature, as the witness has it: the first finding names the fault
                        violations.append(f"Entry {row_id}: {downgrade}")

                    # UNATTESTED: an accountable claim with no signature on a
                    # row written after attestation was enforced. Presence,
                    # not validity, so it needs no key; validity is the check
                    # above. Rows before the marker are untouched.
                    if (policy_from_row is not None and authorized_by
                            and not authorized_by_sig):
                        not_ours.add(row_id)
                        violations.append(
                            f"Entry {row_id}: UNATTESTED (authorized_by "
                            f"{authorized_by!r} carries no signature; attestation "
                            f"has been enforced since entry {policy_from_row})"
                        )
                    else:
                        claim_row = {"record_kind": record_kind, "authorized_by": authorized_by,
                                     _AUTHORIZED_BY_SIG_FIELD: authorized_by_sig}
                        unsigned = (unsigned_decision(claim_row, signed_from_row)
                                    or unsigned_binding(claim_row, bindings_signed_from_row)
                                    or unsigned_evidence(claim_row, evidence_signed_from_row)
                                    or nameless_row(claim_row, policy_from_row))
                        if unsigned:
                            not_ours.add(row_id)
                            violations.append(f"Entry {row_id}: UNATTESTED ({unsigned})")
                    other = cut_walk.see(whole)
                    if other:
                        violations.append(f"Entry {row_id}: TAMPERED ({other[1]})")
                    late = outdated_signature(whole, signet_firsts_seen, _att_keys)
                    if late:
                        not_ours.add(row_id)
                        violations.append(f"Entry {row_id}: UNATTESTED ({late})")
                    stray = events_walk.see(whole)
                    if stray:
                        not_ours.add(stray[0])
                        violations.append(f"Entry {stray[0]}: UNATTESTED ({stray[1]})")
                    false = source_walk.see(whole, believed=row_id not in not_ours)
                    if false:
                        not_ours.add(false[0])
                        violations.append(f"Entry {false[0]}: UNATTESTED ({false[1]})")
                    note_signet_key(whole, _att_keys, signet_firsts_seen)
                    if record_kind == DECISION_ATTESTATION_RECORD_KIND and signed_from_row is None:
                        signed_from_row = row_id
                    if (record_kind == BINDING_ATTESTATION_RECORD_KIND
                            and bindings_signed_from_row is None):
                        bindings_signed_from_row = row_id
                    if (record_kind == EVIDENCE_ATTESTATION_RECORD_KIND
                            and evidence_signed_from_row is None):
                        evidence_signed_from_row = row_id
                    if record_kind == ATTESTATION_POLICY_RECORD_KIND and policy_from_row is None:
                        policy_from_row = row_id

                except Exception as e:
                    violations.append(f"Entry {row_id}: hash recomputation failed ({e})")

                prev_hash = stored_current

            if cut_walk.end():
                violations.append(f"Chain: TRUNCATED ({cut_walk.end()})")
            for cut in (events_walk.end(), source_walk.end()):
                if cut:
                    violations.append(f"Entry {cut[0]}: UNATTESTED ({cut[1]})")

            # TRUNCATED: the chain against its external head anchor, when
            # one is configured. Fewer rows than the anchor sealed, or a
            # different hash at the anchored position, means the tail was
            # cut or the chain rebuilt; rows appended since are expected.
            anchor_path = self._head_anchor_path()
            if anchor_path:
                try:
                    anchor = read_head_anchor(anchor_path)
                    failing = check_head_anchor(
                        [{"id": r[0], "current_hash": r[3]} for r in rows],
                        anchor, _att_keys, min(signet_firsts_seen.values(), default=None))
                except CustodyError as exc:
                    failing = (None, "TRUNCATED", str(exc))
                if failing is not None:
                    where = f"Entry {failing[0]}" if failing[0] is not None else "Chain"
                    violations.append(f"{where}: TRUNCATED ({failing[2]})")

            # UNSCREENED: a decision not screened by a live regulatory lens
            # that earlier decisions for the same node were screened by,
            # with no recorded removal between them (governance/lens_floor).
            # Read from the hashed output each decision row already carries.
            # Reported under its own key and NOT counted as a violation,
            # so "ok" and strict mode are what they were, unless a
            # floor_policy row has said the lens floor is enforced: from
            # that row forward it is a violation, the way UNATTESTED is
            # after an attestation_policy row.
            unscreened = []
            written = [r for r in rows if r[0] not in not_ours]
            def _decision_output(r):
                if r[1] != "governance_decision":
                    return None
                try:
                    return self._as_json(r[13])
                except (ValueError, TypeError):  # TypeError: a JSON scalar in the cell
                    return None  # unreadable output: already reported above

            def _floor_policy_body(r):
                if r[1] != FLOOR_POLICY_RECORD_KIND:
                    return None
                try:
                    return self._as_json(r[9])
                except (ValueError, TypeError):
                    return None  # unreadable marker: sets nothing

            for unscreened_id, detail, enforced_from in lens_floor_findings(
                    {"id": r[0], "record_kind": r[1], "node": r[5],
                     "cassette_version": r[10], "authorized_by": r[17],
                     "output": _decision_output(r), "data": _floor_policy_body(r)}
                    for r in written):
                if enforced_from is None:
                    unscreened.append(
                        f"Entry {unscreened_id}: {LENS_FLOOR_UNSCREENED} ({detail})")
                else:
                    violations.append(
                        f"Entry {unscreened_id}: {LENS_FLOOR_UNSCREENED} ({detail}; "
                        f"the lens floor has been enforced since entry {enforced_from})")

            # UNEVIDENCED: a decision written with no observed events on a
            # node whose earlier decisions carried them
            # (governance/evidence_floor). Read from the hashed input each
            # decision and observed_event row already carries. A report
            # under its own key, like UNSCREENED, until a floor_policy row
            # says the evidence floor is enforced.
            unevidenced = []
            def _policy(r):
                if r[1] != "governance_decision":
                    return None
                try:
                    return self._as_json(r[12])
                except (ValueError, TypeError):
                    return None  # unreadable policy: already reported above

            def _hashed_input(r):
                if r[1] not in ("governance_decision", "observed_event"):
                    return None
                try:
                    return self._as_json(r[11])
                except (ValueError, TypeError):
                    return None  # unreadable input: already reported above

            for unevidenced_id, detail, enforced_from in evidence_floor_findings(
                    {"id": r[0], "record_kind": r[1], "node": r[5],
                     "authorized_by": r[17], "input_data": _hashed_input(r),
                     "data": _floor_policy_body(r)}
                    for r in written):
                if enforced_from is None:
                    unevidenced.append(
                        f"Entry {unevidenced_id}: {EVIDENCE_FLOOR_UNEVIDENCED} ({detail})")
                else:
                    violations.append(
                        f"Entry {unevidenced_id}: {EVIDENCE_FLOOR_UNEVIDENCED} ({detail}; "
                        f"the evidence floor has been enforced since entry {enforced_from})")

            # DOWNGRADED: a decision sealed under a weaker epistemic mode
            # than its node's decisions had been, with no named release
            # between them (governance/strictness_floor). Read from the
            # hashed output. A report under its own key until a
            # floor_policy row says the strictness floor is enforced.
            downgraded = []
            for downgraded_id, detail, enforced_from in strictness_floor_findings(
                    {"id": r[0], "record_kind": r[1], "node": r[5],
                     "authorized_by": r[17], "output": _decision_output(r),
                     "input_data": _hashed_input(r), "policy_parameters": _policy(r),
                     "model_identity": r[16], "outcome_obligation": r[20],
                     "data": _floor_policy_body(r)}
                    for r in written):
                if enforced_from is None:
                    downgraded.append(
                        f"Entry {downgraded_id}: {STRICTNESS_FLOOR_DOWNGRADED} ({detail})")
                else:
                    violations.append(
                        f"Entry {downgraded_id}: {STRICTNESS_FLOOR_DOWNGRADED} ({detail}; "
                        f"the strictness floor has been enforced since entry {enforced_from})")

            # UNOBLIGATED: a decision whose sealed policy enables outcome
            # obligations but which records none (governance/
            # obligation_coverage). A report, never a violation.
            from governance.obligation_coverage import UNOBLIGATED, unobligated_findings
            unobligated = [
                f"Entry {row_id}: {UNOBLIGATED} ({detail})"
                for row_id, detail in unobligated_findings(
                    {"id": r[0], "record_kind": r[1], "policy_parameters": _policy(r),
                     "outcome_obligation": r[20]}
                    for r in written)]

            # UNLISTED: an observed event no decision lists (governance/
            # event_coverage). A report, never a violation.
            from governance.event_coverage import UNLISTED, unlisted_findings
            unlisted = [
                f"Entry {row_id}: {UNLISTED} ({detail})"
                for row_id, detail in unlisted_findings(
                    {"id": r[0], "record_kind": r[1], "input_data": _hashed_input(r),
                     "output": _decision_output(r)}
                    for r in rows)]

            ok = len(violations) == 0
            
            if mode == "strict" and violations:
                raise Exception(f"Ledger verification failed: {violations}")
            
            result = {
                "ok": ok,
                "entries": len(rows),
                "violations": violations,
                "unscreened": unscreened,
                "unevidenced": unevidenced,
                "downgraded": downgraded,
                "unobligated": unobligated,
                "unlisted": unlisted,
            }
            # Every time a person accepted a chain that did not match its
            # anchor. Not a violation; an auditor should still see it. Present
            # only when there are any.
            resealed = []
            for r in rows:
                if r[1] == ANCHOR_RESEAL_RECORD_KIND:
                    body = self._as_json(r[9])
                    body = body if isinstance(body, dict) else {}
                    resealed.append(
                        f"Entry {r[0]}: RESEALED (accepted by {r[17]}: {body.get('why')}; "
                        f"at the time: {body.get('found')})")
            if resealed:
                result["resealed"] = resealed
            # Decisions written before binding began: verified as rows, not
            # as bound verdicts (twin_custody.unbound_decisions). Present
            # only when there are any, so a chain without them reports
            # exactly what it always has.
            if unbound:
                result["unbound_decisions"] = unbound
            # Statements a source numbered and this chain does not hold
            # (source_statement.unaccounted). A report; only when there are any.
            gaps = unaccounted({"record_kind": r[1], "decision_output": _decision_output(r)} for r in written)
            if gaps:
                result["unaccounted"] = [
                    f"Source {source}: statement {first}" + (f" to {last}" if last > first else "")
                    + " is not on this chain" for source, found in gaps.items() for first, last in found]
            return result
        finally:
            self.pool.putconn(conn)

    def reconstruct_decision(self, row_id: int) -> Dict[str, Any]:
        """Replay a governance_decision from its persisted observed_event
        stream and compare the recomputed assembly against what the row
        recorded. Read-only: opens no write transaction, mutates nothing.

        This is the payoff of persisting the events (append_decision's
        observed_events arg): a decision row on its own can be shown to be
        UNTAMPERED (verify_chain / the twin), but only replaying the
        observations it was built from shows it is REPRODUCIBLE -- that the
        recorded provenance map and estimated-field set are what
        assemble_episode actually produces from those events.

        Verifies the REDUCER layer only. Re-judging tier/score needs the
        governing cassette rebuilt from its snapshot into a judgeable object,
        which is not done here -- see the 'rejudged' key, always False for
        now.

        Returns a dict:
          ok               -- bool: every checked field matched
          reason           -- str: why not, when ok is False
          row_id, episode_id, event_count
          reducer_version_recorded / _current  -- and reducer_drift bool
          checks           -- {field: {"recorded":.., "recomputed":.., "match":bool}}
          rejudged         -- False (documented limitation)
        """
        try:
            from event_v1 import (assemble_episode, make_event,
                                  REDUCER_VERSION)
        except Exception as exc:  # pragma: no cover - import wiring
            return {"ok": False, "reason": f"event_v1 unavailable: {exc}",
                    "row_id": row_id}

        conn = self.pool.getconn()
        try:
            cursor = conn.cursor()
            cursor.execute("""
                SELECT record_kind, input_data, cassette_version
                FROM ledger_entries WHERE id = %s
            """, (row_id,))
            drow = cursor.fetchone()
            if drow is None:
                return {"ok": False, "reason": f"no ledger row with id {row_id}",
                        "row_id": row_id}
            record_kind, input_data, cassette_version = drow
            if record_kind != "governance_decision":
                return {"ok": False,
                        "reason": f"row {row_id} is a {record_kind!r}, not a "
                                  f"governance_decision",
                        "row_id": row_id}

            idata = self._as_json(input_data) or {}
            kernel = idata.get("kernel") or {}
            source_events = list(kernel.get("source_events") or [])
            if not source_events:
                return {"ok": False,
                        "reason": "decision row carries no kernel.source_events -- "
                                  "it was written before the observed-event layer, "
                                  "or with observed_events omitted",
                        "row_id": row_id}

            cursor.execute("""
                SELECT input_data FROM ledger_entries
                WHERE record_kind = 'observed_event'
                  AND input_data->>'event_id' = ANY(%s)
            """, (source_events,))
            bodies = [self._as_json(r[0]) or {} for r in cursor.fetchall()]

            missing = set(source_events) - {b.get("event_id") for b in bodies}
            if missing:
                return {"ok": False,
                        "reason": f"observed_event rows missing for "
                                  f"{sorted(missing)!r} -- the stream is incomplete",
                        "row_id": row_id, "event_count": len(bodies)}

            episode_ids = {b.get("episode_id") for b in bodies}
            if len(episode_ids) != 1:
                return {"ok": False,
                        "reason": f"events span episodes {sorted(episode_ids)!r}",
                        "row_id": row_id, "event_count": len(bodies)}
            episode_id = episode_ids.pop()
            domain = (bodies[0].get("domain") if bodies else None) or "unknown"
            reducer_recorded = sorted({b.get("reducer_version") for b in bodies})

            events = [
                make_event(
                    event_id=b["event_id"], episode_id=b["episode_id"],
                    domain=b["domain"], kind=b["kind"],
                    occurred_at=b["occurred_at"], observed_at=b["observed_at"],
                    source=b["source"], provenance=b["provenance"],
                    fields=b.get("fields") or {}, method=b.get("method"),
                    detail=b.get("detail") or {},
                    schema_version=b.get("schema_version", 1),
                    reducer_version=b.get("reducer_version"),
                )
                for b in bodies
            ]

            ep_inputs = kernel.get("episode_inputs") or {}
            assembly = assemble_episode(
                episode_id=episode_id, domain=domain,
                requested=ep_inputs.get("requested") or {},
                events=events,
                outcome_reasons=tuple(ep_inputs.get("outcome_reasons") or ()),
                attributes=ep_inputs.get("attributes") or {},
            )

            checks: Dict[str, Any] = {}
            def _check(name, recorded, recomputed):
                match = recorded == recomputed
                checks[name] = {"recorded": recorded, "recomputed": recomputed,
                                "match": match}
                return match

            _check("source_events",
                   sorted(source_events), sorted(assembly.source_events))
            if "field_provenance" in kernel:
                _check("field_provenance",
                       kernel.get("field_provenance"), assembly.provenance)
            if "estimated_fields" in kernel:
                _check("estimated_fields",
                       sorted(kernel.get("estimated_fields") or []),
                       sorted(assembly.estimated_fields))

            failed = [k for k, v in checks.items() if not v["match"]]
            # An ok verdict requires at least one CONTENT check (not just the
            # event-id list): a row with tampered fields on every event but an
            # intact source_events list would otherwise pass on nothing.
            content_checked = bool({"field_provenance", "estimated_fields"}
                                   & set(checks))
            reducer_drift = (len(reducer_recorded) != 1
                             or reducer_recorded[0] != REDUCER_VERSION)

            if failed:
                ok = False
                reason = (f"replayed assembly diverges from the recorded summary "
                          f"on: {', '.join(failed)}")
            elif not content_checked:
                ok = False
                reason = ("decision summary carries no field_provenance or "
                          "estimated_fields -- the event bodies cannot be "
                          "verified against it, only their ids")
            elif reducer_drift:
                ok = False
                reason = (f"assembly matched, but events were recorded under "
                          f"reducer {reducer_recorded!r} and this build is "
                          f"{REDUCER_VERSION!r} -- recomputed under the newer fold")
            else:
                ok = True
                reason = ""

            return {
                "ok": ok,
                "reason": reason,
                "row_id": row_id,
                "episode_id": episode_id,
                "event_count": len(bodies),
                "content_verified": content_checked and not failed,
                "reducer_version_recorded": reducer_recorded,
                "reducer_version_current": REDUCER_VERSION,
                "reducer_drift": reducer_drift,
                "checks": checks,
                "rejudged": False,
            }
        except (AttributeError, KeyError, TypeError, ValueError) as exc:
            # Events are not signed, so one of another shape may stand under an id this decision lists.
            return {"ok": False, "reason": f"the recorded events cannot be replayed ({type(exc).__name__}: {exc})",
                    "row_id": row_id}
        finally:
            self.pool.putconn(conn)

    def sid_exists(self, call_sid: str) -> bool:
        """Check whether a call with this sid has already been recorded.

        Used by the harness to reject duplicate submissions before any
        processing happens (Option A: hard reject). The partial unique
        index on call_sid (WHERE call_sid IS NOT NULL) is the DB-level
        backstop for races this check can't catch.
        """
        conn = self.pool.getconn()
        try:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT 1 FROM ledger_entries WHERE call_sid = %s LIMIT 1;",
                (call_sid,)
            )
            return cursor.fetchone() is not None
        finally:
            self.pool.putconn(conn)

    def episode_decision_digests(self, episode_id: str) -> List[Optional[str]]:
        """The episode digest each recorded governance_decision for this
        episode_id sealed in its output, oldest first; None for a row
        written before decisions sealed one. Lets a caller that found the
        episode already recorded tell a redelivery (same digest) from a
        changed resubmission under the same id (another digest)."""
        return [(row["decision_output"] or {}).get("episode_digest")
                for row in self._episode_decisions(episode_id)]

    def _episode_decisions(self, episode_id: str) -> List[Dict[str, Any]]:
        """The whole decision rows for this episode_id that count, oldest
        first. UnvouchedRowError when there are some and none counts: the
        episode is neither decided nor free to decide (one original per
        episode, idx_unique_original_decision), and only a person can say what
        happened."""
        conn = self.pool.getconn()
        try:
            cursor = conn.cursor()
            rows = whole_rows(cursor, "record_kind = 'governance_decision' "
                                      "AND input_data->>'episode_id' = %s", (episode_id,))
            counted = self._less(cursor, rows)
        finally:
            self.pool.putconn(conn)
        if rows and not counted:
            raise UnvouchedRowError(
                f"Episode {episode_id} has a decision on the chain (row {rows[0]['id']}) that this ledger "
                f"cannot say it wrote, so it is not taken as decided. Run scripts/verify_ledger.py")
        return counted

    def recorded_event_ids(self, event_ids: List[str]) -> List[str]:
        """Which of these observed event ids are already on the chain (each
        is recorded once: idx_unique_observed_event_id)."""
        if not event_ids:
            return []
        conn = self.pool.getconn()
        try:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT input_data->>'event_id' FROM ledger_entries "
                "WHERE record_kind = 'observed_event' "
                "AND input_data->>'event_id' = ANY(%s) ORDER BY id;",
                (list(event_ids),)
            )
            return [row[0] for row in cursor.fetchall()]
        finally:
            self.pool.putconn(conn)

    def latest_episode_decision_hash(self, episode_id: str) -> Optional[str]:
        """The current_hash of the newest governance_decision recorded for
        this episode_id, or None. A correction under the same id replaces
        this one (replaces_hash), so the newest is the one still in force."""
        rows = self._episode_decisions(episode_id)
        return rows[-1]["current_hash"] if rows else None

    def decision_in_force(self, episode_id: str) -> Optional[Tuple[Dict[str, Any], str]]:
        """The newest governance_decision for this episode_id, whole, and
        what its signature says (authorized_by_attestation's statuses; a row
        whose hash is not the hash of its content is "invalid"), or None when
        there is no decision. A signature that holds on a decision that is not
        to be acted on for another reason, such as a case no source signed,
        gives the answer of counted_rows instead. The chain it sits in is not
        checked: verify_chain answers for that."""
        conn = self.pool.getconn()
        try:
            cursor = conn.cursor()
            cursor.execute(
                f"SELECT {', '.join(SHIPPED_COLUMNS)} FROM ledger_entries "  # nosec B608 (fixed names)
                "WHERE record_kind = 'governance_decision' "
                "AND input_data->>'episode_id' = %s ORDER BY id DESC LIMIT 1;",
                (episode_id,))
            values = cursor.fetchone()
            if values is None:
                return None
            row = dict(zip(SHIPPED_COLUMNS, values))
            status = self._judge().checker(cursor)(row)[0]
            judged = self._judged(cursor, [row])[row["id"]][0]
            return row, judged if status == _SEED_STATUS_OK and judged != COUNTED else status
        finally:
            self.pool.putconn(conn)

    def said_about_decision(self, decision_hash: str, episode_id: str) -> Dict[str, List[Dict[str, Any]]]:
        """What other rows say about one decision, for somebody about to act
        on it. `contested`: a supersession of it, or a person's override or
        escalation. Counted whoever wrote the row and whatever its signature
        says: a false one stops an action, and a real one left out would let
        it go. `disclosed`: every finding a live lens put on the chain for
        this episode, those of an earlier attempt that failed included. Each
        row comes with its signature status."""
        conn = self.pool.getconn()
        try:
            cursor = conn.cursor()
            cursor.execute(
                f"SELECT {', '.join(SHIPPED_COLUMNS)} FROM ledger_entries "  # nosec B608 (fixed names)
                "WHERE (record_kind = 'decision_supersession' AND supersedes_hash = %s) "
                "OR (record_kind = 'human_selection' AND decision_hash = %s "
                "    AND data->>'human_selection' IS DISTINCT FROM 'concur') "
                "OR (record_kind = 'regulatory_disclosure' AND data->>'subject' = %s) ORDER BY id;",
                (decision_hash, decision_hash, episode_id))
            rows = [dict(zip(SHIPPED_COLUMNS, values)) for values in cursor.fetchall()]
            check = self._judge().checker(cursor)
            found: Dict[str, List[Dict[str, Any]]] = {"contested": [], "disclosed": []}
            for row in rows:
                data = _fields(row["data"])
                disclosed = row["record_kind"] == "regulatory_disclosure"
                found["disclosed" if disclosed else "contested"].append({
                    "id": row["id"], "record_kind": row["record_kind"], "by": row["authorized_by"],
                    "signature": check(row)[0],
                    **({"lens": row["cassette_version"], "check": data.get("check"), "action": data.get("action"),
                        "finding": row["decision_output"]} if disclosed
                       else {"said": data.get("human_selection") or "superseded"})})
            return found
        finally:
            self.pool.putconn(conn)

    def episode_decision_exists(self, episode_id: str) -> bool:
        """Check whether a governance_decision for this episode_id has
        already been recorded.

        Same role as sid_exists above, for consumers built on
        GovernanceHarness's domain-agnostic Episode path instead of the
        telephony call_sid column: a redelivery-safe pre-check a caller
        runs BEFORE invoking GovernanceHarness.process() again, so a
        crash-between-commit-and-ack redelivery is recognized as
        already-done rather than written a second time.
        episode_id lives inside the JSONB input_data column
        (GovernanceHarness._write_decision's record shape), not a
        dedicated column the way call_sid is. This is a pre-check only:
        under real concurrency two callers can both see False. The
        guarantee is append_decision's check under the ledger lock, with
        idx_unique_original_decision as the database backstop.

        Raises UnvouchedRowError when the only decision there is one this
        ledger cannot say it wrote.
        """
        return bool(self._episode_decisions(episode_id))

    def find_episode_duplicates(self) -> Dict[str, List[Dict[str, Any]]]:
        """Read-only scan for decisions the episode-uniqueness rule forbids:
        episode ids with more than one original decision, and decisions
        replaced more than once. Each entry lists the offending rows (id,
        current_hash) in chain order. Changes nothing: the chain is
        append-only, and what to do about old duplicates is an owner call."""
        conn = self.pool.getconn()
        try:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT input_data->>'episode_id', id, current_hash FROM ledger_entries "
                "WHERE record_kind = 'governance_decision' AND replaces_hash IS NULL "
                "AND input_data->>'episode_id' IN ("
                "  SELECT input_data->>'episode_id' FROM ledger_entries "
                "  WHERE record_kind = 'governance_decision' AND replaces_hash IS NULL "
                "  AND input_data->>'episode_id' IS NOT NULL "
                "  GROUP BY 1 HAVING COUNT(*) > 1) ORDER BY id;")
            originals = [{"episode_id": e, "id": i, "current_hash": h}
                         for e, i, h in cursor.fetchall()]
            cursor.execute(
                "SELECT replaces_hash, id, current_hash FROM ledger_entries "
                "WHERE record_kind = 'governance_decision' AND replaces_hash IN ("
                "  SELECT replaces_hash FROM ledger_entries "
                "  WHERE record_kind = 'governance_decision' AND replaces_hash IS NOT NULL "
                "  GROUP BY 1 HAVING COUNT(*) > 1) ORDER BY id;")
            replaced = [{"replaces_hash": r, "id": i, "current_hash": h}
                        for r, i, h in cursor.fetchall()]
            return {"duplicate_originals": originals, "replaced_more_than_once": replaced}
        finally:
            self.pool.putconn(conn)

    def close(self):
        """Close connection pool"""
        self.pool.closeall()
