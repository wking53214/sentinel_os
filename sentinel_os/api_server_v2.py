"""
api_server_v2.py — stateless ingress (roadster tier 1).

Replaces api_server.py / api_server_resilient.py's synchronous call chain.
The old shape (fifth-pass audit, F-A + F-E):

    HTTP -> async handler -> ResilientHarness.process_call()
              -> SHARED CircuitBreaker(failure_threshold=5, timeout=60)
              -> V12 engine + governor + ledger, synchronously, on the
                 event loop.

  * F-A: two bad calls open the ONE breaker; every caller's submission
    then fails for 60s. No per-caller / per-job isolation.
  * F-E: process_call is blocking work inside `async def`; one slow call
    freezes the event loop — /health measured frozen ~3s.

The new shape (this file):

    HTTP -> validate (Pydantic, cheap + unambiguous only)
         -> TransmissionQueue.enqueue(job_id=sid, payload=record)   [atomic]
         -> 202 {job_id}                       ...worker drains later.

Structural guarantees, in order of the build's non-negotiables:

  1. F-A fixed structurally: there is NO shared breaker and NO shared
     mutable per-job state in this process. The only shared object is
     the Redis connection pool with per-call socket timeouts. One job's
     malformed body dies in validation (422) before any queue call; one
     job's death in the DLQ is just a hash in Redis. Neither can gate
     another caller's submission.
  2. F-E fixed structurally: every queue-touching endpoint is a plain
     `def` — FastAPI runs those on the AnyIO worker threadpool, so the
     event loop never executes blocking I/O. /health is `async def`
     with ZERO I/O (liveness must survive a frozen Redis); /ready is
     the endpoint that actually touches the queue.
  3. No untrackable 202: the 202 is returned only AFTER enqueue()'s Lua
     script has atomically created the job hash and pushed it pending.
     If you hold a 202, GET /job/{id} finds the job — there is no
     "landed later" window.
  4. Never lie about state: unknown job_id -> 404 job_not_found
     (distinct shape). Queue unreachable -> 503 queue_unavailable
     ("status unknown right now"), never 404, never a fabricated
     status, and never a 202 with a job_id that wasn't enqueued.
  5. Cheap validation only: `sid` must be a non-empty string usable as
     a queue key and URL path segment. Everything else passes through
     untouched — the harness/worker owns real Twilio parsing. Rejecting
     more here would duplicate that logic and drift from it.

This file talks to queue state ONLY through TransmissionQueue
(enqueue / get_job / stats / ping). It must never import
production_harness, resilient_harness, or anything under governance/ —
that synchronous coupling is the bug this file exists to remove.
test_api_server_v2.py asserts this at import time.

Plug-in seam (deliberately not built here):
  INGRESS_GUARDS below is the single attachment point for
  rate_limiter_v2.py (F-F: key on connecting IP / authenticated
  principal — NEVER on attacker-supplied payload identity) and for any
  future scoped circuit breaker, if one is still wanted once nothing
  synchronous remains to break. The existing api_key_auth.require_api_key
  attaches there today when ICEBERG_API_KEYS is configured.

Run:  python3 api_server_v2.py            (env: INGRESS_HOST/PORT,
      TRANSMISSION_REDIS_URL, TRANSMISSION_NAMESPACE, ICEBERG_API_KEYS)
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import redis  # exception types only — queue state goes through TransmissionQueue
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictStr, field_validator, model_validator

from backpressure import backpressure_delay_seconds
from queue_schema import TransmissionQueue
from api_key_auth import require_api_key
from human_review_ledger import get_human_review_ledger

SERVICE = "sentinel-ingress"
VERSION = "2.0.0"

# Ingress backpressure. The queue has no hard limit. As it fills, each
# submission waits a little longer, up to INGRESS_MAX_DELAY_SECONDS at
# full. Nothing is refused. Capacity can be changed via the environment
# without a code edit. Set it to 0 to turn the pause off.
TRANSMISSION_QUEUE_CAPACITY = int(
    os.environ.get("SENTINEL_TRANSMISSION_QUEUE_CAPACITY", "10000")
)
INGRESS_MAX_DELAY_SECONDS = 2.0

# --------------------------------------------------------------------------
# Logging: reuse the project's structured-JSON convention when importable
# (operational_resilience lives in the inner sentinel_os/ dir), else fall
# back to an equivalent local formatter so this file runs from repo root.
# --------------------------------------------------------------------------
def _project_logger(name: str) -> logging.Logger:
    here = os.path.dirname(os.path.abspath(__file__))
    for extra in (here, os.path.join(here, "sentinel_os")):
        if extra not in sys.path and os.path.isdir(extra):
            sys.path.append(extra)
    try:
        from operational_resilience import setup_logging  # type: ignore
        return setup_logging(name)
    except Exception:
        import json as _json

        class _JF(logging.Formatter):
            def format(self, record: logging.LogRecord) -> str:
                return _json.dumps({
                    "timestamp": datetime.now(timezone.utc).isoformat(),
                    "level": record.levelname,
                    "logger": record.name,
                    "message": record.getMessage(),
                })

        lg = logging.getLogger(name)
        if not lg.handlers:
            h = logging.StreamHandler()
            h.setFormatter(_JF())
            lg.addHandler(h)
        lg.setLevel(logging.INFO)
        return lg


logger = _project_logger("IngressV2")

# --------------------------------------------------------------------------
# Configuration (env). The ingress owns no queue tuning — retry/backoff/
# lease policy belongs to queue_schema.py defaults and the worker.
# --------------------------------------------------------------------------
REDIS_URL = os.getenv("TRANSMISSION_REDIS_URL", "redis://localhost:6379/0")

# Converter, not a handshake (F-J: the ingress and worker used to have
# two INDEPENDENT queue-identity knobs -- TRANSMISSION_NAMESPACE here,
# --queue-name/SENTINEL_QUEUE_NAME on the worker -- that had to be set
# to values which happened to resolve to the same physical Redis key
# prefix. With stock defaults on both sides they did NOT (confirmed
# live: a submitted job sat at 'pending' forever, the worker polled an
# empty keyspace, no error anywhere). A handshake would only catch that
# mismatch after the fact, at startup. This removes the second knob
# instead: SENTINEL_QUEUE_ID is the one shared identifier both
# processes read by default. The worker's queue library (queue_schema.py)
# already turns a bare name into prefix "sq:{name}" for its dialect;
# the ingress derives the identical prefix here rather than taking an
# independently-set raw namespace. TRANSMISSION_NAMESPACE remains as an
# explicit escape hatch for direct dialect-level control (e.g. running
# the ingress against a namespace with no worker attached at all), and
# takes precedence when set -- but nobody has to remember to set it for
# the common case to work.
_QUEUE_ID = os.getenv("SENTINEL_QUEUE_ID", "v12")
NAMESPACE = os.getenv("TRANSMISSION_NAMESPACE") or f"sq:{_QUEUE_ID}"
MAX_BODY_BYTES = int(os.getenv("INGRESS_MAX_BODY_BYTES", str(256 * 1024)))
RETRY_AFTER_S = int(os.getenv("INGRESS_RETRY_AFTER_SECONDS", "5"))

# --------------------------------------------------------------------------
# Guard seam — the ONE place auth / rate limiting / future scoped breakers
# attach. Order matters: guards run left to right.
#
#   * TODAY: api_key_auth.require_api_key (current production auth, which
#     already rate-limits pre-auth ATTEMPTS by connecting IP) attaches
#     automatically when ICEBERG_API_KEYS is set.
#   * NEXT (out of scope here, F-F): rate_limiter_v2 appends its own
#     dependency:   INGRESS_GUARDS.append(Depends(rate_limit_v2))
#     keyed on connecting IP / authenticated principal — never on any
#     identity the payload supplies.
#
# /health deliberately takes NO guards: liveness must not depend on auth
# config, rate budgets, or Redis.
# --------------------------------------------------------------------------
INGRESS_GUARDS: List[Any] = []

_REQUIRE_KEYS = os.getenv("ICEBERG_REQUIRE_API_KEYS", "").lower() in ("1", "true", "yes")
if os.getenv("ICEBERG_API_KEYS") or _REQUIRE_KEYS:
    try:
        from api_key_auth import require_api_key  # type: ignore
        INGRESS_GUARDS.append(Depends(require_api_key))
        logger.info("ingress auth: api_key_auth.require_api_key attached")
    except Exception as exc:  # pragma: no cover - config error path
        if _REQUIRE_KEYS:
            raise RuntimeError(
                "ICEBERG_REQUIRE_API_KEYS=true but api_key_auth could not be "
                f"imported ({exc}); refusing to start an open ingress."
            ) from exc
        logger.warning(f"ingress auth: api_key_auth unavailable ({exc}); starting OPEN")

    # F-F: rate limiting keyed on validated caller identity, never
    # connecting IP (this ingress sits behind nginx — one IP for every
    # caller — and never on any payload-supplied identity). Attached
    # ONLY here, alongside auth: without a validated principal there is
    # no safe identity to bucket by, and falling back to IP for an
    # unauthenticated deployment would silently reintroduce the exact
    # shared-IP defect (F-F) this file exists to fix. Appended after
    # the auth guard above so it always runs second: an unvalidated key
    # 401/403s at require_api_key first and never reaches this bucket.
    try:
        from rate_limiter_v2 import rate_limit_v2  # type: ignore
        INGRESS_GUARDS.append(Depends(rate_limit_v2))
        logger.info("ingress rate limiting: rate_limiter_v2.rate_limit_v2 attached")
    except Exception as exc:  # pragma: no cover - config error path
        logger.warning(f"ingress rate limiting: rate_limiter_v2 unavailable ({exc}); starting WITHOUT it")
else:
    logger.warning(
        "ingress auth: DISABLED (no ICEBERG_API_KEYS set) — dev mode only. "
        "Set ICEBERG_API_KEYS=key:name to attach the existing guard. "
        "Rate limiting (rate_limiter_v2) also does not attach in this mode: "
        "there is no validated caller identity to bucket by without auth, "
        "and bucketing by connecting IP behind nginx would reintroduce F-F."
    )

# --------------------------------------------------------------------------
# Who may answer as a person. ICEBERG_REVIEWERS lists the names, out of
# ICEBERG_API_KEYS, whose key belongs to somebody who reviews decisions. Such a
# key reviews and submits nothing; every other key submits and reviews nothing.
# Without the split, the program that sends a case could also record that a
# human agreed with it.
#
# A key is still not a person: it shows that somebody held the reviewer's key.
# --------------------------------------------------------------------------
def _reviewers() -> Optional[frozenset]:
    """The names that may review. None: nobody said, which only a development profile lets pass."""
    names = frozenset(name.strip() for name in os.getenv("ICEBERG_REVIEWERS", "").split(",") if name.strip())
    if names:
        return names
    return frozenset() if os.getenv("FORTRESS_ENV") == "production" else None


def _check_reviewers() -> None:
    """A reviewer's name with no key is a misspelt setting, and the key it meant would count as a program's."""
    named = {pair.split(":", 1)[1].strip() for pair in os.getenv("ICEBERG_API_KEYS", "").split(",") if ":" in pair}
    unknown = sorted((_reviewers() or frozenset()) - named)
    if unknown:
        raise RuntimeError(f"ICEBERG_REVIEWERS names {', '.join(unknown)}, and no key in ICEBERG_API_KEYS has that name")


_check_reviewers()


def _submits_cases(principal: Any) -> None:
    name = principal.get("name") if isinstance(principal, dict) else None
    if name in (_reviewers() or ()):
        raise HTTPException(status_code=403, detail="a_reviewers_key_submits_nothing")


SUBMIT_GUARDS: List[Any] = list(INGRESS_GUARDS)
if INGRESS_GUARDS:
    def _submitter_guard(principal: Dict[str, Any] = Depends(require_api_key)) -> None:
        _submits_cases(principal)
    SUBMIT_GUARDS.append(Depends(_submitter_guard))

# --------------------------------------------------------------------------
# App + queue lifecycle. The queue client is constructed at startup and is
# the process's ONLY shared state: a connection pool (max 64) whose every
# call carries socket timeouts. TransmissionQueue's constructor performs no
# network I/O, so the ingress starts (and serves /health, and returns honest
# 503s) even if Redis is down at boot.
# --------------------------------------------------------------------------
@asynccontextmanager
async def _lifespan(app: FastAPI):
    app.state.queue = TransmissionQueue(redis_url=REDIS_URL, namespace=NAMESPACE)
    logger.info(f"ingress up: queue namespace='{NAMESPACE}' redis='{REDIS_URL}'")
    yield
    logger.info("ingress shutdown")


app = FastAPI(
    title="Sentinel OS Ingress (v2, queued)",
    description="Stateless submit/poll front for the transmission queue. "
                "Does no governance work; sentinel_worker.py drains the queue.",
    version=VERSION,
    lifespan=_lifespan,
)


def get_queue(request: Request) -> TransmissionQueue:
    return request.app.state.queue


# Oversize guard: refuse obviously huge bodies before parsing them. This is
# ingress hygiene, not rate limiting. Honest limitation: it checks the
# declared Content-Length; a chunked request without one is bounded by the
# fronting proxy (nginx client_max_body_size), same as today.
@app.middleware("http")
async def _body_size_guard(request: Request, call_next):
    if request.method == "POST":
        cl = request.headers.get("content-length", "")
        if cl.isdigit() and int(cl) > MAX_BODY_BYTES:
            return JSONResponse(
                status_code=413,
                content={
                    "error": "payload_too_large",
                    "limit_bytes": MAX_BODY_BYTES,
                    "detail": "Call record exceeds the ingress body limit; "
                              "nothing was enqueued.",
                },
            )
    return await call_next(request)


# --------------------------------------------------------------------------
# Submission model — the CHEAP, UNAMBIGUOUS checks only.
#
# `sid` is the job identity: it keys the queue hash and is the /job/{id}
# path segment, so it must be a real, non-blank string with no whitespace,
# control characters, or '/'. StrictStr means a numeric sid (12345) is a
# type error, not silently coerced. EVERYTHING else in the record is passed
# through untouched (extra="allow"): Twilio-shape parsing (status, duration,
# from/to, timestamps...) is the harness's logic and is deliberately NOT
# duplicated here — a record with sid present but garbage elsewhere is
# ADMITTED and will dead-letter with a real reason + error trail, which is
# the queue doing its job, not a validation gap.
# --------------------------------------------------------------------------
def _validate_job_key(v: str, field_name: str) -> str:
    """Shared sanity check for any field that becomes job_id -- the
    queue hash key AND the /job/{id} URL path segment. Used by both
    CallSubmission.sid (IcebergProductionHarness/IVR path) and
    DecisionSubmission.episode_id (GovernanceHarness/
    cassette path, see sentinel_worker.py's
    GovernanceHarnessJobAdapter) -- the key-shape requirement is the
    same regardless of which domain the submission governs."""
    if v != v.strip() or not v.strip():
        raise ValueError(f"{field_name} must be non-blank with no surrounding whitespace")
    if any(ch.isspace() or ord(ch) < 0x20 or ch == "\x7f" for ch in v):
        raise ValueError(f"{field_name} must not contain whitespace or control characters")
    if "/" in v:
        raise ValueError(f"{field_name} must be usable as a URL path segment ('/' not allowed)")
    return v


class CallSubmission(BaseModel):
    model_config = ConfigDict(extra="allow")

    sid: StrictStr = Field(min_length=1, max_length=256,
                           description="Twilio call SID; becomes the job_id.")

    @field_validator("sid")
    @classmethod
    def _sid_is_a_sane_key(cls, v: str) -> str:
        return _validate_job_key(v, "sid")


# --------------------------------------------------------------------------
# Submission model, GovernanceHarness path (any cassette). Same cheap-validation
# posture as CallSubmission above: episode_id is the job key (checked the
# same way sid is), everything else (requested/actual/outcome_reasons/
# actor_report/attributes) passes through untouched with extra="allow" --
# GovernanceHarnessJobAdapter._payload_to_episode
# (sentinel_worker.py) owns real episode-shape validation, and a
# malformed body here is ADMITTED and will dead-letter with a real
# reason, same as a malformed call record already does on /submit-call.
# --------------------------------------------------------------------------
class DecisionSubmission(BaseModel):
    model_config = ConfigDict(extra="allow")

    episode_id: StrictStr = Field(min_length=1, max_length=256,
                                  description="Episode identity; becomes the job_id.")
    # The production worker records only episodes its observed events reproduce
    # (sentinel_worker.py, require_events), so a submission without events would be
    # accepted here and dead-lettered later. Cheap shape check only; the worker still
    # owns real event and episode validation.
    events: List[Dict[str, Any]] = Field(min_length=1,
        description="Observed events (EventV1 field dicts) the episode is assembled from.")

    @model_validator(mode="after")
    def _events_replace_actual_and_actor_report(self) -> "DecisionSubmission":
        stated = [name for name in ("actual", "actor_report") if name in (self.model_extra or {})]
        if stated:
            raise ValueError(f"with events, {' and '.join(stated)} come from the events and must be omitted")
        return self

    @field_validator("episode_id")
    @classmethod
    def _episode_id_is_a_sane_key(cls, v: str) -> str:
        return _validate_job_key(v, "episode_id")


# Old name, kept so existing imports keep working.
MortgageDecisionSubmission = DecisionSubmission


class HumanSelectionSubmission(BaseModel):
    model_config = ConfigDict(extra="forbid")

    human_selection: StrictStr
    rationale: Optional[StrictStr] = None

    @field_validator("human_selection")
    @classmethod
    def _selection_is_valid(cls, value: str) -> str:
        if value not in {"CONCUR", "OVERRIDE", "ESCALATE"}:
            raise ValueError("human_selection must be CONCUR, OVERRIDE, or ESCALATE")
        return value


def _reviewing(principal: Dict[str, Any] = Depends(require_api_key)) -> Dict[str, Any]:
    """Who may not review is told so before the ledger is opened for them."""
    _reviewer_name(principal)
    return principal


def get_human_review_ledger_dependency():
    """Resolve the shared, integrity-preserving governance ledger adapter."""
    return get_human_review_ledger()


def _iso(epoch: Optional[float]) -> Optional[str]:
    if epoch is None:
        return None
    return datetime.fromtimestamp(float(epoch), tz=timezone.utc).isoformat()


def _canonical(payload: Any) -> str:
    """The form enqueue() checksums a payload in: sorted keys, no spaces."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


def _queue_unavailable(exc: Exception) -> HTTPException:
    logger.error(f"queue unavailable: {type(exc).__name__}: {exc}")
    return HTTPException(
        status_code=503,
        detail={
            "error": "queue_unavailable",
            "detail": "The transmission queue is unreachable; job state is "
                      "unknown right now. Retry shortly.",
        },
        headers={"Retry-After": str(RETRY_AFTER_S)},
    )


def _ingress_pause(q: TransmissionQueue) -> None:
    """Slow a submission down as the queue fills. Never refuses work."""
    if TRANSMISSION_QUEUE_CAPACITY <= 0:
        return
    try:
        depth = q.ready_depth()
    except (redis.exceptions.RedisError, OSError) as exc:
        raise _queue_unavailable(exc)
    delay = backpressure_delay_seconds(
        depth, TRANSMISSION_QUEUE_CAPACITY, INGRESS_MAX_DELAY_SECONDS
    )
    if delay > 0:
        time.sleep(delay)


# --------------------------------------------------------------------------
# POST /submit-call
# --------------------------------------------------------------------------
@app.post("/submit-call", status_code=202, dependencies=SUBMIT_GUARDS)
def submit_call(call: CallSubmission, q: TransmissionQueue = Depends(get_queue)) -> Dict[str, Any]:
    """Accept a Twilio-style call record and enqueue it.

    Returns 202 the moment the job is in the queue (as durable as the Redis
    behind it: DEPLOYMENT.md, "The queue"): enqueue() is a
    single atomic Lua script, and this handler does not return until it has.
    job_id == sid, and enqueue is idempotent on it: a client retry of the
    same submission gets the SAME job (deduped=true, current status echoed),
    never a duplicate and never a reset of a job already in flight.
    """
    _ingress_pause(q)
    try:
        out = q.enqueue(job_id=call.sid, payload=call.model_dump())
    except (redis.exceptions.RedisError, OSError) as exc:
        raise _queue_unavailable(exc)
    logger.info(f"submitted job_id={out['job_id']} status={out['status']} deduped={out['deduped']}")
    return {
        "job_id": out["job_id"],
        "status": out["status"],
        "deduped": out["deduped"],
        "status_url": f"/job/{out['job_id']}",
    }


# --------------------------------------------------------------------------
# POST /submit-decision  (also served at /submit-mortgage-decision, its
# original path, kept so existing clients keep working)
# --------------------------------------------------------------------------
@app.post("/submit-decision", status_code=202, dependencies=SUBMIT_GUARDS)
@app.post("/submit-mortgage-decision", status_code=202, dependencies=SUBMIT_GUARDS,
          include_in_schema=False)
def submit_decision(
    decision: DecisionSubmission, q: TransmissionQueue = Depends(get_queue)
) -> Dict[str, Any]:
    """Accept a decision payload for the worker's configured cassette and enqueue it.

    Mirrors submit_call above exactly (same atomicity guarantee, same
    idempotent-on-key semantics, same 503 posture) for the
    GovernanceHarness worker path
    (sentinel_worker.py's GovernanceHarnessJobAdapter) instead of the
    IcebergProductionHarness/IVR path submit_call feeds. job_id ==
    episode_id.
    """
    _ingress_pause(q)
    payload = decision.model_dump()
    try:
        out = q.enqueue(job_id=decision.episode_id, payload=payload)
        if out["deduped"]:
            # The queue already holds this episode id. The same content is a
            # client retry (echoed as before); other content is a changed
            # decision resubmitted under the same id, refused here, because
            # the queue would otherwise answer "done" and the worker's own
            # conflict check would never see it.
            held = q.get_job(decision.episode_id)
            if held is None:
                # Its record expired meanwhile: enqueue it afresh, and the
                # worker compares it with the ledger.
                out = q.enqueue(job_id=decision.episode_id, payload=payload)
            elif _canonical(held.get("payload")) != _canonical(payload) \
                    and payload.get("correction") is True:
                # A declared correction: queued under its own job id (the
                # episode id cannot be reused while its job is held); the
                # worker records it as replacing the decision under this id.
                digest = hashlib.sha256(_canonical(payload).encode()).hexdigest()
                out = q.enqueue(job_id=f"{decision.episode_id}.correction.{digest}",
                                payload=payload)
            elif _canonical(held.get("payload")) != _canonical(payload):
                raise HTTPException(status_code=409, detail={
                    "error": "episode_conflict",
                    "detail": f"Episode {decision.episode_id} was already submitted with other "
                              f"content; resubmit it with \"correction\": true to record it as "
                              f"a correction, or under a new episode id",
                })
    except (redis.exceptions.RedisError, OSError) as exc:
        raise _queue_unavailable(exc)
    logger.info(f"submitted job_id={out['job_id']} status={out['status']} deduped={out['deduped']}")
    return {
        "job_id": out["job_id"],
        "status": out["status"],
        "deduped": out["deduped"],
        "status_url": f"/job/{out['job_id']}",
    }


# --------------------------------------------------------------------------
# GET /job/{job_id}
# --------------------------------------------------------------------------
def _public_view(job: Dict[str, Any]) -> Dict[str, Any]:
    """Shape a queue record for callers. Payload is NOT echoed back (the
    caller submitted it; replaying call records out of a poll endpoint
    leaks PII for free). The error trail IS surfaced whenever it exists —
    'dead' must be diagnosable from this response alone."""
    status = job.get("status")
    view: Dict[str, Any] = {
        "job_id": job.get("job_id"),
        "status": status,
        "attempts": job.get("attempts", 0),
        "max_attempts": job.get("max_attempts"),
        "created_at": _iso(job.get("created_at")),
        "updated_at": _iso(job.get("updated_at")),
    }
    trail = job.get("error_trail") or []
    if isinstance(trail, list) and trail:
        view["error_trail"] = [
            {
                "attempt": e.get("attempt"),
                "reason": e.get("reason"),
                "error": e.get("error"),
                "at": _iso(e.get("at")),
            }
            for e in trail
        ]
        view["last_error"] = job.get("last_error")
    if status == "scheduled":
        view["scheduled_for"] = _iso(job.get("scheduled_for"))
        view["retry_in_s"] = max(0.0, round(float(job.get("scheduled_for", 0)) - time.time(), 3))
    elif status == "processing":
        view["claimed_by"] = job.get("claimed_by")
        view["lease_expires_at"] = _iso(job.get("lease_expires_at"))
    elif status == "done":
        view["completed_at"] = _iso(job.get("completed_at"))
        if "result" in job:
            view["result"] = job.get("result")
    elif status == "dead":
        view["dead_reason"] = job.get("dead_reason")
        view["died_at"] = _iso(job.get("died_at"))
    return view


@app.get("/job/{job_id}", dependencies=INGRESS_GUARDS)
def job_status(job_id: str, q: TransmissionQueue = Depends(get_queue)) -> Dict[str, Any]:
    """Current state of a submitted job: pending / scheduled / processing /
    done / dead. Distinct outcomes, never conflated:

      * 200 — the job exists; body carries state + diagnosis (dead includes
        dead_reason and the full error trail).
      * 404 job_not_found — this ID was NEVER accepted by the ingress.
        Not "pending", not a placeholder.
      * 503 queue_unavailable — the queue can't be consulted, so state is
        UNKNOWN. Deliberately not 404: unreachable is not nonexistent.
    """
    try:
        job = q.get_job(job_id)
    except (redis.exceptions.RedisError, OSError) as exc:
        raise _queue_unavailable(exc)
    if job is None:
        raise HTTPException(
            status_code=404,
            detail={
                "error": "job_not_found",
                "job_id": job_id,
                "detail": "No job with this ID was ever accepted; nothing "
                          "was enqueued under it.",
            },
        )
    return _public_view(job)


@app.get("/governance/decisions/{decision_id}")
def get_governance_decision(
        decision_id: int,
        principal: Dict[str, Any] = Depends(require_api_key),
        ledger=Depends(get_human_review_ledger_dependency)) -> Dict[str, Any]:
    """Return the stored decision record for an authenticated reviewer."""
    _reviewer_name(principal)
    try:
        result = ledger.get_decision_with_cassette(decision_id)
        _require_verified_decision(result)
        return result
    except ValueError as exc:
        if f"Decision {decision_id} not found" in str(exc):
            raise HTTPException(status_code=404, detail="governed_decision_not_found") from exc
        logger.error(f"decision review integrity failure id={decision_id}: {exc}")
        raise HTTPException(status_code=503, detail="decision_review_unavailable") from exc
    except Exception as exc:
        logger.error(f"decision review unavailable id={decision_id}: {type(exc).__name__}: {exc}")
        raise HTTPException(status_code=503, detail="decision_review_unavailable") from exc


# The ledger's wording when record_human_selection finds no governance_decision
# row for the hash it was given. A real ledger test pins it, so a rewording
# there fails a test here instead of quietly turning 404s into 503s.
_SELECTION_PARENT_MISSING = "does not match any governance_decision row"


@app.post("/governance/decisions/{decision_id}/human-selection", status_code=201)
def submit_human_selection(
        decision_id: int,
        selection: HumanSelectionSubmission,
        principal: Dict[str, Any] = Depends(_reviewing),
        ledger=Depends(get_human_review_ledger_dependency)) -> Dict[str, Any]:
    """Record an authenticated human's selection against the stored hash."""
    selected_by = _reviewer_name(principal)
    try:
        result = ledger.get_decision_with_cassette(decision_id)
        _require_verified_decision(result)
        decision = result["decision"]
        decision_hash = decision.get("current_hash")
        if not decision_hash:
            logger.error(f"decision review record lacks current hash id={decision_id}")
            raise HTTPException(status_code=503, detail="decision_review_unavailable")
    except ValueError as exc:
        if f"Decision {decision_id} not found" in str(exc):
            raise HTTPException(status_code=404, detail="governed_decision_not_found") from exc
        logger.error(f"decision review integrity failure id={decision_id}: {exc}")
        raise HTTPException(status_code=503, detail="decision_review_unavailable") from exc
    except HTTPException:
        raise
    except Exception as exc:
        logger.error(f"decision review unavailable id={decision_id}: {type(exc).__name__}: {exc}")
        raise HTTPException(status_code=503, detail="decision_review_unavailable") from exc

    try:
        recorded = ledger.record_human_selection(
            decision_hash=decision_hash,
            # The API speaks CONCUR / OVERRIDE / ESCALATE; the ledger stores the
            # lowercase constants. The request model has already restricted the
            # value to those three, so lower() maps each to its ledger constant.
            human_selection=selection.human_selection.lower(),
            selected_by=selected_by,
            rationale=selection.rationale,
        )
    except ValueError as exc:
        if _SELECTION_PARENT_MISSING in str(exc):
            # The row disappeared between lookup and write.
            raise HTTPException(status_code=404, detail="governed_decision_not_found") from exc
        # Any other ValueError means this route sent the ledger something it
        # refuses. That is a fault on our side, not a missing decision, so it
        # is logged and reported as a failed write.
        logger.error(f"human selection ledger rejected the write id={decision_id}: {exc}")
        raise HTTPException(status_code=503, detail="human_selection_recording_failed") from exc
    except Exception as exc:
        logger.error(f"human selection ledger write failed id={decision_id}: {type(exc).__name__}: {exc}")
        raise HTTPException(status_code=503, detail="human_selection_recording_failed") from exc
    if recorded.get("status") != "created" or recorded.get("decision_hash") != decision_hash:
        logger.error(f"human selection ledger did not confirm expected write id={decision_id}")
        raise HTTPException(status_code=503, detail="human_selection_recording_failed")
    return recorded


def _reviewer_name(principal: Dict[str, Any]) -> str:
    """Use the API key's configured principal name, never request identity."""
    name = principal.get("name") if isinstance(principal, dict) else None
    if not isinstance(name, str) or not name.strip():
        raise HTTPException(status_code=403, detail="authenticated_reviewer_identity_missing")
    allowed = _reviewers()
    if allowed is not None and name.strip() not in allowed:
        raise HTTPException(status_code=403, detail="not_a_reviewers_key")
    return name.strip()


def _require_verified_decision(result: Dict[str, Any]) -> None:
    proof = result.get("cassette_proof") if isinstance(result, dict) else None
    if not isinstance(proof, dict) or proof.get("integrity_verified") is not True:
        raise RuntimeError("decision cassette integrity was not verified")


# --------------------------------------------------------------------------
# Health (liveness) vs readiness — split on purpose (F-E).
# --------------------------------------------------------------------------
@app.get("/health")
async def health() -> Dict[str, Any]:
    """Liveness. `async def`, zero I/O, no guards: answers instantly even
    with Redis frozen, the threadpool saturated, or auth misconfigured.
    Proves the event loop is alive — nothing more. Queue truth lives in
    /ready and /queue/stats."""
    return {
        "status": "alive",
        "service": SERVICE,
        "version": VERSION,
        "time": datetime.now(timezone.utc).isoformat(),
    }


# F-J follow-up: a queue whose ingress and worker disagree about the queue
# name looks perfectly healthy (Redis answers, depth just grows). The only
# visible symptom is that nothing has EVER been claimed. The queue keeps no
# lifetime "claimed" counter, but any claim ends in at least one of these
# counters (or is still in `processing`), so "all zero + nothing processing
# + work waiting longer than the grace period" means no worker has ever
# drained this namespace.
_NO_WORKER_WARN_AFTER_S = float(os.getenv("NO_WORKER_WARN_AFTER_S", "60"))
_DRAIN_COUNTERS = ("completed", "dead", "retries", "reaped", "heartbeats")


def _drain_warnings(stats: Dict[str, Any]) -> list:
    warnings = []
    counters = stats.get("counters") or {}
    age = stats.get("oldest_pending_age_s")
    never_drained = (
        stats.get("processing", 0) == 0
        and all(int(counters.get(k, 0) or 0) == 0 for k in _DRAIN_COUNTERS)
    )
    if never_drained and age is not None and age > _NO_WORKER_WARN_AFTER_S:
        msg = (f"no worker has ever drained queue namespace '{NAMESPACE}': oldest job "
               f"has waited {age:.0f}s with nothing claimed. Check that the worker runs "
               f"with the same SENTINEL_QUEUE_ID (or queue name) as this ingress.")
        warnings.append({"code": "no_worker_has_drained", "namespace": NAMESPACE, "detail": msg})
        logger.warning(msg)
    return warnings


@app.get("/ready")
def ready(q: TransmissionQueue = Depends(get_queue)) -> Dict[str, Any]:
    """Readiness: can this ingress actually accept work right now?"""
    try:
        q.ping()
        st = q.stats()
        return {"ready": True, "queue": st, "warnings": _drain_warnings(st)}
    except (redis.exceptions.RedisError, OSError) as exc:
        raise HTTPException(
            status_code=503,
            detail={"ready": False, "error": "queue_unavailable",
                    "detail": f"{type(exc).__name__}: {exc}"},
            headers={"Retry-After": str(RETRY_AFTER_S)},
        )


@app.get("/queue/stats", dependencies=INGRESS_GUARDS)
def queue_stats(q: TransmissionQueue = Depends(get_queue)) -> Dict[str, Any]:
    """Depth per state + oldest-pending staleness, straight from
    TransmissionQueue.stats(). Operational visibility only."""
    try:
        st = q.stats()
        return {**st, "warnings": _drain_warnings(st)}
    except (redis.exceptions.RedisError, OSError) as exc:
        raise _queue_unavailable(exc)


# --------------------------------------------------------------------------
# Entrypoint. workers=1 is the honest default for a Chromebook; scale by
# raising INGRESS_WORKERS or replicas — the ingress is stateless, so any
# number of processes can front the same queue namespace safely.
# --------------------------------------------------------------------------
if __name__ == "__main__":
    import uvicorn

    kw: Dict[str, Any] = {}
    if os.getenv("SSL_CERTFILE") and os.getenv("SSL_KEYFILE"):
        kw["ssl_certfile"] = os.environ["SSL_CERTFILE"]
        kw["ssl_keyfile"] = os.environ["SSL_KEYFILE"]
    uvicorn.run(
        "api_server_v2:app",
        host=os.getenv("INGRESS_HOST", "0.0.0.0"),  # nosec B104 -- overridable via INGRESS_HOST; 0.0.0.0 default is for containerized deployment
        port=int(os.getenv("INGRESS_PORT", "8000")),
        workers=int(os.getenv("INGRESS_WORKERS", "1")),
        **kw,
    )
