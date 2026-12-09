"""Step 74: loan_results.py closes loan outcome obligations from a results
file, and reports every row it cannot place instead of guessing.

Run: pytest Tests/test_loan_results.py -q
"""
import os
import uuid

import pytest
from fastapi.testclient import TestClient

import loan_results as lr
import twin_custody as _tc
from cassettes.mortgage_cassette import MortgageCassette
from governance.ledger_postgres import GovernanceDecisionRecord

CLASSIFY = MortgageCassette().classify_outcome
PAID = {"loan_number": "L-1", "resolution_type": "paid_in_full", "resolution_date": "2024-05-27",
        "outstanding_balance_at_resolution": "280700.0", "recovery_amount": ""}


def _row(**change):
    return dict(PAID, **change)


def _result(**change):
    [item] = lr.read_results([_row(**change)])
    return item


# ---------------------------------------------------------------- pure --

def test_a_row_is_read_into_the_shape_the_cassette_classifies():
    item = _result()
    assert item.loan_id == "L-1" and item.line == 2
    assert item.resolved_value == {"resolution_type": "paid_in_full", "resolution_date": "2024-05-27",
                                   "outstanding_balance_at_resolution": 280700.0}
    assert item.resolved_at == 1716768000.0                       # 2024-05-27T00:00Z


@pytest.mark.parametrize("change, status", [
    ({"loan_number": ""}, lr.STATUS_UNREADABLE),
    ({"resolution_date": "27/05/2024"}, lr.STATUS_UNREADABLE),
    ({"outstanding_balance_at_resolution": "lots"}, lr.STATUS_UNREADABLE),
])
def test_an_unreadable_row_is_reported(change, status):
    [item] = lr.read_results([_row(**change)])
    assert isinstance(item, lr.ResultOutcome) and item.status == status


@pytest.mark.parametrize("change, status", [
    ({"resolution_type": ""}, lr.STATUS_NOT_RESOLVED_YET),
    ({"resolution_type": "modified"}, lr.STATUS_UNRECOGNISED),
    ({"resolution_type": "forbearance"}, lr.STATUS_UNRECOGNISED),
    ({"resolution_date": ""}, lr.STATUS_UNREADABLE),
])
def test_rows_that_are_not_a_recognised_resolution_write_nothing(change, status):
    assert lr.classify(_result(**change), CLASSIFY).status == status


def test_a_recognised_resolution_passes_classification():
    assert lr.classify(_result(), CLASSIFY) is None


DECISION = {"current_hash": "h1", "outcome_obligation": "loan_performance@3y", "supersedes_hash": None}
OPEN = {"obligation_id": "h1:loan_performance", "state": "OPEN", "opened_at": 1.6e9}


def test_an_open_obligation_is_resolved_with_the_cassettes_verdict():
    o = lr.decide(_result(), [DECISION], {OPEN["obligation_id"]: OPEN}, CLASSIFY)
    assert o.status == lr.STATUS_RESOLVE and o.favorable is True
    assert o.obligation_id == "h1:loan_performance"
    closure = lr.decide(_result(resolution_type="involuntary_closure"), [DECISION],
                        {OPEN["obligation_id"]: OPEN}, CLASSIFY)
    assert closure.status == lr.STATUS_RESOLVE and closure.favorable is False


@pytest.mark.parametrize("decisions, obligations, status", [
    ([], {}, lr.STATUS_UNKNOWN_LOAN),
    ([dict(DECISION, outcome_obligation=None)], {}, lr.STATUS_NO_OBLIGATION),
    ([dict(DECISION, outcome_obligation="nonsense")], {}, lr.STATUS_NO_OBLIGATION),
    ([DECISION], {}, lr.STATUS_NOT_DERIVED),
    ([DECISION, dict(DECISION, current_hash="h2")], {}, lr.STATUS_AMBIGUOUS),
    ([DECISION], {OPEN["obligation_id"]: dict(OPEN, state="ABANDONED")}, lr.STATUS_CONFLICT),
    ([DECISION], {OPEN["obligation_id"]: dict(OPEN, opened_at=1.8e9)}, lr.STATUS_CONFLICT),
])
def test_a_loan_that_cannot_be_placed_is_reported_not_guessed(decisions, obligations, status):
    assert lr.decide(_result(), decisions, obligations, CLASSIFY).status == status


def test_a_superseded_decision_is_not_live():
    newer = dict(DECISION, current_hash="h2", supersedes_hash="h1")
    held = {"h2:loan_performance": dict(OPEN, obligation_id="h2:loan_performance")}
    o = lr.decide(_result(), [DECISION, newer], held, CLASSIFY)
    assert o.status == lr.STATUS_RESOLVE and o.obligation_id == "h2:loan_performance"


def test_the_same_result_again_is_already_resolved_another_is_a_conflict():
    first = lr.decide(_result(), [DECISION], {OPEN["obligation_id"]: OPEN}, CLASSIFY)
    resolved = dict(OPEN, state="RESOLVED", resolved_value=first.resolved_value,
                    favorable=True, resolved_at=first.resolved_at)
    again = lr.decide(_result(), [DECISION], {OPEN["obligation_id"]: resolved}, CLASSIFY)
    assert again.status == lr.STATUS_ALREADY_RESOLVED
    other = lr.decide(_result(resolution_type="involuntary_closure"), [DECISION],
                      {OPEN["obligation_id"]: resolved}, CLASSIFY)
    assert other.status == lr.STATUS_CONFLICT


def test_record_refuses_a_provenance_outside_the_stamps_or_an_unnamed_estimate():
    with pytest.raises(ValueError):
        lr.record(None, "r", [], "trust_me")
    with pytest.raises(ValueError):
        lr.record(None, "r", [], "estimated")


def test_the_cli_requires_a_method_for_an_estimate():
    with pytest.raises(SystemExit):
        lr.main(["--results", "x.csv", "--provenance", "estimated", "--ledger-dsn", "d",
                 "--receiver-url", "http://x", "--replica-id", "r", "--ship-token", "t"])


# ------------------------------------------- real ledger and real twin --

DSN = "host=localhost dbname=iceberg user=iceberg password=iceberg"


@pytest.fixture
def twin():
    from twin_receiver import build_app
    rid = f"loanresults-{uuid.uuid4().hex[:10]}"
    priv, pub = _tc.generate_signing_keypair()
    client = TestClient(build_app(DSN, site="test", pinned_customer_keys={rid: pub}))
    resp = client.post(f"/replica/{rid}/register", headers={
        "Authorization": "Bearer " + os.environ["TWIN_RECEIVER_REGISTRATION_SECRET"]},
        json=_tc.make_registration(rid, priv, pub))
    assert resp.status_code == 200, resp.text
    client.replica_id = rid
    client.headers.update({"Authorization": "Bearer tok"})
    return client


_ENVELOPE = {"v": 1, "alg": "x25519-aesgcm", "recipient_fp": "fp",
             "epk": "AQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQEBAQE=",
             "nonce": "AgICAgICAgICAgIC",
             "ct": "AwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwMDAwM="}


def _decide_and_ship(test_ledger, twin, loan_ids):
    """Record one decision per loan on the primary and ship each to the twin,
    which derives its open obligation."""
    for primary_id, loan_id in enumerate(loan_ids, start=1):
        test_ledger.append_decision(GovernanceDecisionRecord(
            action_type="governance_decision", node="mortgage",
            cassette_version="mortgage:mortgage-v1:1.0.3",
            input_data={"episode_id": loan_id, "issue_count": 0, "governance_trigger": 1},
            policy_parameters={"governance_trigger": 1}, reasoning="stub", output={"approved": True},
            outcome_obligation="loan_performance@3y"))
        current = test_ledger.get_entries(limit=1)[0]["current_hash"]
        twin.post(f"/replica/{twin.replica_id}/entries", json={
            "primary_id": primary_id, "previous_hash": "genesis" if primary_id == 1 else "x",
            "current_hash": current, "envelope": _ENVELOPE,
            "outcome_obligation": "loan_performance@3y", "decided_at": 1_600_000_000.0,
            "domain": "mortgage"})
    twin.post(f"/replica/{twin.replica_id}/obligations/derive")


def test_end_to_end_a_results_file_closes_obligations_once(test_ledger, twin):
    _decide_and_ship(test_ledger, twin, ["L-1", "L-2", "L-3"])
    rows = [_row(),
            _row(loan_number="L-2", resolution_type="involuntary_closure",
                 recovery_amount="150000.0", involuntary_closure_mechanism="short_sale"),
            _row(loan_number="L-3", resolution_type=""),
            _row(loan_number="NOPE")]
    conn = test_ledger.pool.getconn()
    try:
        outcomes = lr.plan(rows, conn, twin, twin.replica_id, CLASSIFY)
        assert [o.status for o in outcomes] == [lr.STATUS_RESOLVE, lr.STATUS_RESOLVE,
                                                lr.STATUS_NOT_RESOLVED_YET, lr.STATUS_UNKNOWN_LOAN]
        assert len(lr.record(twin, twin.replica_id, outcomes, "verified")) == 2

        held = lr.fetch_obligations(twin, twin.replica_id)
        states = {o["decision_hash"]: o for o in held.values()}
        resolved = [o for o in states.values() if o["state"] == "RESOLVED"]
        assert sorted(o["favorable"] for o in resolved) == [False, True]
        assert {o["resolution_provenance"] for o in resolved} == {"verified"}

        again = lr.plan(rows, conn, twin, twin.replica_id, CLASSIFY)          # a re-run
        assert [o.status for o in again][:2] == [lr.STATUS_ALREADY_RESOLVED] * 2
        assert lr.record(twin, twin.replica_id, again, "verified") == []

        changed = lr.plan([_row(resolution_type="involuntary_closure")], conn, twin,
                          twin.replica_id, CLASSIFY)
        assert changed[0].status == lr.STATUS_CONFLICT
    finally:
        test_ledger.pool.putconn(conn)


def test_a_loan_on_two_rows_is_reported_not_resolved_twice(test_ledger, twin):
    _decide_and_ship(test_ledger, twin, ["L-1"])
    conn = test_ledger.pool.getconn()
    try:
        outcomes = lr.plan([_row(), _row(resolution_type="involuntary_closure")], conn, twin,
                           twin.replica_id, CLASSIFY)
        assert [o.status for o in outcomes] == [lr.STATUS_UNREADABLE] * 2
    finally:
        test_ledger.pool.putconn(conn)


def test_step_83_a_replaced_decision_is_not_live():
    newer = dict(DECISION, current_hash="h2", replaces_hash="h1")
    held = {"h2:loan_performance": dict(OPEN, obligation_id="h2:loan_performance")}
    o = lr.decide(_result(), [dict(DECISION, replaces_hash=None), newer], held, CLASSIFY)
    assert o.status == lr.STATUS_RESOLVE and o.obligation_id == "h2:loan_performance"


def test_step_83_a_corrected_loan_resolves_against_its_correction(test_ledger):
    test_ledger.append_decision(GovernanceDecisionRecord(
        action_type="governance_decision", node="mortgage",
        cassette_version="mortgage:mortgage-v1:1.0.3",
        input_data={"episode_id": "L-9", "issue_count": 0, "governance_trigger": 1},
        policy_parameters={"governance_trigger": 1}, reasoning="stub", output={"approved": True},
        outcome_obligation="loan_performance@3y"))
    first = test_ledger.get_entries(limit=1)[0]["current_hash"]
    test_ledger.append_decision(GovernanceDecisionRecord(
        action_type="governance_decision", node="mortgage",
        cassette_version="mortgage:mortgage-v1:1.0.3",
        input_data={"episode_id": "L-9", "issue_count": 0, "governance_trigger": 1},
        policy_parameters={"governance_trigger": 1}, reasoning="stub", output={"approved": True},
        outcome_obligation="loan_performance@3y", replaces_hash=first))
    second = test_ledger.get_entries(limit=1)[0]["current_hash"]
    conn = test_ledger.pool.getconn()
    try:
        [one, two] = lr.fetch_decisions(conn, ["L-9"])["L-9"]
    finally:
        test_ledger.pool.putconn(conn)
    assert one["replaces_hash"] is None and two["replaces_hash"] == first
    held = {f"{second}:loan_performance": dict(OPEN, obligation_id=f"{second}:loan_performance")}
    o = lr.decide(_result(loan_number="L-9"), [one, two], held, CLASSIFY)
    assert o.status == lr.STATUS_RESOLVE and o.obligation_id == f"{second}:loan_performance"


def test_step_94_a_result_recorded_before_a_correction_is_not_recorded_again():
    first = lr.decide(_result(), [DECISION], {OPEN["obligation_id"]: OPEN}, CLASSIFY)
    resolved = dict(OPEN, state="RESOLVED", resolved_value=first.resolved_value,
                    favorable=True, resolved_at=first.resolved_at)
    newer = dict(DECISION, current_hash="h2", replaces_hash="h1")
    held = {OPEN["obligation_id"]: resolved,
            "h2:loan_performance": dict(OPEN, obligation_id="h2:loan_performance")}
    again = lr.decide(_result(), [dict(DECISION, replaces_hash=None), newer], held, CLASSIFY)
    assert again.status == lr.STATUS_ALREADY_RESOLVED
    assert again.obligation_id == "h1:loan_performance"
    other = lr.decide(_result(resolution_type="involuntary_closure"),
                      [dict(DECISION, replaces_hash=None), newer], held, CLASSIFY)
    assert other.status == lr.STATUS_CONFLICT
    assert other.obligation_id == "h1:loan_performance"
