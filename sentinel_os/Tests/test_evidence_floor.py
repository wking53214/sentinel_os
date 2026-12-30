"""
Evidence floor: once a node's decisions arrive with what was observed, a
decision without it is named.

A decision's observed events are their own hashed rows, chained after the
decision and carrying its episode_id. The rule (governance/evidence_floor.py)
reads only those rows. Like the lens floor it is a report until a named
floor_policy row for the "evidence" floor says it is enforced.

Run: pytest Tests/test_evidence_floor.py -q
"""
from cassettes.mortgage_cassette import MortgageCassette
from episode import outcome_mismatches
from event_v1 import assemble_episode, make_event
from governance import floor_policy as fp
from governance.evidence_floor import UNEVIDENCED, evidence_floor_findings
from governance.lens_floor import lens_floor_findings
from governance_harness import GovernanceHarness
from Tests.test_floor_policy import (OFFICER, PG_CONFIG, StubDecider,  # noqa: F401  (marked_ledger: fixture)
                                     marked_ledger, marker)


def decision(row_id, episode, node="mortgage"):
    return {"id": row_id, "record_kind": "governance_decision", "node": node,
            "authorized_by": None, "input_data": {"episode_id": episode}}


def event(row_id, episode):
    return {"id": row_id, "record_kind": "observed_event", "node": episode,
            "authorized_by": None, "input_data": {"episode_id": episode, "kind": "x"}}


def found(rows):
    return [(row_id, since) for row_id, _, since in evidence_floor_findings(rows)]


# --- the rule ----------------------------------------------------------------

def test_a_node_that_never_brought_evidence_owes_none():
    assert found([decision(1, "A"), decision(2, "B")]) == []


def test_after_one_evidenced_decision_a_bare_one_is_named():
    rows = [decision(1, "A"), event(2, "A"), decision(3, "B"), decision(4, "C"), event(5, "C")]
    [(row_id, detail, since)] = evidence_floor_findings(rows)
    assert (row_id, since) == (3, None)
    assert "no observed events" in detail and "since entry 1" in detail


def test_a_bare_decision_before_the_first_evidenced_one_is_not_named():
    assert found([decision(1, "A"), decision(2, "B"), event(3, "B"), decision(4, "C")]) == [(4, None)]


def test_another_episodes_event_is_not_this_decisions_evidence():
    rows = [decision(1, "A"), event(2, "A"), decision(3, "B"), event(4, "A")]
    assert found(rows) == [(3, None)]
    # and a decision whose input names no episode cannot be matched at all
    assert found([decision(1, "A"), event(2, "A"), decision(3, None), event(4, None)]) == [(3, None)]


def test_the_floor_is_per_node():
    rows = [decision(1, "A", "mortgage"), event(2, "A"), decision(3, "B", "banking")]
    assert found(rows) == []


def test_only_a_named_evidence_marker_enforces_and_a_named_release_turns_it_back():
    rows = [decision(1, "A"), event(2, "A"), decision(3, "B"),
            marker(4, fp.LEVEL_ENFORCED, floor=fp.EVIDENCE_FLOOR), decision(5, "C"),
            marker(6, fp.LEVEL_REPORT, floor=fp.EVIDENCE_FLOOR), decision(7, "D")]
    assert found(rows) == [(3, None), (5, 4), (7, None)]
    unnamed = [decision(1, "A"), event(2, "A"),
               marker(3, fp.LEVEL_ENFORCED, floor=fp.EVIDENCE_FLOOR, who=" "), decision(4, "B")]
    assert found(unnamed) == [(4, None)]


def test_each_floor_answers_only_to_its_own_marker():
    rows = [decision(1, "A"), event(2, "A"), marker(3, fp.LEVEL_ENFORCED), decision(4, "B")]
    assert found(rows) == [(4, None)]                       # a lens marker enforces nothing here
    screened = {"id": 1, "record_kind": "governance_decision", "node": "mortgage",
                "cassette_version": "c", "authorized_by": None,
                "output": {"live_lenses": {"regulatory:l:1": None}}}
    bare = dict(screened, id=3, output={"approved": True})
    lens_rows = [screened, marker(2, fp.LEVEL_ENFORCED, floor=fp.EVIDENCE_FLOOR), bare]
    assert [(i, since) for i, _, since in lens_floor_findings(lens_rows)] == [(3, None)]
    assert fp.EVIDENCE_FLOOR in fp.KNOWN_FLOORS


# --- on the real ledger ------------------------------------------------------

REASON = "reduced based on updated appraisal value on file"


def _decide(harness, episode_id, with_events):
    events = [make_event(event_id=f"{episode_id}:decision", episode_id=episode_id,
                         domain="mortgage", kind="decision_observed", occurred_at=1000.0,
                         observed_at=1001.0, source="loan_system", provenance="verified",
                         fields={"amount": 250000.0})]
    episode = assemble_episode(episode_id, "mortgage", {"amount": 300000.0}, events,
                               outcome_reasons=(REASON,)).episode
    result = harness.process(episode, len(outcome_mismatches(episode)),
                             observed_events=events if with_events else None)
    assert result["decision_recorded"] is True
    return harness.ledger.get_decisions(limit=1)[0]["id"]


def test_the_chain_reports_then_enforces_a_decision_without_its_evidence(marked_ledger):  # noqa: F811
    harness = GovernanceHarness(PG_CONFIG, MortgageCassette())
    harness.decider = StubDecider()
    _decide(harness, "EV-1", with_events=False)             # before any evidence: owes none
    first = _decide(harness, "EV-2", with_events=True)
    bare = _decide(harness, "EV-3", with_events=False)

    before = harness.ledger.verify_chain(mode="audit")
    assert before["ok"] is True and before["unscreened"] == []
    [reported] = before["unevidenced"]
    assert reported.startswith(f"Entry {bare}: {UNEVIDENCED} (")
    assert reported.endswith(f"since entry {first})")

    made = harness.ledger.record_floor_policy(fp.EVIDENCE_FLOOR, fp.LEVEL_ENFORCED, OFFICER)
    assert made["status"] == "created"
    assert harness.ledger.floor_enforced_since(fp.LENS_FLOOR) is None
    marker_id = harness.ledger.floor_enforced_since(fp.EVIDENCE_FLOOR)
    assert harness.ledger.verify_chain(mode="audit")["ok"] is True     # nothing after it yet

    after_marker = _decide(harness, "EV-4", with_events=False)
    _decide(harness, "EV-5", with_events=True)
    after = harness.ledger.verify_chain(mode="audit")
    assert after["ok"] is False and after["unevidenced"] == before["unevidenced"]
    assert after["violations"] == [
        f"Entry {after_marker}: {UNEVIDENCED} (decision for node 'mortgage' was written "
        f"with no observed events; this node's decisions have carried them since entry "
        f"{first}; the evidence floor has been enforced since entry {marker_id})"]

    released = harness.ledger.record_floor_policy(fp.EVIDENCE_FLOOR, fp.LEVEL_REPORT, OFFICER)
    assert released["status"] == "created"
    _decide(harness, "EV-6", with_events=False)
    final = harness.ledger.verify_chain(mode="audit")
    assert len(final["violations"]) == 1 and len(final["unevidenced"]) == 2
    harness.shutdown()


def test_an_empty_ledger_reports_every_floor_key():
    """verify_chain returns early when the table holds no rows. That report
    carries the same floor keys as any other, so a caller reading
    result["unevidenced"] or result["downgraded"] on a fresh ledger gets an
    empty list, not a KeyError. No database: the pool hands back no rows."""
    from governance.ledger_postgres import PostgreSQLLedger

    class _Cursor:
        def execute(self, *args, **kwargs):
            pass

        def fetchall(self):
            return []

    class _Conn:
        def cursor(self):
            return _Cursor()

    class _Pool:
        def getconn(self):
            return _Conn()

        def putconn(self, conn):
            pass

    ledger = PostgreSQLLedger.__new__(PostgreSQLLedger)
    ledger.pool = _Pool()
    ledger._append_only_problems = lambda cursor: []  # no database to read the locks from
    report = ledger.verify_chain(mode="audit")
    assert report["ok"] is True and report["entries"] == 0
    assert {key: report[key] for key in ("unscreened", "unevidenced", "downgraded")} == {
        "unscreened": [], "unevidenced": [], "downgraded": []}
