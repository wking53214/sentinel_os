"""sentinel_worker.py -- the piece that actually does the work the
transmission queue was built to protect.

One worker = one long-lived harness (cassette loaded once, Postgres pool
held open, Claude client held open if configured) pulling jobs off
TransmissionQueue in a loop. Multiple worker processes run side by side;
the queue's claim fencing is what makes that safe.

HARNESS (2026-08-07): re-pointed from IcebergProductionHarness onto
GovernanceHarness (governance_harness.py), the domain-agnostic kernel
harness -- swap_cassette() covers both the fixed-per-client case and a
future multi-tenant one without redoing this migration later.
GovernanceHarness refuses any cassette declaring CAPABILITY_TELEPHONY_
INGEST (the inverse of IcebergProductionHarness's own posture), so this
worker no longer governs Twilio call traffic -- it governs
MortgageCassette decisions instead (see main()). SentinelWorker's own
code below is UNCHANGED: it only ever calls
self.harness.process_call(job.payload), and GovernanceHarnessJobAdapter
(below) is what now sits behind that call, translating a queued job
payload into (Episode, issue_count) for GovernanceHarness.process() and
translating the result back into the exact process_call(payload)->dict
shape this file's ack/fail branching already depends on. See that
class's own docstring for the redelivery-dedup gap it closes --
GovernanceHarness has no equivalent to IcebergProductionHarness's
sid_exists() pre-check, so the adapter (via the new
PostgreSQLLedger.episode_decision_exists()) builds one.
production_harness.py/IcebergProductionHarness itself, and its other
consumers (resilient_harness.py, cassette_harness.py, the circuit-
breaker/production-harness test suites), are untouched -- they keep
running exactly as before.

BIAS/FAIR-LENDING SCREENING (2026-08-07): main() now inserts the CFPB
Reg B reference lens into a RegulatoryDeck, LIVE mode, flag-only, and
hands it to GovernanceHarness via the new regulatory_deck attribute
(governance_harness.py). See the comment at the insertion site for
exact scope. GovernanceHarness itself stays domain-agnostic --
regulatory_deck is optional and defaults to None, so every other
caller (tests, any future non-mortgage cassette on this harness) is
byte-identical to before this was added. The deck is also now built
twin-client-ready for cohort-level dimensions 4-6 (SENTINEL_TWIN_
REPLICA_ID/RECEIVER_URL/SHIP_TOKEN, all unset by default -- no twin
is deployed in this repo's own configs, and standing one up is a
customer-infrastructure decision, not this entrypoint's to make).
Getting obligation_sweep.py's own sweep running on an actual schedule
is a separate, still-open piece -- see that module's docstring.

THE CENTRAL DESIGN DECISION: how a claimed job's outcome maps to
ack/fail is not "did process_call raise" -- it mostly doesn't, by
design (see production_harness.py's own comments on why ledger-write
failure is returned, not raised). It's decided from the *shape* of what
process_call returns, because that shape already encodes the exact
distinction this project has been burned by twice:

  duplicate_sid           -> ACK.  Not a new failure -- proof the
                              at-least-once/dedup contract worked. This
                              is precisely the crash-between-commit-
                              and-ack path the queue's docstring
                              promises is safe: a worker died after
                              committing to the ledger but before
                              acking, the job got redelivered, and the
                              ledger's own sid dedup caught it. Acking
                              here is what makes that promise true
                              rather than aspirational.
  episode_conflict         -> FAIL, data_corruption, non-retryable. The
                              episode id is recorded with other content:
                              a changed decision under a used id. It
                              needs a new episode id; acking it would
                              drop the change silently.
  correction_events_recorded
                           -> FAIL, data_corruption, non-retryable. A
                              declared correction re-sends an event id
                              already on the chain; each event is
                              recorded once, so it needs new event ids.
  parse failure            -> FAIL, data_corruption, non-retryable.
                              Bad input won't heal by retrying it.
  ledger_write_failed=True -> FAIL, retryable. THIS IS THE F-2 SHAPE:
                              a decision was made but not durably
                              recorded. Acking it would silently lose
                              the audit row all over again -- the one
                              outcome this whole system exists to
                              prevent. Never ack this branch.
  anything else            -> ACK. Includes governance_blocked=True:
                              a call the governor correctly rejected,
                              and durably recorded as rejected, is a
                              SUCCESSFULLY processed job. Only ledger
                              failure or bad input make a job a queue
                              failure -- a "no" from the governor is a
                              legitimate, complete outcome.
  harness raises            -> FAIL, reason from
                              TransmissionQueue.classify_exception().
                              Defensive: the harness's own contract is
                              to catch and report, not raise, but a
                              worker must never treat "I don't know
                              what happened" as success.

Reaping (crash recovery for OTHER workers' abandoned leases) runs on a
timer in a background thread per worker, not only on the worker's own
idle moments -- so recovery keeps happening even while every worker is
saturated with claimed jobs.

HEARTBEAT (2026-07-31): queue_schema.py's heartbeat() -- lease renewal
grafted in from the rebuild, per its own docstring the original v1 engine
"had NO lease renewal -- a lease could only expire" -- existed but was
never actually called anywhere in this file. A worker claimed a job with
the queue's default 30-second lease, then called process_call (a real
Claude API call, a Postgres write, and as of this session's own cohort-
equity-escalation work, sometimes a real network call to the twin) with
nothing renewing that lease while it ran. A slow call could outlive its
lease and get reaped and redelivered to a different worker while the
first worker was still legitimately working on it -- not a correctness
bug (the ledger's sid dedup already makes redelivery safe, same as the
crash-recovery path above; STALE from a lost heartbeat is handled the
same fenced way ack/fail already are, per queue_schema.py's own Outcome
docstring), but wasted work and a spurious retry/backoff. Fixed by having
the SAME reaper timer also heartbeat whichever job this worker currently
holds -- see start_reaper()'s docstring for why that reuses the existing
thread instead of spawning a new one per job.
"""
from __future__ import annotations

import argparse
import os
import signal
import threading
import uuid
from typing import Any, Dict, List, Optional, Tuple

from cassette_interface import Cassette
from episode import (
    Episode,
    EpisodeIntegrityError,
    make_episode,
    validate_episode,
)
from event_v1 import EventIntegrityError, EventV1, assemble_episode, make_event
from governance_harness import GovernanceHarness, episode_digest
from issue_count import count_issues
from governance.ledger_postgres import (SOURCE_FLOOR_IN_PRODUCTION, DecisionBlockedError, LedgerAnchorError,
                                        SourceRefused, UnvouchedRowError,
                                        recording_job, recording_statements)
from governance.signet_attestation import ENV_SOCKET, SignerUnavailable, signer_answers
from operational_resilience import setup_logging

from queue_schema import ClaimedJob, Outcome, Reason, TransmissionQueue

logger = setup_logging("SentinelWorker")


#: How long a worker that got no signature waits before it looks for the signer again.
SIGNER_RETRY_S = 5.0
SIGNER_RETRY_MAX_S = 60.0

# How long one case waits for the AI reviewer before the review counts as failed.
AI_REVIEW_TIMEOUT_S = 20.0


def _harness_config_from_env() -> dict:
    # The restricted runtime account, and no other: the worker neither needs
    # nor reads the owner login (POSTGRES_USER / POSTGRES_PASSWORD), and
    # scripts/bootstrap_ledger.py does what needs it. No default: a guessable
    # fallback would let a misconfigured deployment connect with a well-known
    # credential.
    for name in ("ICEBERG_LEDGER_RUNTIME_USER", "ICEBERG_LEDGER_RUNTIME_PASSWORD"):
        if not os.getenv(name):
            raise RuntimeError(f"{name} is not set")
    return {
        "postgres_host": os.getenv("POSTGRES_HOST", "localhost"),
        "postgres_port": int(os.getenv("POSTGRES_PORT", 5432)),
        "postgres_db": os.getenv("POSTGRES_DB", "iceberg"),
        "postgres_user": os.environ["ICEBERG_LEDGER_RUNTIME_USER"],
        "postgres_password": os.environ["ICEBERG_LEDGER_RUNTIME_PASSWORD"],
        "claude_api_key": os.getenv("CLAUDE_API_KEY"),
        # No cassette_domain here (IcebergProductionHarness's old config-
        # driven cassette lookup) -- GovernanceHarness takes a cassette
        # OBJECT directly (see main()), so a domain string has nothing
        # to select among and would be misleading to leave in.
    }


def _cassette_from_env():
    """The cassette this worker governs with: SENTINEL_CASSETTE names it
    (a cassettes/<name>_cassette.py file); unset keeps the original
    default, mortgage. Loaded through CassetteLoader, so it is validated
    before the worker starts."""
    from cassette_loader import CassetteLoader
    return CassetteLoader().load_cassette(os.getenv("SENTINEL_CASSETTE", "mortgage"))


def _regulatory_lens_name(cassette):
    """The lens to insert, or None for no deck. SENTINEL_REGULATORY_LENS
    wins ("none" turns the deck off); otherwise the cassette's own
    DEFAULT_REGULATORY_LENS, if it declares one."""
    name = os.getenv("SENTINEL_REGULATORY_LENS") or getattr(
        cassette, "DEFAULT_REGULATORY_LENS", None)
    return None if not name or name.lower() == "none" else name


def _precedent_spec_from_env():
    """The Binding Precedent lens to insert watch-only, or None.

    SENTINEL_PRECEDENT_RULEBOOK names a rulebook file and
    SENTINEL_PRECEDENT_ROSTER the reviewer roster the operator holds (see
    precedent_rulebook.py). Neither set: None, and nothing changes. One set
    without the other, or a rulebook or roster the loader refuses: raises
    RulebookError, so the worker does not start half-configured."""
    from precedent_rulebook import RulebookError, load_spec

    rulebook = os.getenv("SENTINEL_PRECEDENT_RULEBOOK")
    roster = os.getenv("SENTINEL_PRECEDENT_ROSTER")
    if not rulebook and not roster:
        return None
    if not rulebook or not roster:
        raise RulebookError("SENTINEL_PRECEDENT_RULEBOOK and SENTINEL_PRECEDENT_ROSTER "
                            "must be set together")
    return load_spec(rulebook, roster)


def _connection_lenses_from_env():
    """The lenses that connect HERALD and UAI-2 (docs/CONNECTIONS.md), or [].

    SENTINEL_HERALD_KEYS, a PEM file of trusted public keys, turns on the
    stated figures check; SENTINEL_HERALD_FACTORS names the factors it also
    compares. SENTINEL_AI_REVIEW_FIELDS, the exact fields an AI reviewer may
    be shown, turns on the case facts review, with UAI_PROVIDER, UAI_MODEL
    and the provider's own key variable; SENTINEL_AI_REVIEW_ON_CONCERN is
    flag (default) or block. None set: [], and neither package is imported.
    Half a configuration raises ValueError, so the worker does not start
    with a check its operator believes is on."""
    def listed(name):
        return [part.strip() for part in os.getenv(name, "").split(",") if part.strip()]

    keys, factors = os.getenv("SENTINEL_HERALD_KEYS"), listed("SENTINEL_HERALD_FACTORS")
    fields, on_concern = listed("SENTINEL_AI_REVIEW_FIELDS"), os.getenv("SENTINEL_AI_REVIEW_ON_CONCERN")
    if factors and not keys:
        raise ValueError("SENTINEL_HERALD_FACTORS is set without SENTINEL_HERALD_KEYS")
    if not fields:
        for name in ("SENTINEL_AI_REVIEW_ON_CONCERN", "UAI_PROVIDER", "UAI_MODEL"):
            if os.getenv(name):
                raise ValueError(f"{name} is set without SENTINEL_AI_REVIEW_FIELDS: list the fields "
                                 "the AI reviewer may be shown, or unset it")
    lenses = []
    try:
        if keys:
            from regulatory_cassettes.stated_figures import StatedFiguresLens, load_public_keys
            lenses.append(StatedFiguresLens(load_public_keys(keys), factors))
        if fields:
            import uai
            from regulatory_cassettes.case_facts_review import CaseFactsReviewLens
            connection = uai.connect(os.getenv("UAI_PROVIDER", ""), os.getenv("UAI_MODEL", ""),
                                     timeout_s=AI_REVIEW_TIMEOUT_S)
            lenses.append(CaseFactsReviewLens(connection, fields, on_concern or "flag"))
    except ModuleNotFoundError as exc:
        raise RuntimeError(f"a configured connection needs a package that is not installed ({exc.name}): "
                           "pip install --no-deps -r requirements-connections.txt") from exc
    return lenses


def _require_every_decision_recorded(cassette, deck) -> None:
    """Refuse to start when the cassette needs every case on the record and the
    deck would not write one below the governance trigger: the sender would be
    told a case is done while nothing was kept (SENTINEL_REGULATORY_LENS=none,
    or another lens, causes this)."""
    if getattr(cassette, "RECORDS_EVERY_DECISION", False) is not True:
        return
    if deck is None or not deck.records_every_decision():
        raise RuntimeError(
            f"cassette {cassette.get_config().name!r} requires a lens that records every "
            f"decision; unset SENTINEL_REGULATORY_LENS or set it to "
            f"{getattr(cassette, 'DEFAULT_REGULATORY_LENS', None)!r}")


def _require_signed_cases(ledger) -> None:
    """Refuse to start in production until a person has put the source floor on this ledger (owner decision 11).
    Without it whoever takes this program over can record a case nobody submitted, and every checker passes it."""
    if os.getenv("FORTRESS_ENV") == "production" and not ledger.source_required():
        raise RuntimeError(f"Security Exception: {SOURCE_FLOOR_IN_PRODUCTION}. Refusing to start.")


def _service_label(domain: str) -> str:
    """This program's name on the rows it signs: a service, not a person."""
    return f"sentinel_worker:{domain}"


def _regulatory_deck_from_env(ledger, lens_name="cfpb_reg_b", domain="mortgage",
                              precedent_spec=None, connection_lenses=()):
    """Build the bias/fair-lending RegulatoryDeck for main() -- see the
    BIAS/FAIR-LENDING SCREENING section of this module's own docstring
    for the full design. Pulled into its own function (mirrors
    _harness_config_from_env's reason for existing) so the env-var
    wiring is testable without running main()'s blocking worker loop.

    CFPB Reg B lens, LIVE mode, flag-only (block_on_placeholder stays
    at its default False). twin_client is nothing bespoke:
    obligation_sweep.py's own CLI already builds one as a plain
    httpx.Client with a Bearer ship-token; this mirrors that exactly.
    twin_client/replica_id stay None unless ALL THREE of
    SENTINEL_TWIN_REPLICA_ID/RECEIVER_URL/SHIP_TOKEN are set -- there
    is no twin receiver deployed anywhere in this repo's own deploy
    configs (checked docker-compose.yml/-prod.yml, k8s/, Deploy/: zero
    references), and per DAP v1's own design that twin is
    customer-operated infrastructure this repo does not stand up for
    itself. Setting the three variables is what activates cohort-
    equity escalation once a real twin deployment and credentials
    exist -- RegulatoryDeck._cohort_equity_escalations already exists
    and is already tested, it is a complete no-op with twin_client=None
    (its own docstring says so), so no further code change is needed
    then. Separately, and NOT handled here: obligation_sweep.py's own
    sweep still needs to actually RUN on a schedule somewhere (cron /
    k8s CronJob / by hand) for there to be any review data to fetch --
    that module's own docstring calls this "a deployment decision this
    script deliberately doesn't make for you", and this function
    doesn't make it either.

    precedent_spec, when given (see _precedent_spec_from_env), also inserts
    that Binding Precedent lens. It goes in live so its entry is sealed
    with each recorded decision (an observer-mode lens never sees a live
    decision, so its casebook would never grow); the rulebook loader has
    already refused any profile that could block, so it only flags.
    lens_name None leaves the Reg B lens out. connection_lenses (see
    _connection_lenses_from_env) go in live, after the others.
    """
    import importlib

    from obligation_sweep import ship_token_from_env
    from regulatory_cassette_interface import MODE_LIVE
    from regulatory_cassettes import LENSES
    from regulatory_deck import RegulatoryDeck

    lens_class = None
    if lens_name is not None:
        if lens_name not in LENSES:
            raise ValueError(f"unknown regulatory lens {lens_name!r}; known: {sorted(LENSES)}")
        module_name, class_name = LENSES[lens_name]
        lens_class = getattr(importlib.import_module(module_name), class_name)

    twin_client = None
    replica_id = os.getenv("SENTINEL_TWIN_REPLICA_ID")
    receiver_url = os.getenv("SENTINEL_TWIN_RECEIVER_URL")
    # SENTINEL_TWIN_SHIP_TOKEN, or the older SENTINEL_SHIP_TOKEN; both set to
    # different values refuses to start (see obligation_sweep.ship_token_from_env).
    ship_token = ship_token_from_env()
    if replica_id and receiver_url and ship_token:
        import httpx
        twin_client = httpx.Client(
            base_url=receiver_url, timeout=30.0,
            headers={"Authorization": f"Bearer {ship_token}"})

    label = _service_label(domain)
    deck = RegulatoryDeck(ledger, default_authorized_by=label,
                          twin_client=twin_client, replica_id=replica_id)
    if lens_class is not None:
        deck.insert(lens_class(), MODE_LIVE, inserted_by=label)
    if precedent_spec is not None:
        from precedent_rulebook import build_lens
        deck.insert(build_lens(precedent_spec, ledger), MODE_LIVE, inserted_by=label)
    for lens in connection_lenses:
        deck.insert(lens, MODE_LIVE, inserted_by=label)
    return deck


# ---------------------------------------------------------------------------
# GovernanceHarness adapter -- turns a queued job.payload into
# (Episode, issue_count) and translates GovernanceHarness.process()'s
# result back into the SAME process_call(payload)->dict shape
# IcebergProductionHarness's already produces, so SentinelWorker.handle_one
# (below) needs NO changes: it only ever calls self.harness.process_call(...)
# and branches on the shape of what comes back.
# ---------------------------------------------------------------------------

def _payload_events(cassette: Cassette, payload: Dict) -> Optional[List[EventV1]]:
    """The events a job payload carries, or None when it carries none.

    'events' is optional. When present it must be a non-empty list of dicts,
    each the keyword arguments of event_v1.make_event; every event must be in
    the cassette's domain; and the payload must not also carry 'actual' or
    'actor_report', because with events those two come from the events and a
    payload stating both would be ambiguous about which one is true. Anything
    else raises ValueError/TypeError, which process_call reports as a parse
    failure. An event's own integrity (stamps, episode id) is checked by
    assemble_episode and by the ledger, not here.
    """
    raw = payload.get("events")
    if raw is None:
        return None
    if not isinstance(raw, list) or not raw:
        raise ValueError("job payload 'events' must be a non-empty list of event dicts when present")
    for name in ("actual", "actor_report"):
        if name in payload:
            raise ValueError(
                f"job payload carries both 'events' and '{name}'; with events, '{name}' comes from "
                f"the events and must be omitted")
    domain = cassette.get_config().domain
    events = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError(f"job payload 'events' items must be dicts, got {type(item).__name__}")
        event = make_event(**item)
        if event.domain != domain:
            raise ValueError(f"event {event.event_id!r} is in domain {event.domain!r}, not {domain!r}")
        events.append(event)
    return events


_MAX_REASON_CHARS = 2000
_FORBIDDEN_CHARS = frozenset(
    [chr(c) for c in range(0, 32) if chr(c) not in "\t\n\r"]
    + [chr(0x7F), "\u2028", "\u2029"]
    + [chr(c) for c in range(0x202A, 0x202F)]      # bidirectional embeddings and overrides
    + [chr(c) for c in range(0x2066, 0x206A)]      # bidirectional isolates
)


def _refuse_type_lax(payload: Dict) -> None:
    """Refuse payloads whose fields have the wrong TYPE or hold characters no
    legitimate record carries (2026-11-13 policy: refuse the clear errors,
    still allow unknown extra keys and nesting for forward compatibility).

    Raises ValueError, which process_call reports as a parse failure and the
    queue dead-letters as data_corruption. Checked: 'amount' wherever it
    appears in requested/actual/event fields must be a finite non-bool
    number; outcome_reasons must be a list of non-empty strings, each at most
    _MAX_REASON_CHARS; episode_id and reasons must carry no control or
    bidirectional-formatting characters."""
    import math

    def _amount_ok(d: Any, where: str) -> None:
        if isinstance(d, dict) and "amount" in d:
            v = d["amount"]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
                raise ValueError(f"job payload {where}.amount must be a finite number, got {type(v).__name__}")

    _amount_ok(payload.get("requested"), "requested")
    _amount_ok(payload.get("actual"), "actual")
    for ev in payload.get("events") or ():
        if isinstance(ev, dict):
            _amount_ok(ev.get("fields"), "events[].fields")
    reasons = payload.get("outcome_reasons")
    if reasons is not None:
        if not isinstance(reasons, list):
            raise ValueError(f"job payload 'outcome_reasons' must be a list, got {type(reasons).__name__}")
        for r in reasons:
            if not isinstance(r, str) or not r.strip():
                raise ValueError("job payload 'outcome_reasons' must hold non-empty strings")
            if len(r) > _MAX_REASON_CHARS:
                raise ValueError(f"job payload outcome reason longer than {_MAX_REASON_CHARS} characters")
    for label, text in [("episode_id", payload.get("episode_id"))] + [("outcome_reasons", r) for r in (reasons or [])]:
        if isinstance(text, str) and any(ch in _FORBIDDEN_CHARS for ch in text):
            raise ValueError(f"job payload '{label}' contains control or bidirectional-formatting characters")


def _payload_to_episode(cassette: Cassette, payload: Dict) -> Tuple[Episode, int]:
    """Turn one queued job payload into (Episode, issue_count) for
    GovernanceHarness.process(). The payload shape is domain-blind; the
    one cassette-owned input is the optional _THIN_REASON_WORD_COUNT
    attribute (see issue_count below). Mortgage was the first cassette
    on this path (see cassettes/mortgage_cassette.py).

    Payload shape:
      episode_id      -- required, non-empty string. Also the dedup key
                         PostgreSQLLedger.episode_decision_exists() checks
                         before this episode is processed again.
      requested       -- required dict: what was asked for.
      actual          -- required dict: what was observed.
      actor_report    -- optional dict, defaults to {}.
      outcome_reasons -- optional list of str, defaults to [].
      attributes      -- optional dict, defaults to {} (e.g. carries
                         mortgage_cassette.PROPERTY_ADDRESS_FIELD).
      events          -- optional non-empty list of EventV1 field dicts (see
                         _payload_events). When present the episode is
                         ASSEMBLED from them (event_v1.assemble_episode) and
                         the payload must NOT carry 'actual' or 'actor_report':
                         those come from the events. process_call then hands
                         the same events to the harness, so the ledger records
                         them and the conservation boundary registers the
                         episode's root only because they reproduce it.
                         Without 'events' the episode is built from 'actual'
                         as before and nothing independent attests it.

    issue_count (issue_count.count_issues) follows mortgage_cassette.py's OWN governance_trigger
    parameter description verbatim, not a rule invented here: "Episodes
    with >= this many decision-process integrity issues (requested-vs-
    actual mismatches, or an adverse action recorded with a reason too
    thin to be a documented basis)". Reads the cassette's own
    _THIN_REASON_WORD_COUNT rather than a duplicated literal, so this
    can never drift from judge()'s own reason-substance check.

    Raises ValueError/TypeError on a structurally malformed payload
    (missing or wrong-typed required fields) or EpisodeIntegrityError on
    a kernel-invalid episode (e.g. a mismatch with no outcome reason on
    file) -- both are caught by GovernanceHarnessJobAdapter.process_call
    and reported as the same {"error": ...} shape IcebergProductionHarness's
    own parse-failure path already uses.
    """
    if not isinstance(payload, dict):
        raise ValueError(f"job payload must be a dict, got {type(payload).__name__}")
    episode_id = payload.get("episode_id")
    if not episode_id or not isinstance(episode_id, str):
        raise ValueError("job payload missing required non-empty string 'episode_id'")
    _refuse_type_lax(payload)
    requested = payload.get("requested")
    if not isinstance(requested, dict):
        raise ValueError(f"job payload 'requested' must be a dict, got {type(requested).__name__}")
    events = _payload_events(cassette, payload)
    if events is None:
        actual = payload.get("actual")
        if not isinstance(actual, dict):
            raise ValueError(f"job payload 'actual' must be a dict, got {type(actual).__name__}")
        episode = make_episode(
            episode_id=episode_id,
            domain=cassette.get_config().domain,
            requested=requested,
            actual=actual,
            actor_report=payload.get("actor_report"),
            outcome_reasons=payload.get("outcome_reasons") or (),
            attributes=payload.get("attributes"),
        )
    else:
        episode = assemble_episode(
            episode_id, cassette.get_config().domain, requested, events,
            outcome_reasons=payload.get("outcome_reasons") or (),
            attributes=payload.get("attributes"),
        ).episode
    validate_episode(episode)  # raises EpisodeIntegrityError on a real kernel violation

    return episode, count_issues(cassette, episode)


# A resubmission under a recorded episode id whose content differs from what
# that id's decision sealed (GovernanceHarnessJobAdapter.process_call).
EPISODE_CONFLICT = "episode_conflict"
# The only decision under this id is one the ledger cannot say it wrote.
EPISODE_UNVOUCHED = "episode_not_vouched"
# A payload carrying this key set to true, under an episode id already
# recorded with other content, is recorded as a correction: a new decision
# whose replaces_hash names the newest one recorded under that id.
CORRECTION_KEY = "correction"
# The case is not one its source signed, or it is not signed where it must be
# (governance/source_statement.py).
SOURCE_REFUSED = "source_refused"
# The payload key under which a submission carries its sources' statements.
SOURCE_STATEMENTS_KEY = "source_statements"
# A declared correction that re-sends an event id already on the chain:
# refused before the write, which the unique event index would refuse anyway.
CORRECTION_EVENTS_RECORDED = "correction_events_recorded"

# Kept so existing callers and tests keep working; new code uses _payload_to_episode.
_payload_to_mortgage_episode = _payload_to_episode


class GovernanceHarnessJobAdapter:
    """Adapts a GovernanceHarness (episode-shaped: process(episode,
    issue_count)) to the process_call(payload) -> dict interface
    SentinelWorker.handle_one already depends on. SentinelWorker itself
    needs no changes -- only what gets constructed and handed to it as
    `harness` changes (see main()).

    Reuses the "duplicate_sid" error string verbatim (not a new
    sentinel) so handle_one's existing `if error == "duplicate_sid":`
    branch fires unchanged for a redelivered, already-recorded episode
    -- what handle_one's branching depends on is the KEY NAMES and
    VALUES in the returned dict, not any telephony-specific meaning
    behind them.

    THE DEDUP GAP THIS CLOSES: GovernanceHarness.process() has no
    equivalent to IcebergProductionHarness's sid_exists() pre-check --
    confirmed by reading PostgreSQLLedger.append_decision() in full,
    which validates required fields and appends, nothing else. Without
    a pre-check here, a redelivered job (crash before ack, a lapsed
    heartbeat) would write a SECOND governance_decision ledger row
    instead of being recognized as already-done -- exactly the
    duplicate-write hazard this whole system exists to prevent, now
    unguarded. episode_decision_exists() (governance/ledger_postgres.py)
    is the new, minimal, sid_exists-mirroring lookup this pre-check
    needs; it did not exist before this change.
    """

    def __init__(self, harness: GovernanceHarness, require_events: bool = False):
        # require_events: refuse a job whose payload carries no 'events', so an
        # episode nothing independent can attest never reaches the ledger. Off
        # by default (library and test use); main() turns it on, like
        # require_cassette_binding, with no env switch to forget.
        self.harness = harness
        self.require_events = require_events

    def process_call(self, payload: Dict, _after_block: bool = False) -> Dict:
        try:
            episode, issue_count = _payload_to_episode(self.harness.cassette, payload)
            events = _payload_events(self.harness.cassette, payload)
            if self.require_events and events is None:
                raise ValueError(
                    "job payload carries no 'events'; this worker records only episodes "
                    "its observed events reproduce")
        except (ValueError, TypeError, EpisodeIntegrityError, EventIntegrityError) as exc:
            return {"error": f"Failed to parse job: {exc}"}

        # The duplicate pre-check runs against the same Postgres the write
        # does. If it raises (pool dead, query timeout, circuit open) the job
        # must come back as the SAME retryable ledger_write_failed shape a
        # failed write does, not as an exception out of process_call.
        try:
            already_done = (self.harness.ledger is not None
                            and self.harness.ledger.episode_decision_exists(episode.episode_id))
        except UnvouchedRowError as exc:
            # Somebody put a decision there under this id. Acked as done, the
            # real job would vanish; retried, it would wait for ever.
            return {"error": EPISODE_UNVOUCHED, "detail": str(exc), "sid": episode.episode_id}
        except Exception:
            return {
                "error": None,
                "ledger_write_failed": True,
                "claude_safe": None,
                "intent": episode.domain,
            }
        replaces_hash = None
        reused: List[str] = []
        if already_done:
            # Same id, other content: a changed resubmission (say, an
            # approval later cut), not a redelivery. Refused out loud, so
            # it is never acked as already done and never governed; it is
            # dead-lettered with this error. A row written before decisions
            # sealed a digest cannot be compared and stays a duplicate.
            # A payload that says "correction": true is recorded instead,
            # as a new decision replacing the newest one under this id.
            try:
                digests = self.harness.ledger.episode_decision_digests(episode.episode_id)
                sealed = [d for d in digests if d is not None]
                # A declared correction is compared with the newest decision
                # only: a change back to earlier content, or a correction of
                # a decision that sealed no digest, is recorded, not dropped.
                if (payload.get(CORRECTION_KEY) is True and digests
                        and digests[-1] != episode_digest(episode)):
                    reused = (self.harness.ledger.recorded_event_ids(
                        [event.event_id for event in events]) if events else [])
                    if (events and episode_digest(episode) in sealed
                            and set(reused) == {event.event_id for event in events}):
                        # an earlier decision's own content and events: a late
                        # redelivery of that decision, acked below as a
                        # duplicate (step 99); a real correction carries new
                        # event ids, so its digest is new
                        reused = []
                    else:
                        replaces_hash = self.harness.ledger.latest_episode_decision_hash(
                            episode.episode_id)
            except Exception:
                return {
                    "error": None,
                    "ledger_write_failed": True,
                    "claude_safe": None,
                    "intent": episode.domain,
                }
            if sealed and episode_digest(episode) not in sealed and replaces_hash is None:
                return {
                    "error": EPISODE_CONFLICT,
                    "detail": (f"Episode {episode.episode_id} is already recorded with other "
                               f"content; resubmit it with \"{CORRECTION_KEY}\": true to record "
                               f"it as a correction, or under a new episode id"),
                    "sid": episode.episode_id,
                }
            if reused:
                # each observed event is recorded once: a correction carries
                # its corrected events under new event ids
                return {
                    "error": CORRECTION_EVENTS_RECORDED,
                    "detail": (f"Correction of episode {episode.episode_id} re-sends event(s) "
                               f"already recorded ({', '.join(reused)}); a correction carries "
                               f"its events under new event ids"),
                    "sid": episode.episode_id,
                }
            if replaces_hash is None:
                return {
                    "error": "duplicate_sid",
                    "detail": f"Episode {episode.episode_id} has already been processed",
                    "sid": episode.episode_id,
                }

        statements = payload.get(SOURCE_STATEMENTS_KEY)
        try:
            # Only to save the governor's fee. What refuses is the ledger, in append_decision, under its
            # lock, so one that does not answer this question loses nothing but the money.
            ask = getattr(self.harness.ledger, "source_fault", None)
            fault = ask and ask(statements, episode.episode_id, episode_digest(episode), events or [], replaces_hash,
                                episode.domain)
            if fault:
                raise SourceRefused(fault)
            extra = {} if replaces_hash is None else {"replaces_hash": replaces_hash}
            with recording_statements(statements):
                if events:
                    result = self.harness.process(episode, issue_count, observed_events=events,
                                                  **extra)
                else:
                    result = self.harness.process(episode, issue_count, **extra)
        except SourceRefused as exc:
            return {"error": SOURCE_REFUSED, "detail": str(exc), "sid": episode.episode_id}
        except UnvouchedRowError as exc:
            return {"error": EPISODE_UNVOUCHED, "detail": str(exc), "sid": episode.episode_id}
        except DecisionBlockedError:
            # Another worker's write for this episode (or for the decision
            # this one corrects) landed between the pre-check above and the
            # write, and the ledger refused this one under its lock, leaving
            # a note on the chain. Run the job through the normal path once
            # more: with the other write now visible, it comes out as the
            # same duplicate, conflict or correction it would have been had
            # the two arrived one after the other. Never acked as done
            # without that look: a racing resubmission with other content is
            # a conflict, not a duplicate.
            if not _after_block:
                return self.process_call(payload, _after_block=True)
            return {
                "error": None,
                "ledger_write_failed": True,
                "claude_safe": None,
                "intent": episode.domain,
            }
        except (LedgerAnchorError, SignerUnavailable):
            # Not a write to retry: the ledger no longer matches its head
            # anchor, or SIGNET did not sign. handle_one stops or pauses this
            # worker on it.
            raise
        except Exception:
            # GovernanceHarness.process() does not catch a ledger-write
            # failure the way IcebergProductionHarness's process_call
            # does (see that method's own comments on why it's returned,
            # not raised) -- it raises straight out of _write_decision.
            # Translate to the SAME ledger_write_failed=True dict shape
            # here so handle_one's existing branch (fail, retryable,
            # NEVER ack) fires exactly as it does for
            # IcebergProductionHarness. The governor decision that
            # preceded the failed write (real cost if a real API call
            # was made) is lost either way -- same F-2 shape, delivered
            # via exception here instead of a dict flag.
            return {
                "error": None,
                "ledger_write_failed": True,
                # Approximate log-readability analogs of IVR's
                # claude_safe/intent fields (handle_one only ever
                # interpolates these into a log message, never branches
                # on them) -- not a semantic requirement, just kept
                # meaningful rather than always None.
                "claude_safe": None,
                "intent": episode.domain,
            }

        return {
            "error": None,
            "ledger_write_failed": False,
            "governed": result.get("governed", False),
            "governance_approved": result.get("governance_approved", False),
            "governance_blocked": result.get("governance_blocked", False),
            "claude_safe": result.get("governance_approved"),
            "intent": episode.domain,
        }

    def shutdown(self) -> None:
        self.harness.shutdown()


class SentinelWorker:
    """Wraps one harness with a claim/process/ack-or-fail loop against
    the transmission queue, plus a background reaper.

    `harness` is duck-typed, not a fixed class -- anything with
    process_call(payload) -> dict and shutdown() works (see
    GovernanceHarnessJobAdapter above for the current production
    wiring; a bare IcebergProductionHarness satisfies the same shape
    directly and still works here unmodified, for anything that
    constructs a SentinelWorker with one directly)."""

    def __init__(
        self,
        harness: Any,
        queue: TransmissionQueue,
        *,
        worker_id: Optional[str] = None,
        claim_wait_s: float = 1.0,
        reap_interval_s: float = 5.0,
        idle_log_every: int = 200,
    ) -> None:
        self.harness = harness
        self.queue = queue
        self.worker_id = worker_id or f"worker-{uuid.uuid4().hex[:10]}"
        self.claim_wait_s = claim_wait_s
        self.reap_interval_s = reap_interval_s
        self.idle_log_every = idle_log_every
        self._stop = threading.Event()
        self._reaper_thread: Optional[threading.Thread] = None
        # The job (if any) this worker is currently inside process_call for
        # -- set/cleared only by handle_one, on the claim/dispatch thread.
        # Read by the reaper thread every tick to decide whether there's
        # anything to heartbeat. A single-writer reference swap like this
        # is safe to read from another thread without a lock under
        # CPython's GIL -- the reader always sees a complete ClaimedJob or
        # None, never a torn value.
        self._current_job: Optional[ClaimedJob] = None
        self.processed = 0
        self.acked = 0
        self.failed = 0
        self._signer_silent = False  # handle_one got no signature; take no job until one can be had
        self._unsigned_since = False  # and no job has been signed since

    # ------------------------------------------------------- lifecycle --
    def start_reaper(self) -> None:
        """Background thread: recovers ANY worker's abandoned leases,
        not just this one's, on a fixed timer independent of this
        worker's claim loop.

        This same timer also heartbeats THIS worker's own in-flight job
        (self._current_job), if it has one -- see module docstring's
        HEARTBEAT section. Reusing the reaper's existing thread/timer
        instead of spawning a dedicated heartbeat thread per job works
        because a single SentinelWorker only ever processes one job at
        a time (run_forever's claim loop is sequential, not concurrent)
        -- there is never more than one job that could need a heartbeat
        from this worker, so one shared timer covers both jobs with no
        extra thread-per-job overhead. reap_interval_s (default 5s)
        against the queue's default 30s lease leaves several renewals'
        worth of margin before expiry; a caller that wants a shorter
        lease should pass a proportionally shorter reap_interval_s too.
        """

        def _loop():
            while not self._stop.is_set():
                try:
                    report = self.queue.reap_expired()
                    if report["requeued"] or report["dead"] or report["orphaned"]:
                        logger.warning(
                            "Reaped expired leases",
                            extra={"extra_data": {
                                "worker_id": self.worker_id,
                                "requeued": report["requeued"],
                                "dead": report["dead"],
                                "orphaned": report["orphaned"],
                            }},
                        )
                except Exception:
                    logger.exception("Reap sweep failed; will retry next interval")
                job = self._current_job
                if job is not None:
                    try:
                        outcome = self.queue.heartbeat(job)
                        if outcome is not Outcome.OK:
                            # STALE: already reaped/reclaimed by someone
                            # else. GONE: already completed. Either way
                            # this worker no longer owns it -- nothing to
                            # do here, ack()/fail()'s own fence (and the
                            # ledger's sid dedup if it gets reprocessed
                            # elsewhere) already make this safe; logging
                            # is purely so an operator can see it happened.
                            logger.warning(
                                "Heartbeat did not renew the in-flight "
                                "job's lease -- it may already be "
                                "reclaimed by another worker",
                                extra={"extra_data": {
                                    "job_id": job.id,
                                    "worker_id": self.worker_id,
                                    "outcome": outcome.value}},
                            )
                    except Exception:
                        logger.exception(
                            "Heartbeat call raised; will retry next interval")
                self._stop.wait(self.reap_interval_s)

        self._reaper_thread = threading.Thread(
            target=_loop, name=f"{self.worker_id}-reaper", daemon=True
        )
        self._reaper_thread.start()

    def stop(self) -> None:
        self._stop.set()

    # --------------------------------------------------------- one job --
    def handle_one(self, job: ClaimedJob) -> Outcome:
        """Process exactly one claimed job to a terminal ack/fail. Never
        lets an unexpected exception escape without fail()ing the job
        first -- an unhandled exception here would leave the job
        correctly recoverable by lease expiry, but only after a full
        lease timeout instead of immediately."""
        call_sid = job.payload.get("sid", job.id)
        log_ctx = {"job_id": job.id, "call_sid": call_sid,
                  "attempt": job.attempt, "worker_id": self.worker_id}
        self._current_job = job
        try:
            with recording_job(job.id):
                result = self._process_when_signed(job, log_ctx)
        except LedgerAnchorError as exc:
            # The chain and its head anchor disagree: every further row would
            # land on a ledger nobody has looked at. Give the job back (its
            # row may be saved; a redelivery is recognised as a duplicate),
            # take no more work and end the process with the error.
            self.stop()
            self.failed += 1
            logger.critical("Ledger does not match its head anchor; worker stopping",
                            extra={"extra_data": {**log_ctx, "error": str(exc)}})
            self.queue.fail(job, Reason.DB_CONNECTION_LOSS, f"ledger anchor: {exc}")
            raise
        except SignerUnavailable as exc:
            # No signature, no row. Every next job would fail the same way,
            # and a job has only a few attempts, so give this one back and
            # take no more until the signer answers (run_forever). When it
            # answered and refused, waiting changes nothing: stop.
            self.failed += 1
            self._signer_silent = self._unsigned_since = True
            logger.critical("No signature from SIGNET; worker %s",
                            "stopping" if exc.refused else "pausing",
                            extra={"extra_data": {**log_ctx, "error": str(exc)}})
            outcome, _ = self.queue.fail(job, Reason.DB_CONNECTION_LOSS, f"ledger signer: {exc}")
            if exc.refused:
                self.stop()
                raise
            return outcome
        except Exception as exc:
            reason = TransmissionQueue.classify_exception(exc)
            outcome, backoff = self.queue.fail(
                job, reason, f"process_call raised: {exc}"
            )
            logger.error(
                "process_call raised; failing job",
                extra={"extra_data": {**log_ctx, "reason": reason.value,
                                      "outcome": outcome.value,
                                      "backoff_ms": backoff, "error": str(exc)}},
            )
            self.failed += 1
            return outcome
        finally:
            # Only this method (the claim/dispatch thread) ever writes
            # _current_job -- clearing it here, in both the exception and
            # normal-return paths, is what stops the reaper from
            # heartbeating a job this worker is done with.
            self._current_job = None

        error = result.get("error")

        if error == "duplicate_sid":
            # See module docstring: this is the crash-between-commit-
            # and-ack path working as designed, not a new problem.
            outcome = self.queue.ack(job)
            logger.info(
                "Duplicate sid on redelivery -- ledger already holds "
                "this decision; acking as already-done",
                extra={"extra_data": {**log_ctx, "outcome": outcome.value}},
            )
            self.acked += 1
            return outcome

        if error is not None:
            # Any other error shape from process_call so far is a
            # parse/input failure -- the record itself is bad, not the
            # infrastructure around it.
            outcome, backoff = self.queue.fail(
                job, Reason.DATA_CORRUPTION, f"process_call error: {error}",
                retryable=False,
            )
            logger.warning(
                "Job failed input validation; dead-lettering",
                extra={"extra_data": {**log_ctx, "error": error,
                                      "outcome": outcome.value}},
            )
            self.failed += 1
            return outcome

        if result.get("ledger_write_failed"):
            # THE F-2 SHAPE. A governance decision happened but was not
            # durably recorded. Must retry, must never ack.
            outcome, backoff = self.queue.fail(
                job, Reason.DB_CONNECTION_LOSS,
                f"ledger write failed for a governed decision "
                f"(claude_safe={result.get('claude_safe')}, "
                f"node={result.get('intent')}); decision NOT durably "
                f"recorded -- see harness structured logs for call_sid",
            )
            logger.error(
                "LEDGER WRITE FAILED for a governed decision -- retrying, "
                "not acking",
                extra={"extra_data": {**log_ctx, "outcome": outcome.value,
                                      "backoff_ms": backoff}},
            )
            self.failed += 1
            return outcome

        # Success: recorded and complete, whether the governor said yes
        # or no. A correctly-recorded rejection is a finished job.
        outcome = self.queue.ack(job)
        logger.info(
            "Job completed",
            extra={"extra_data": {
                **log_ctx, "outcome": outcome.value,
                "governed": result.get("governed"),
                "governance_approved": result.get("governance_approved"),
                "governance_blocked": result.get("governance_blocked"),
            }},
        )
        self.acked += 1
        return outcome

    def _process_when_signed(self, job: ClaimedJob, log_ctx: Dict[str, Any]) -> Dict[str, Any]:
        """process_call. The first job to get no signature is given back and
        pays one attempt (handle_one). When SIGNET then answers and still does
        not sign, because it is at its rate for one, the next job is held here,
        its lease kept by the reaper, so that an outage costs no more attempts."""
        pause = SIGNER_RETRY_S
        while True:
            try:
                result = self.harness.process_call(job.payload)
                self._unsigned_since = False
                return result
            except SignerUnavailable as exc:
                if exc.refused or not self._unsigned_since or self._stop.wait(pause):
                    raise
                logger.warning("Still no signature from SIGNET; holding the job",
                               extra={"extra_data": {**log_ctx, "error": str(exc)}})
                pause = min(pause * 2, SIGNER_RETRY_MAX_S)

    # -------------------------------------------------------- run loop --
    def run_forever(self) -> None:
        self.start_reaper()
        idle_streak = 0
        logger.info("Worker starting", extra={"extra_data": {
            "worker_id": self.worker_id, "queue_prefix": self.queue.prefix}})
        try:
            while not self._stop.is_set():
                if self._signer_silent:
                    if self._stop.wait(SIGNER_RETRY_S) or not signer_answers(os.environ.get(ENV_SOCKET, "")):
                        continue
                    self._signer_silent = False
                    logger.warning("SIGNET answers again; worker resuming")
                job = self.queue.claim(
                    self.worker_id, wait_timeout_s=self.claim_wait_s
                )
                if job is None:
                    idle_streak += 1
                    if idle_streak % self.idle_log_every == 0:
                        logger.debug("Idle", extra={"extra_data": {
                            "worker_id": self.worker_id,
                            "idle_polls": idle_streak}})
                    continue
                idle_streak = 0
                self.processed += 1
                self.handle_one(job)
        finally:
            self.stop()
            logger.info("Worker stopped", extra={"extra_data": {
                "worker_id": self.worker_id, "processed": self.processed,
                "acked": self.acked, "failed": self.failed}})


def main() -> None:
    parser = argparse.ArgumentParser(description="Sentinel OS transmission worker")
    parser.add_argument("--worker-id", default=None)
    parser.add_argument("--redis-url", default=os.getenv(
        "SENTINEL_REDIS_URL", "redis://localhost:6379/0"))
    # Converter (see api_server_v2.py's matching comment for the full
    # story): SENTINEL_QUEUE_ID is the one identifier both this worker
    # and the ingress read by default, so there is nothing for an
    # operator to keep in sync across two processes by hand.
    # SENTINEL_QUEUE_NAME remains available as an explicit override for
    # anyone who wants this worker on a different queue than the
    # ingress's default derivation would produce -- it takes precedence
    # when set.
    parser.add_argument("--queue-name", default=os.getenv(
        "SENTINEL_QUEUE_NAME", os.getenv("SENTINEL_QUEUE_ID", "v12")))
    args = parser.parse_args()

    # require_cassette_binding is hardcoded True, not read from env --
    # same posture as ICEBERG_LEDGER_RUNTIME_USER: this is the real
    # production entrypoint, and there is no fallback that lets it start
    # ungoverned by an operator forgetting to set a flag.
    #
    # The cassette (SENTINEL_CASSETTE, default mortgage), fixed at
    # construction (Config A: fixed-per-
    # client). GovernanceHarness.swap_cassette() is available for a
    # future multi-tenant (Config B) wiring without redoing this
    # migration -- not built here, since nothing in this task asked for
    # multi-cassette dispatch.
    cassette = _cassette_from_env()
    governance_harness = GovernanceHarness(
        _harness_config_from_env(), cassette, require_cassette_binding=True,
        service_identity=_service_label(cassette.get_config().domain),
    )
    _require_signed_cases(governance_harness.ledger)
    # Bias/fair-lending screening (2026-08-07): see
    # _regulatory_deck_from_env's own docstring for the full design.
    # Only constructed when the harness actually has a ledger
    # (require_cassette_binding=True above means it always will in
    # this real entrypoint; the guard exists so an offline/unbound
    # harness -- tests, dev runs with binding opted out -- never hits
    # RegulatoryDeck's own "no ledgerless mode" refusal).
    lens_name = _regulatory_lens_name(cassette)
    precedent_spec = _precedent_spec_from_env()
    if precedent_spec is not None:
        from precedent_rulebook import placeholder_note
        note = placeholder_note(os.environ["SENTINEL_PRECEDENT_RULEBOOK"])
        if note:
            logger.warning("Binding Precedent rulebook: %s", note)
    connection_lenses = _connection_lenses_from_env()
    if governance_harness.ledger is not None and (lens_name is not None
                                                  or precedent_spec is not None
                                                  or connection_lenses):
        governance_harness.regulatory_deck = _regulatory_deck_from_env(
            governance_harness.ledger, lens_name, cassette.get_config().domain,
            precedent_spec=precedent_spec, connection_lenses=connection_lenses)
    _require_every_decision_recorded(cassette, governance_harness.regulatory_deck)
    # require_events=True, hardcoded like require_cassette_binding above: a job without
    # observed events is refused, not recorded as an unattested episode.
    harness = GovernanceHarnessJobAdapter(governance_harness, require_events=True)
    queue = TransmissionQueue(name=args.queue_name, redis_url=args.redis_url)
    worker = SentinelWorker(harness, queue, worker_id=args.worker_id)

    def _handle_signal(signum, _frame):
        logger.info("Received shutdown signal", extra={"extra_data": {
            "signal": signum}})
        worker.stop()

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    try:
        worker.run_forever()
    finally:
        harness.shutdown()
        queue.close()


if __name__ == "__main__":
    main()
