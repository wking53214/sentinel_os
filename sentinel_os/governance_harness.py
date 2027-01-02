"""
GovernanceHarness -- the kernel's domain-agnostic governance path.

Built 2026-08-05 ALONGSIDE production_harness.py, not replacing it yet.
sentinel_worker.py depends directly on IcebergProductionHarness
("one worker = one long-lived IcebergProductionHarness") and the
transplant onto this harness is deliberately deferred -- see
/areas/gsa-815.md for the reasoning. Nothing here touches
production_harness.py, cassette_harness.py, or anything that currently
imports them.

Built from the acceptance spec and the behavior catalog extracted from
every harness-touching test in the repo (30+ tests across 9 files, not
just the eleven in test_cassette_governs_every_decision.py) -- not from
reading production_harness.py's code. That file was deliberately not
opened while this was designed, to avoid inheriting its three-layer
telephony shape by osmosis rather than by decision.

WHAT THIS CLOSES: episode.judge_episode is two lines -- validate, then
let the cassette score. Nothing in the kernel ever decided whether a
judged episode needed a governor's look, or wrote that decision
anywhere durable. That rule lived as one line inside
production_harness.py, IVR-shaped (a friction-count comparison against
telephony wait times). This is that governance path, generalized.

THE ONE GENUINE DESIGN CALL: "how many issues does this episode have"
is domain-specific -- IVR counts long-wait breaches from raw call data
BEFORE judging (friction_core.compute_friction); mortgage counts
requested/actual mismatches plus thin outcome reasons DURING scoring
(MortgageCassette._score_components). These are different computations
over different data, not one generic count two domains happen to
share. So this harness does not compute it. Whoever assembles the
Episode -- already domain-specific, already the caller's job per
test_live_path_kernel_wiring.py's own pattern -- computes the count and
hands it to process() alongside the episode. The harness's job is
purely mechanical from there: compare the count to the cassette's
declared governance_trigger (inclusive >=), consult the governor if
tripped, write the full policy snapshot to the ledger. Flagging this
plainly because it's the one place nothing in the spec or the tests
spelled out the answer for me.

Deliberately excluded (see /areas/gsa-815.md, Aug 5 build-alongside
discussion): batch processing (spec says one unit at a time) and
Prometheus metrics export (already classified GSA-815/telephony in
DEPENDENCIES.md, and nothing in the spec asked for a domain-agnostic
metrics vocabulary). Also excluded for now: the outcome-obligation
declaration behavior test_live_path_kernel_wiring.py revealed
(capability-driven maturation-horizon string) -- real and worth having,
but outside the nine-bullet spec Wm gave; flagged as a follow-on, not
built silently.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
from typing import Any, Dict, Optional

from cassette_capabilities import (
    CAPABILITY_OUTCOME_OBLIGATION,
    CAPABILITY_TELEPHONY_INGEST,
    CapabilityError,
)
from cassette_forensics import (
    compute_cassette_code_hash,
    compute_cassette_hash,
    serialize_cassette_for_ledger,
)
from cassette_interface import Cassette
from cassette_schema import validate_cassette
from circuit_breaker import CircuitBreaker
from episode import Episode, explain_episode, judge_episode
from governance_decider import GovernanceDecider
from regulatory_cassette_interface import RegulatoryBlock
from regulatory_deck import RegulatoryDeck
import logging

logger = logging.getLogger("sentinel_os.governance_harness")


UNGOVERNED_REASONING = ("below_governance_trigger: recorded without a governor because a "
                        "live lens records every decision it screens")


EPISODE_DIGEST_KEY = "episode_digest"


def episode_digest(episode: Episode) -> str:
    """SHA-256 over everything the episode says (id, domain, requested,
    actual, actor report, timeline, reasons, attributes), as canonical JSON.
    A redelivered job gives the same digest; a changed resubmission under
    the same episode id does not."""
    body = {
        "episode_id": episode.episode_id,
        "domain": episode.domain,
        "requested": episode.requested,
        "actual": episode.actual,
        "actor_report": episode.actor_report,
        "timeline": [dataclasses.asdict(event) for event in episode.timeline],
        "outcome_reasons": list(episode.outcome_reasons),
        "attributes": episode.attributes,
    }
    try:
        # the form every digest sealed before step 86 used, kept unchanged
        text = json.dumps(body, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False, default=_digest_text)
    except TypeError:
        # keys JSON cannot write, or cannot sort: only these go through
        # _text_keys (step 95), so no digest that could be written before
        # changes and 1 and "1" stay apart wherever they could
        text = json.dumps(_text_keys(body), sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False, default=_digest_text)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _text_keys(value: Any) -> Any:
    """Every mapping key as text, as JSON writes it for a number, bool or
    None and as str() for anything else (a tuple key from a library caller),
    so a key JSON cannot write, or keys of mixed types it cannot sort, do
    not fail the decision's write. Keys that were text are unchanged."""
    if isinstance(value, dict):
        return {(key if isinstance(key, str)
                 else json.dumps(key) if key is None or isinstance(key, (bool, int, float))
                 else str(key)): _text_keys(item)
                for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_text_keys(item) for item in value]
    return value


def _digest_text(value: Any) -> Any:
    """A value JSON has no form for (a Decimal or date from a library caller,
    which the queue path never carries), as text: a set as its sorted
    members' text, anything else as str(). Stable across processes for
    values whose text is (a Decimal, a date); not for an object whose text
    is its default repr, which names a memory address. Text is not
    distinct from a string: Decimal("300000") digests as "300000" does."""
    if isinstance(value, (set, frozenset)):
        return sorted(str(member) for member in value)
    return str(value)


class GovernanceHarness:
    """Domain-agnostic governance path: judge, decide whether to govern,
    consult the governor, write the ledger. No telephony, no queues, no
    call-shaped anything -- that surface is production_harness.py /
    cassette_harness.py's, in GSA-815.

    Deliberately refuses any cassette declaring CAPABILITY_TELEPHONY_INGEST
    -- the INVERSE of production_harness.py's own posture, which refuses
    everything BUT telephony. Two harnesses, two capability doors, same
    kernel judgment underneath.
    """

    def __init__(self, config: Dict[str, Any], cassette: Cassette,
                require_cassette_binding: bool = True,
                decider: Optional[GovernanceDecider] = None,
                regulatory_deck: Optional[RegulatoryDeck] = None,
                service_identity: Optional[str] = None):
        self._refuse_if_telephony(cassette)
        validate_cassette(cassette)

        self.cassette = cassette
        self.require_cassette_binding = require_cassette_binding
        self.decider = decider if decider is not None else GovernanceDecider(
            api_key=config.get("claude_api_key"))
        # Optional, default None: a RegulatoryDeck needs this harness's
        # own ledger to insert a lens into (see RegulatoryDeck's own
        # "no ledgerless mode" refusal), which does not exist until
        # after _connect_ledger below runs -- so this is commonly set
        # as a plain attribute post-construction (same pattern
        # `self.decider` already supports; see sentinel_worker.py's
        # main()), not only passed here. None means exactly what it
        # meant before this parameter existed: process() calls the
        # kernel's judge_episode/explain_episode directly, no
        # regulatory screening, byte-identical to every caller that
        # doesn't opt in.
        self.regulatory_deck = regulatory_deck
        # The name of the program running this harness ("sentinel_worker:
        # mortgage"), put on every decision row as authorized_by so the
        # ledger signs the row. It names a program, not a person: nobody
        # signed off. None leaves decision rows unnamed and unsigned.
        self.service_identity = service_identity
        # One breaker PER dependency, never shared (F-A): Claude trouble must
        # not trip Postgres protection or the reverse. Held by this harness,
        # so each harness (worker process) has its own pair.
        self.claude_breaker = CircuitBreaker(
            name="claude_governor", failure_threshold=5, reset_timeout_s=30)
        self.ledger_breaker = CircuitBreaker(
            name="postgres_ledger", failure_threshold=3, reset_timeout_s=15)
        self.ledger = self._connect_ledger(config)

        if self.ledger is None and require_cassette_binding:
            raise RuntimeError(
                "require_cassette_binding is True but no ledger is "
                "reachable -- refusing to start unbound. Pass "
                "require_cassette_binding=False for an explicit "
                "dev/offline run."
            )
        if self.ledger is not None:
            self._bind_cassette(cassette)
            if service_identity:
                self.ledger.require_signed_decisions(service_identity)

    # ---- construction/swap: the telephony door ----

    @staticmethod
    def _refuse_if_telephony(cassette: Cassette) -> None:
        caps = tuple(getattr(cassette, "CAPABILITIES", ()) or ())
        if CAPABILITY_TELEPHONY_INGEST in caps:
            domain = cassette.get_config().domain
            raise CapabilityError(
                f"GovernanceHarness refuses cassette '{domain}': declares "
                f"{CAPABILITY_TELEPHONY_INGEST}, a call-center capability. "
                "This is the kernel's domain-agnostic harness -- telephony "
                "cassettes belong on production_harness.py/CassetteHarness."
            )

    def swap_cassette(self, cassette: Cassette) -> None:
        """Replace the governing cassette. Read at decision time, not
        cached -- the very next process() call sees it. Refuses (and
        does not replace the current cassette) exactly as construction
        does: telephony rejected, an invalid cassette rejected, one the
        ledger will not bind rejected. The binding comes first, so whatever
        stops it leaves the current cassette governing."""
        self._refuse_if_telephony(cassette)
        validate_cassette(cassette)
        if self.ledger is not None:
            self._bind_cassette(cassette)
        self.cassette = cassette

    # ---- ledger connection / binding ----

    def _connect_ledger(self, config: Dict[str, Any]):
        if not config.get("postgres_host"):
            return None
        password = config.get("postgres_password")
        if not password:
            # No default: a guessable fallback would let a misconfigured
            # deployment connect with a well-known credential. Raised before
            # the try below so it is never downgraded to an offline run.
            raise RuntimeError(
                "postgres_host is set but postgres_password is not: "
                "GovernanceHarness refuses to connect the ledger without "
                "an explicit password")
        from governance.ledger_postgres import PostgreSQLLedger
        try:
            return PostgreSQLLedger(
                host=config["postgres_host"],
                port=config.get("postgres_port", 5432),
                dbname=config.get("postgres_db", "iceberg"),
                user=config.get("postgres_user", "iceberg"),
                password=password,
                # Time limits (2026-11-13 policy): 5s to connect, 10s per query.
                connect_timeout_s=float(os.environ.get("LEDGER_CONNECT_TIMEOUT_S", "5")),
                statement_timeout_s=float(os.environ.get("LEDGER_STATEMENT_TIMEOUT_S", "10")),
            )
        except Exception as exc:
            if self.require_cassette_binding:
                raise RuntimeError(
                    "require_cassette_binding is True but the ledger "
                    "connection failed -- refusing to start bound-but-"
                    f"broken, same posture as no ledger configured at "
                    f"all. Underlying error: {type(exc).__name__}: {exc}"
                ) from exc
            return None

    def _bind_cassette(self, cassette: Cassette) -> None:
        params = validate_cassette(cassette)
        snapshot = serialize_cassette_for_ledger(params)
        # The same rule the decision writer holds the snapshot to, asked here:
        # a rule set it would refuse must not start, or be swapped in, and
        # then have every decision refused. Before the hash, which cannot
        # sort mixed labels.
        from governance.ledger_postgres import jsonb_stored_form
        jsonb_stored_form(snapshot, "policy_parameters", "Cassette")
        cassette_hash = compute_cassette_hash(snapshot)
        code_hash = compute_cassette_code_hash(cassette)
        self.ledger.bind_cassette_version(
            params.cassette_version, cassette_hash, code_hash)

    # ---- the one unit of work ----

    def process(self, episode: Episode, issue_count: int,
                observed_events: Optional[Any] = None,
                replaces_hash: Optional[str] = None) -> Dict[str, Any]:
        """Judge one episode, decide whether it needs governing, consult
        the governor if so, write the ledger, return the result.

        `issue_count` is supplied by the caller -- see module docstring
        for why this harness does not compute it itself.

        `observed_events` (optional, EventV1 items): the events the episode
        was assembled from. They are handed to the conservation boundary and
        the ledger, which then register the episode's root only if the events
        reproduce it (conservation.episode_guard). Omitted, nothing independent
        vouches for the episode and behaviour is exactly as before.

        `replaces_hash` (optional): the current_hash of the decision this one
        replaces, a correction recorded under the same episode id. It is
        sealed on the row; omitted, nothing changes.

        Fail-closed contract: an unusable governor answer withholds the
        ACTION (governance_approved stays False, governance_blocked
        becomes True) but never aborts the pipeline -- judgment still
        ran and the result still carries it.

        When self.regulatory_deck is set, judgment routes through the
        deck's own judge()/explain() (which run the kernel's
        judge_episode/explain_episode internally, plus every LIVE
        lens's own review -- see regulatory_deck.py) instead of calling
        judge_episode/explain_episode directly. A live lens's own
        ACTION_BLOCK finding raises RegulatoryBlock; that gets the SAME
        fail-closed treatment as an unusable governor answer below --
        the action is withheld (governance_blocked=True), the pipeline
        is not aborted. Every regulatory finding (flag or block) was
        already disclosed to the ledger by the deck before this method
        ever sees it (RegulatoryDeck.judge's own guarantee), and rides
        in the result's "regulatory_findings" key either way.
        """
        params = validate_cassette(self.cassette)
        trigger = params.int_value("governance_trigger")
        if self.regulatory_deck is not None:
            try:
                governed = self.regulatory_deck.judge(self.cassette, episode)
            except RegulatoryBlock as exc:
                # A refusal like any other: its decision row is written before
                # the caller hears of it, or the caller hears of the failure.
                reasoning = f"regulatory_block: lens '{exc.lens_identity}' ({exc.regulation})"
                recorded = self.ledger is not None
                if recorded:
                    extra = {}
                    if observed_events:
                        extra["observed_events"] = observed_events
                    if replaces_hash is not None:
                        extra["replaces_hash"] = replaces_hash
                    self._write_decision(
                        episode, params, issue_count,
                        {"safe": False, "reasoning": reasoning,
                         "model_identity": None, "cost": None},
                        live_lenses=exc.annotations, **extra)
                return {
                    "episode_id": episode.episode_id,
                    "cassette_version": params.cassette_version,
                    "quality": None,
                    "factors": [],
                    "issue_count": issue_count,
                    "governance_trigger": trigger,
                    "governance_required": True,
                    "governed": True,
                    "governance_approved": False,
                    "governance_blocked": True,
                    "reasoning": reasoning,
                    "decision_recorded": recorded,
                    "regulatory_findings": [f.as_dict() for f in exc.findings],
                    "ledger_bound": self.ledger is not None,
                }
            quality = governed.quality
            factors = self.regulatory_deck.explain(self.cassette, episode)
            regulatory_findings = governed.findings
            live_lenses = dict(governed.annotations)
        else:
            quality = judge_episode(self.cassette, episode)
            factors = explain_episode(self.cassette, episode)
            regulatory_findings = ()
            live_lenses = None
        governance_required = issue_count >= trigger

        result: Dict[str, Any] = {
            "episode_id": episode.episode_id,
            "cassette_version": params.cassette_version,
            "quality": quality,
            "factors": factors,
            "issue_count": issue_count,
            "governance_trigger": trigger,
            "governance_required": governance_required,
            "governed": False,
            "governance_approved": False,
            "governance_blocked": False,
            "regulatory_findings": [f.as_dict() for f in regulatory_findings],
            # Whether this harness has a ledger at all. A harness built
            # with require_cassette_binding=False and no reachable ledger
            # runs, judges and governs exactly like a bound one; until
            # this key existed nothing in its output said so.
            "ledger_bound": self.ledger is not None,
        }
        if not governance_required:
            # A live lens that records every decision it screens (the
            # watch-only precedent lens: its casebook is the recorded rows)
            # gets this one written too, marked as not governed. No governor
            # is consulted; the outcome obligation the cassette declares is
            # opened, as for a governed decision (owner decision, step 63).
            if (self.ledger is not None and self.regulatory_deck is not None
                    and self.regulatory_deck.records_every_decision()):
                unreviewed = {"safe": True, "reasoning": UNGOVERNED_REASONING,
                              "model_identity": None, "cost": None}
                extra = {"live_lenses": live_lenses}
                if observed_events:
                    extra["observed_events"] = observed_events
                if replaces_hash is not None:
                    extra["replaces_hash"] = replaces_hash
                self._write_decision(episode, params, issue_count, unreviewed,
                                     governed=False, **extra)
                result["decision_recorded"] = True
            return result

        try:
            # safety_check never raises: a transport failure comes back as a
            # fail-closed dict whose reasoning starts "transport_error:". The
            # breaker must count THAT, so it gets an is_failure predicate. An
            # open breaker raises CircuitOpenError, handled by the except below
            # exactly like any other unusable governor answer (fail closed).
            decision = self.claude_breaker.call(
                self.decider.safety_check,
                "episode_judgment",
                {"cassette_version": params.cassette_version,
                 "domain": self.cassette.get_config().domain,
                 "issue_count": issue_count, "tier": quality.tier},
                is_failure=lambda r: isinstance(r, dict)
                and str(r.get("reasoning", "")).startswith("transport_error:"),
            )
            if not isinstance(decision, dict):
                raise TypeError(
                    f"decider.safety_check returned {type(decision).__name__}, not a dict")
        except Exception as exc:
            # Defense in depth: GovernanceDecider already fails closed
            # internally and never raises, but process()'s own
            # "unusable answer withholds the action, never kills the
            # pipeline" guarantee should not depend on every decider
            # implementation replicating that discipline correctly.
            # A decider that raises (or returns garbage) is the most
            # unusable answer there is; it gets the same fail-closed
            # treatment as one that returns a malformed dict.
            decision = {
                "safe": False,
                "reasoning": f"decider_error: {type(exc).__name__}: {exc}",
                "model_identity": None, "cost": None,
            }
        # `safe is True`, not `bool(safe)`: a decider that returns a
        # non-bool truthy value for "safe" (a string like "yes", a
        # nonzero number) must NOT be treated as an approval just
        # because Python considers it truthy. GovernanceDecider itself
        # already guards against this internally; this is the same
        # guard held at the harness boundary too, so a non-compliant
        # decider implementation can't slip a non-bool "safe" through.
        safe = decision.get("safe")
        approved = safe is True

        result["governed"] = True
        result["governance_approved"] = approved
        result["governance_blocked"] = not approved
        result["reasoning"] = decision.get("reasoning")
        result["model_identity"] = decision.get("model_identity")
        result["ai_cost"] = decision.get("cost")

        if self.ledger is not None:
            # With a regulatory deck, the row names the live lenses that
            # screened this decision (see _write_decision). Without one the
            # call is exactly what it was.
            extra = {} if live_lenses is None else {"live_lenses": live_lenses}
            if replaces_hash is not None:
                # a correction under the same episode id: this decision
                # replaces the one recorded before it (sentinel_worker)
                extra["replaces_hash"] = replaces_hash
            if observed_events:
                self._write_decision(episode, params, issue_count, decision,
                                     observed_events=observed_events, **extra)
            else:
                self._write_decision(episode, params, issue_count, decision, **extra)
            result["decision_recorded"] = True
        else:
            # Unbound by explicit opt-out (require_cassette_binding=False
            # is the only way to get here). The decision was made and is
            # returned, but written nowhere -- which is the one thing this
            # harness exists to guarantee does not happen silently.
            # Measured before this existed: the result of an unbound
            # governed decision carried no key naming the ledger at all.
            result["decision_recorded"] = False
            logger.warning(
                f"episode {episode.episode_id}: governed decision was NOT written "
                "to any ledger -- this harness is running unbound "
                "(require_cassette_binding=False, no reachable ledger). "
                "Connect a ledger, or construct with require_cassette_binding=True "
                "(the default) to refuse to start unbound."
            )

        return result

    def _outcome_obligation_declaration(self) -> Optional[str]:
        """The maturation rule this cassette declares, as a canonical
        declaration string ("loan_performance@36mo"), or None.

        None is the honest answer for a cassette that doesn't enable
        CAPABILITY_OUTCOME_OBLIGATION (a domain whose outcome is settled
        at decision time has nothing to declare) -- same posture
        production_harness.py's own _outcome_obligation_declaration
        already established for the telephony harness; this is the
        follow-on this module's own docstring flagged as real and
        worth having but out of the original nine-bullet spec.

        Deliberately NOT a try/except-and-warn like the telephony
        harness's version: a cassette that DECLARES the capability but
        whose get_maturation_rule() cannot actually produce a
        declaration is a broken cassette, and this harness's posture
        everywhere else (construction, swap_cassette, cassette binding)
        is to fail loud on a broken cassette, never to silently record
        None and let a misconfigured cassette limp along undetected.
        Without this, an obligation that should exist is never opened,
        and nothing downstream (twin derivation, the C2 cohort sweep)
        ever learns there was a gap.
        """
        if CAPABILITY_OUTCOME_OBLIGATION not in self.cassette.capabilities():
            return None
        return self.cassette.get_maturation_rule().declaration()

    def _write_decision(self, episode: Episode, params, issue_count: int,
                        decision: Dict[str, Any], observed_events: Optional[Any] = None,
                        live_lenses: Optional[Dict[str, Any]] = None,
                        governed: bool = True,
                        replaces_hash: Optional[str] = None) -> None:
        from governance.ledger_postgres import GovernanceDecisionRecord
        from epistemic.dit_gate import integrity_summary
        # `is True`, the guard process() applied to reach its own verdict. This
        # was `bool(safe)`: a decider answering "yes" was blocked by process()
        # and recorded here as approved, with a CNS gate outcome of PASS.
        output = {"approved": decision.get("safe") is True}
        # What this decision judged, by content: lets a resubmission under the
        # same episode id be told apart from a redelivery. Hashed in output.
        output[EPISODE_DIGEST_KEY] = episode_digest(episode)
        if not governed:
            # Below the trigger, recorded without a governor. It rides in the
            # hashed output, and the strictness floor reads it together with
            # the issue count and trigger sealed in input_data.
            output["governed"] = False
        summary = integrity_summary(decision.get("reasoning_integrity"))
        if summary is not None:
            output["reasoning_integrity"] = summary
        # Which live regulatory lenses screened this decision, by identity,
        # each with the entry that lens asked to have sealed (or None). It
        # rides in the hashed output mapping, so no column is added and the
        # row cannot later be said to have been screened by something else.
        # Present whenever a deck judged the episode, even when empty: a row
        # that says "no live lens" is different from a row that says nothing.
        if live_lenses is not None:
            output["live_lenses"] = live_lenses
        record = GovernanceDecisionRecord(
            action_type="governance_decision",
            node=self.cassette.get_config().domain,
            cassette_version=params.cassette_version,
            input_data={
                "episode_id": episode.episode_id,
                "issue_count": issue_count,
                "governance_trigger": params.int_value("governance_trigger"),
            },
            policy_parameters=serialize_cassette_for_ledger(params),
            reasoning=decision.get("reasoning") or "",
            output=output,
            model_identity=decision.get("model_identity"),
            ai_cost=decision.get("cost"),
            outcome_obligation=self._outcome_obligation_declaration(),
            replaces_hash=replaces_hash,
            authorized_by=self.service_identity,
        )

        # MANDATORY CONSERVATION BOUNDARY: verify episode -> judgment as a
        # conservation transformation before persisting. Fail-closed: no durable
        # state without conservation verification. See conservation/CONFORMANCE.md.
        from conservation.boundary import (
            verify_governed_decision,
            ConservationBoundaryRejected,
        )
        try:
            verify_governed_decision(episode, record, observed_events=observed_events)
        except ConservationBoundaryRejected:
            raise
        except Exception as exc:
            raise RuntimeError(
                f"Conservation boundary failed, decision not persisted: {exc}"
            ) from exc

        # Only if the conservation boundary accepted: persist to ledger
        written = self.ledger_breaker.call(
            self.ledger.append_decision, record, governance_params=params,
            episode=episode, observed_events=observed_events)
        # A refusal inside the ledger's lock (a racing duplicate) comes back
        # as a value, so the breaker above saw a normal call. Raised here,
        # after it, so the decision is never reported as recorded.
        from governance.ledger_postgres import DecisionBlocked, DecisionBlockedError
        if isinstance(written, DecisionBlocked):
            raise DecisionBlockedError(written)

    # ---- housekeeping ----

    def shutdown(self) -> None:
        if self.ledger is not None:
            self.ledger.close()
