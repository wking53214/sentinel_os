"""witness_checks: the replay and the three floors, over rows a witness has
opened. No database: the rows are the chain-sealed Record the replay attack
tests use, and plain floor rows shaped as the ledger ships them.

Run: pytest Tests/test_witness_checks.py -q
"""
import copy

from governance import floor_policy as fp
from regulatory_cassettes import binding_precedent as bp
from Tests.test_floor_policy import marker
from Tests.test_precedent_replay_attacks import MIDDLE, PROFILE, STRONG, Record, _seal
from witness_checks import check_rows, floor_findings


def _record():
    record = Record()
    record.decide(MIDDLE, "approve")
    record.decide(STRONG, "deny")           # an unexplained break, recorded honestly
    return record


def test_an_honest_record_passes_and_its_replay_is_run():
    record = _record()
    result = check_rows(record.rows, [record.spec])
    assert result["ok"] is True and result["reasons"] == []
    [held] = result["lenses"]
    assert held["identity"] == record.identity and held["replay"]["ok"] is True
    assert held["replay"]["checked"] == 2


def test_a_rewritten_entry_fails_the_replay():
    record = _record()
    rows = copy.deepcopy(record.rows)
    record.entry(rows, -1)["status"] = bp.STATUS_CONSISTENT
    result = check_rows(_seal(rows), [record.spec])
    assert result["ok"] is False and result["reasons"][0].startswith("replay ")


def test_a_lens_not_yet_inserted_is_listed_and_fails_nothing():
    record = _record()
    later = dict(record.spec, version="2.0")
    result = check_rows(record.rows, [later])
    assert result["ok"] is True
    [held] = result["lenses"]
    assert held["sealed"]["inserted"] is False and held["replay"] is None


def test_a_lens_inserted_with_another_content_hash_fails():
    record = _record()
    other = dict(record.spec, profile=dict(PROFILE, pool_limit=999))
    result = check_rows(record.rows, [other])
    assert result["ok"] is False and "not the hash of the lens in hand" in result["reasons"][0]


def test_a_lens_in_hand_missing_a_part_fails():
    record = _record()
    spec = {k: v for k, v in record.spec.items() if k != "authority"}
    assert "missing ['authority']" in check_rows(record.rows, [spec])["reasons"][0]


def test_a_row_with_no_kind_carrying_a_decision_output_fails():
    record = _record()
    rows = copy.deepcopy(record.rows)
    del rows[-1]["record_kind"]
    result = check_rows(_seal(rows), [record.spec])
    assert result["ok"] is False and "names no record_kind" in result["reasons"][0]


def _decision(row_id, node="mortgage", mode=None, episode=None):
    output = {"approved": True}
    if mode is not None:
        output["reasoning_integrity"] = {"status": "pass", "terminal_gate": None,
                                         "gates": [], "mode": mode}
    return {"id": row_id, "record_kind": "governance_decision", "node": node,
            "authorized_by": None, "decision_output": output,
            "input_data": {"episode_id": episode or f"ep{row_id}"}}


def _event(row_id, episode):
    return {"id": row_id, "record_kind": "observed_event", "node": episode,
            "authorized_by": None, "input_data": {"episode_id": episode, "kind": "x"}}


def test_every_floor_is_reported_before_a_marker_and_fails_nothing():
    rows = [_decision(1, mode="strict", episode="e1"), _event(2, "e1"),
            _decision(3, mode="terminal")]
    result = check_rows(rows)
    assert result["ok"] is True
    assert [r[0] for r in result["floors"]["strictness"]["reported"]] == [3]
    assert [r[0] for r in result["floors"]["evidence"]["reported"]] == [3]


def test_an_enforced_strictness_floor_fails():
    rows = [marker(1, fp.LEVEL_ENFORCED, floor=fp.STRICTNESS_FLOOR),
            _decision(2, mode="strict"), _decision(3, mode="terminal")]
    result = check_rows(rows)
    assert result["ok"] is False
    assert result["reasons"] == [result["reasons"][0]]
    assert result["reasons"][0].startswith("strictness floor: entry 3 ")
    assert result["floors"]["strictness"]["enforced"][0][2] == 1


def test_an_enforced_evidence_floor_fails():
    rows = [marker(1, fp.LEVEL_ENFORCED, floor=fp.EVIDENCE_FLOOR),
            _decision(2, episode="e2"), _event(3, "e2"), _decision(4)]
    result = check_rows(rows)
    assert result["ok"] is False and result["reasons"][0].startswith("evidence floor: entry 4 ")


def test_an_enforced_lens_floor_fails():
    record = _record()
    rows = copy.deepcopy(record.rows)
    rows.insert(1, dict(marker(0, fp.LEVEL_ENFORCED), previous_hash=None))
    rows.append(_decision(len(rows) + 1))
    for number, row in enumerate(rows, 1):
        row["id"] = number
    result = floor_findings(rows)
    assert [r[0] for r in result["lens"]["enforced"]] == [len(rows)]
    assert check_rows(rows)["reasons"][0].startswith("lens floor: ")
