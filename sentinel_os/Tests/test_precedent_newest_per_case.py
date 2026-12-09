"""Step 82: the precedent casebook counts only the newest decision per
case: later decisions are not held to a replaced one. Step 90: a
correction itself is judged against the decision it replaces, which leaves
the pool only afterwards. The live lens, the replay and the witness agree.

Run: pytest Tests/test_precedent_newest_per_case.py -q
"""
from regulatory_cassettes import binding_precedent as bp
from sentinel_worker import _payload_to_episode
from Tests.test_binding_precedent_first_light import _chain, _decisions
from Tests.test_precedent_records_every_decision import _harness, roster  # noqa: F401
from Tests.test_worker_precedent_watch_only import REASON
from witness_checks import check_rows


def _decide(harness, eid, score, dti, ltv, outcome, replaces=None):
    payload = {"episode_id": eid,
               "requested": {"outcome": "approved", "amount": 300000.0},
               "actual": {"outcome": outcome, "amount": 300000.0},
               "outcome_reasons": [REASON],
               "attributes": {"credit_score": score, "dti_ratio": dti, "ltv_ratio": ltv}}
    episode, count = _payload_to_episode(harness.cassette, payload)
    extra = {} if replaces is None else {"replaces_hash": replaces}
    return harness.process(episode, count, **extra)


def _entry(row, identity):
    return row["decision_output"]["live_lenses"][identity]


def test_a_correction_is_judged_against_the_decision_it_replaces(test_ledger, roster):  # noqa: F811
    harness, spec = _harness(test_ledger, roster)
    try:
        _decide(harness, "N-1", 700, 0.40, 0.85, "approved")
        [original] = _decisions(_chain())
        identity = next(iter(original["decision_output"]["live_lenses"]))
        assert _entry(original, identity)["status"] == bp.STATUS_CONSISTENT

        # the same case, corrected to a denial: a break against the approval
        # it replaces (step 90), which a reviewer would have to sign off
        _decide(harness, "N-1", 700, 0.40, 0.85, "denied", replaces=original["current_hash"])
        _, corrected = _decisions(_chain())
        assert corrected["replaces_hash"] == original["current_hash"]
        entry = _entry(corrected, identity)
        assert entry["status"] == bp.STATUS_BREAK_UNEXPLAINED
        assert original["current_hash"] in entry["against"]
        assert entry["pool_size"] == 1

        # a stronger applicant denied later is not held to the replaced approval
        _decide(harness, "N-2", 720, 0.35, 0.80, "denied")
        later = _entry(_decisions(_chain())[-1], identity)
        assert original["current_hash"] not in later["against"]
        assert later["pool_size"] == 1                          # the correction only

        rows = _chain()
        assert bp.recheck_rows(rows, identity, spec["profile"])["ok"] is True
        result = check_rows(rows, [spec])
        assert result["ok"], result["reasons"]
        assert [p["hash"] for p in bp.precedents_from_rows(rows, identity)] == [
            corrected["current_hash"], _decisions(rows)[-1]["current_hash"]]
    finally:
        harness.shutdown()


def test_the_replay_notices_a_correction_taken_out(test_ledger, roster):  # noqa: F811
    harness, spec = _harness(test_ledger, roster)
    try:
        _decide(harness, "N-3", 700, 0.40, 0.85, "approved")
        [original] = _decisions(_chain())
        identity = next(iter(original["decision_output"]["live_lenses"]))
        _decide(harness, "N-3", 700, 0.40, 0.85, "denied", replaces=original["current_hash"])
        _decide(harness, "N-4", 720, 0.35, 0.80, "denied")
        rows = _chain()
        # without the correction, the later denial owed the replaced approval
        # (taking out the original instead changes nothing later rows owed:
        # verify_chain's hash links are what find that)
        gone = _decisions(rows)[1]
        kept = [r for r in rows if r["current_hash"] != gone["current_hash"]]
        assert bp.recheck_rows(rows, identity, spec["profile"])["ok"] is True
        assert bp.recheck_rows(kept, identity, spec["profile"])["ok"] is False
    finally:
        harness.shutdown()
