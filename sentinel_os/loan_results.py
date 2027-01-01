"""
loan_results.py -- close loan outcome obligations from a results file.

Every recorded mortgage decision owes its outcome (outcome_v1: an
obligation the twin derives from the decision's hashed
outcome_obligation declaration). Until now nothing fed loan results back
in, so every obligation could only age into overdue. This module is that
feed: it reads a results file the lender's servicing system exports, finds
each loan's recorded decision on the PRIMARY ledger, and records the
result on the TWIN through the same transition endpoint every other
caller uses (obligation_supersession.py abandons through it). No new
twin-side mechanism.

WHAT A RESULTS ROW IS
----------------------
One row per loan, CSV, with at least the id column (default
loan_number, the episode id the decision was recorded under) and
resolution_type. resolution_date, outstanding_balance_at_resolution and
recovery_amount ride along into resolved_value; that is the shape the
mortgage cassette's classify_outcome reads (see its module docstring).
The sample population CSV already has these columns.

  empty resolution_type      -> not resolved yet; counted, nothing written
  a type the cassette knows  -> RESOLVED, favorable from classify_outcome
  any other type             -> reported (unrecognised), nothing written:
                                forbearance and permanent modification are
                                not resolutions (a modification abandons
                                through obligation_supersession.py)

NO SILENT GUESSES
------------------
Every row ends in exactly one status, and only STATUS_RESOLVE writes.
An unknown loan, a loan whose decision opened no obligation, a twin that
has not derived the obligation yet, an obligation already closed with
another result, a resolution dated before the decision, or several live
decisions under one id: each is reported with why, never written.
Re-running the same file is a no-op for every loan already resolved with
the same result (STATUS_ALREADY_RESOLVED).

WHERE THIS RUNS
-----------------
On the primary, like obligation_sweep.py and obligation_supersession.py:
it reads the primary's own ledger and calls the twin with the ship token.
Scheduling it (and the sweep after it) is a deployment decision; the
operations runbook gives a schedule.
"""

from __future__ import annotations

import calendar
import csv
import logging
import time
from dataclasses import asdict, dataclass
from typing import Any, Callable, Dict, Iterable, List, Optional

from event_v1 import PROVENANCE_ESTIMATED, PROVENANCE_STAMPS
from governance.counted_rows import COUNTED, HOLD_A_KEY, NOT_OURS, judge_over, whole_rows
from outcome_v1 import OUTCOME_OPEN, OUTCOME_RESOLVED, MaturationRule

_log = logging.getLogger(__name__)

STATUS_RESOLVE = "resolve"
STATUS_ALREADY_RESOLVED = "already_resolved"
STATUS_NOT_RESOLVED_YET = "not_resolved_yet"
STATUS_UNRECOGNISED = "unrecognised_resolution"
STATUS_UNREADABLE = "unreadable_row"
STATUS_UNKNOWN_LOAN = "unknown_loan"
STATUS_NO_OBLIGATION = "no_obligation"
STATUS_NOT_DERIVED = "obligation_not_derived"
STATUS_AMBIGUOUS = "several_live_decisions"
STATUS_CONFLICT = "conflict"
STATUS_NOT_COUNTED = "decision_not_vouched"

VALUE_FIELDS = ("resolution_type", "resolution_date",
                "outstanding_balance_at_resolution", "recovery_amount")


@dataclass(frozen=True)
class LoanResult:
    """One row of the results file, as read."""

    loan_id: str
    resolved_value: Dict[str, Any]
    resolved_at: Optional[float]
    line: int


@dataclass
class ResultOutcome:
    loan_id: str
    line: int
    status: str
    detail: str = ""
    obligation_id: Optional[str] = None
    resolved_at: Optional[float] = None
    resolved_value: Optional[Dict[str, Any]] = None
    favorable: Optional[bool] = None

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _number(text: str) -> Optional[float]:
    text = (text or "").strip()
    return float(text) if text else None


def _date(text: str) -> Optional[float]:
    """YYYY-MM-DD as the UTC epoch at midnight; None when empty."""
    text = (text or "").strip()
    if not text:
        return None
    return float(calendar.timegm(time.strptime(text, "%Y-%m-%d")))


def read_results(rows: Iterable[Dict[str, str]], id_column: str = "loan_number",
                 ) -> List[Any]:
    """Each CSV row as a LoanResult, or a ResultOutcome when it cannot be
    read (no id, a date or amount that does not parse). Line numbers count
    the header as line 1."""
    read: List[Any] = []
    for index, row in enumerate(rows, start=2):
        loan_id = (row.get(id_column) or "").strip()
        if not loan_id:
            read.append(ResultOutcome("", index, STATUS_UNREADABLE,
                                      f"no {id_column} on this row"))
            continue
        kind = (row.get("resolution_type") or "").strip()
        try:
            value: Dict[str, Any] = {"resolution_type": kind}
            value["resolution_date"] = (row.get("resolution_date") or "").strip() or None
            for name in ("outstanding_balance_at_resolution", "recovery_amount"):
                amount = _number(row.get(name) or "")
                if amount is not None:
                    value[name] = amount
            mechanism = (row.get("involuntary_closure_mechanism") or "").strip()
            if mechanism:
                value["resolution_mechanism"] = mechanism
            at = _date(row.get("resolution_date") or "")
        except ValueError as exc:
            read.append(ResultOutcome(loan_id, index, STATUS_UNREADABLE, str(exc)))
            continue
        read.append(LoanResult(loan_id, value, at, index))
    return read


def classify(result: LoanResult, classify_outcome: Callable[[Dict[str, Any]], Optional[bool]],
             ) -> Optional[ResultOutcome]:
    """The verdict a result row needs before any lookup, or None when it is
    a resolution the cassette recognises."""
    kind = result.resolved_value.get("resolution_type")
    if not kind:
        return ResultOutcome(result.loan_id, result.line, STATUS_NOT_RESOLVED_YET)
    if classify_outcome(result.resolved_value) is None:
        return ResultOutcome(result.loan_id, result.line, STATUS_UNRECOGNISED,
                             f"resolution_type {kind!r} is not a resolution this cassette "
                             f"classifies; nothing recorded")
    if result.resolved_at is None:
        return ResultOutcome(result.loan_id, result.line, STATUS_UNREADABLE,
                             "a resolution needs its resolution_date")
    return None


def decide(result: LoanResult, decisions: List[Dict[str, Any]],
           obligations: Dict[str, Dict[str, Any]],
           classify_outcome: Callable[[Dict[str, Any]], Optional[bool]]) -> ResultOutcome:
    """Pure: what to do with one readable, recognised result row, given the
    loan's governance decisions on the primary (each with current_hash,
    outcome_obligation, supersedes_hash, replaces_hash) and the twin's
    obligations by id. A decision another one replaces (a correction under
    the same id, step 81) is no longer in force, but a result already
    recorded against it stands: it is not recorded again (step 94).
    supersedes_hash is never set on a governance decision (an Item 6
    supersession is its own decision_supersession row, which opens no
    obligation and is not read here), so a decision a person superseded
    keeps tracking the loan; only replaces_hash takes one out of force."""
    def outcome(status, detail="", **kw):
        return ResultOutcome(result.loan_id, result.line, status, detail, **kw)

    if not decisions:
        return outcome(STATUS_UNKNOWN_LOAN, "no governance decision recorded under this id")
    unsure = next((d["not_counted"] for d in decisions if d.get("not_counted")), None)
    if unsure:
        return outcome(STATUS_NOT_COUNTED, f"a decision under this id is not one this job can say the "
                       f"ledger wrote ({unsure}), and a closed obligation is never reopened")
    superseded = {d.get(key) for d in decisions
                  for key in ("supersedes_hash", "replaces_hash") if d.get(key)}
    live = [d for d in decisions if d["current_hash"] not in superseded]
    if len(live) != 1:
        return outcome(STATUS_AMBIGUOUS,
                       f"{len(live)} decisions under this id that nothing supersedes")
    decision = live[0]
    declaration = decision.get("outcome_obligation")
    if not declaration:
        return outcome(STATUS_NO_OBLIGATION, "the decision opened no outcome obligation")
    try:
        rule = MaturationRule.parse(declaration)
    except (ValueError, OverflowError) as exc:
        return outcome(STATUS_NO_OBLIGATION, f"unreadable declaration: {exc}")
    obligation_id = f"{decision['current_hash']}:{rule.kind}"
    held = obligations.get(obligation_id)
    # A loan has one result. If it was already recorded against a decision
    # this one replaced (a correction made after the loan resolved), it is
    # not recorded a second time against the correction.
    earlier = [f"{d['current_hash']}:{rule.kind}" for d in decisions
               if d["current_hash"] in superseded
               and obligations.get(f"{d['current_hash']}:{rule.kind}", {}).get("state")
               == OUTCOME_RESOLVED]
    if earlier and (held is None or held.get("state") != OUTCOME_RESOLVED):
        obligation_id = earlier[0]
        held = obligations[obligation_id]
    if held is None:
        return outcome(STATUS_NOT_DERIVED, "the twin has not derived this obligation yet",
                       obligation_id=obligation_id)
    favorable = classify_outcome(result.resolved_value)
    common = dict(obligation_id=obligation_id, resolved_at=result.resolved_at,
                  resolved_value=result.resolved_value, favorable=favorable)
    if held.get("state") == OUTCOME_RESOLVED:
        same = (held.get("resolved_value") == result.resolved_value
                and held.get("favorable") == favorable
                and float(held.get("resolved_at") or -1) == result.resolved_at)
        if same:
            return outcome(STATUS_ALREADY_RESOLVED, **common)
        return outcome(STATUS_CONFLICT, "already resolved with another result; a closed "
                       "obligation is not reopened", **common)
    if held.get("state") != OUTCOME_OPEN:
        return outcome(STATUS_CONFLICT, f"obligation is {held.get('state')}, not open",
                       **common)
    opened = held.get("opened_at")
    if isinstance(opened, (int, float)) and result.resolved_at < float(opened):
        return outcome(STATUS_CONFLICT, "resolution dated before the decision was made",
                       **common)
    return outcome(STATUS_RESOLVE, **common)


def fetch_decisions(ledger_conn, loan_ids: Iterable[str]) -> Dict[str, List[Dict[str, Any]]]:
    """Every governance decision recorded under each id, oldest first. One
    the ledger did not write is left out, with a log line; one this job
    cannot check carries why in `not_counted`."""
    ids = sorted(set(loan_ids))
    found: Dict[str, List[Dict[str, Any]]] = {i: [] for i in ids}
    if not ids:
        return found
    with ledger_conn.cursor() as cur:
        rows = whole_rows(cur, "record_kind = 'governance_decision' "
                               "AND input_data->>'episode_id' = ANY(%s)", (ids,))
    verdicts = judge_over(ledger_conn, rows)
    for row in rows:
        answer, why = verdicts[row["id"]]
        loan_id = str(row["input_data"]["episode_id"])  # the database matched its text
        if answer == NOT_OURS:
            _log.error("SECURITY: decision row %s for %s is not counted (%s); run verify_ledger.py",
                       row["id"], loan_id, why)
            continue
        found[loan_id].append({
            "loan_id": loan_id, **{key: row[key] for key in (
                "current_hash", "outcome_obligation", "supersedes_hash", "replaces_hash")},
            "not_counted": None if answer == COUNTED else why or HOLD_A_KEY})
    return found


def fetch_obligations(twin_client, replica_id: str) -> Dict[str, Dict[str, Any]]:
    resp = twin_client.get(f"/replica/{replica_id}/obligations")
    resp.raise_for_status()
    return {o["obligation_id"]: o for o in resp.json()["obligations"]}


def plan(rows: Iterable[Dict[str, str]], ledger_conn, twin_client, replica_id: str,
         classify_outcome: Callable[[Dict[str, Any]], Optional[bool]],
         id_column: str = "loan_number") -> List[ResultOutcome]:
    """One ResultOutcome per row, computed, nothing recorded."""
    read = read_results(rows, id_column)
    outcomes: List[Optional[ResultOutcome]] = []
    pending: List[LoanResult] = []
    for item in read:
        if isinstance(item, ResultOutcome):
            outcomes.append(item)
            continue
        early = classify(item, classify_outcome)
        outcomes.append(early)
        if early is None:
            pending.append(item)
    seen: Dict[str, int] = {}
    for item in pending:
        seen[item.loan_id] = seen.get(item.loan_id, 0) + 1
    decisions = fetch_decisions(ledger_conn, [p.loan_id for p in pending])
    obligations = fetch_obligations(twin_client, replica_id) if pending else {}
    by_line = {}
    for item in pending:
        if seen[item.loan_id] > 1:
            by_line[item.line] = ResultOutcome(item.loan_id, item.line, STATUS_UNREADABLE,
                                               "this loan appears on more than one row")
            continue
        by_line[item.line] = decide(item, decisions[item.loan_id], obligations,
                                    classify_outcome)
    pending_lines = iter(p.line for p in pending)
    return [o if o is not None else by_line[next(pending_lines)] for o in outcomes]


def record(twin_client, replica_id: str, outcomes: List[ResultOutcome], provenance: str,
           method: Optional[str] = None) -> List[Dict[str, Any]]:
    """Record each STATUS_RESOLVE outcome on the twin. Nothing else writes."""
    if provenance not in PROVENANCE_STAMPS:
        raise ValueError(f"provenance must be one of {list(PROVENANCE_STAMPS)}")
    if provenance == PROVENANCE_ESTIMATED and not (method or "").strip():
        raise ValueError("an estimated resolution must name its method")
    recorded = []
    for o in outcomes:
        if o.status != STATUS_RESOLVE:
            continue
        resp = twin_client.post(
            f"/replica/{replica_id}/obligations/{o.obligation_id}/transition",
            json={"state": OUTCOME_RESOLVED, "resolved_at": o.resolved_at,
                  "resolved_value": o.resolved_value, "provenance": provenance,
                  "favorable": o.favorable, "method": method})
        resp.raise_for_status()
        recorded.append({"loan_id": o.loan_id, "obligation_id": o.obligation_id,
                         **resp.json()})
    return recorded


def main(argv: Optional[List[str]] = None) -> None:
    import argparse
    import json as _json
    import os

    import httpx
    import psycopg2 as _psycopg2

    from cassette_loader import CassetteLoader
    from obligation_sweep import ship_token_from_env

    ap = argparse.ArgumentParser(
        description="Close loan outcome obligations on the twin from a results CSV.")
    ap.add_argument("--results", required=True, help="results CSV")
    ap.add_argument("--id-column", default="loan_number",
                    help="column holding the episode id each decision was recorded under")
    ap.add_argument("--domain", default="mortgage",
                    help="cassette whose classify_outcome judges each result")
    ap.add_argument("--provenance", required=True, choices=list(PROVENANCE_STAMPS),
                    help="how these results are known: verified (from the servicing "
                         "system of record), attested, or estimated")
    ap.add_argument("--method", default=None, help="required with --provenance estimated")
    ap.add_argument("--ledger-dsn", required=True)
    ap.add_argument("--receiver-url", required=True)
    ap.add_argument("--replica-id", required=True)
    ap.add_argument("--ship-token", default=None,
                    help="falls back to SENTINEL_TWIN_SHIP_TOKEN")
    ap.add_argument("--dry-run", action="store_true",
                    help="print what would be recorded; record nothing")
    args = ap.parse_args(argv)
    if args.provenance == PROVENANCE_ESTIMATED and not (args.method or "").strip():
        ap.error("--method is required with --provenance estimated")
    if not args.ship_token:
        try:
            args.ship_token = ship_token_from_env()
        except RuntimeError as exc:
            ap.error(str(exc))
    if not args.ship_token:
        ap.error("--ship-token is required (or set SENTINEL_TWIN_SHIP_TOKEN)")

    here = os.path.dirname(os.path.abspath(__file__))
    cassette = CassetteLoader.production_mode(args.domain, os.path.join(here, "cassettes"))
    with open(args.results, newline="") as fh:
        rows = list(csv.DictReader(fh))
    ledger_conn = _psycopg2.connect(args.ledger_dsn)
    twin_client = httpx.Client(base_url=args.receiver_url, timeout=30.0,
                               headers={"Authorization": f"Bearer {args.ship_token}"})
    try:
        outcomes = plan(rows, ledger_conn, twin_client, args.replica_id,
                        cassette.classify_outcome, args.id_column)
        counts: Dict[str, int] = {}
        for o in outcomes:
            counts[o.status] = counts.get(o.status, 0) + 1
        summary: Dict[str, Any] = {
            "rows": len(outcomes), "counts": counts,
            "reported": [o.as_dict() for o in outcomes
                         if o.status not in (STATUS_RESOLVE, STATUS_ALREADY_RESOLVED,
                                             STATUS_NOT_RESOLVED_YET)]}
        if not args.dry_run:
            summary["recorded"] = len(record(twin_client, args.replica_id, outcomes,
                                             args.provenance, args.method))
        print(_json.dumps(summary, indent=2, default=str))
    finally:
        ledger_conn.close()
        twin_client.close()


if __name__ == "__main__":
    main()
