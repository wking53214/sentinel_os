"""Governed actions handed over by an action gate: judged, all recorded, and comparable with the gate's own log.

The cases in fixtures/action_cases_v1.json were built by observe-perceive's sender, so these tests fail when the two
repositories stop agreeing about the contract. Real Postgres, no mocks, except where a test names a stub.
"""
import copy
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import sentinel_worker
from cassette_loader import CassetteLoader
from cassettes.governed_action_cassette import GovernedActionCassette, expectation_problem
from cassettes.mortgage_cassette import MortgageCassette
from episode import explain_episode, judge_episode
from governance_harness import GovernanceHarness
from issue_count import count_issues
from sentinel_worker import GovernanceHarnessJobAdapter, _payload_to_episode, _regulatory_deck_from_env
from Tests.test_worker_precedent_watch_only import PG_CONFIG

HERE = Path(__file__).resolve().parent
CASES = {k: v for k, v in json.loads((HERE / "fixtures" / "action_cases_v1.json").read_text()).items() if k != "_about"}
TOOL = HERE.parents[1] / "tools" / "compare_action_log.py"
CASSETTE = GovernedActionCassette()


@pytest.fixture
def adapter(test_ledger):
    harness = GovernanceHarness(PG_CONFIG, CASSETTE)
    harness.regulatory_deck = _regulatory_deck_from_env(
        harness.ledger, CASSETTE.DEFAULT_REGULATORY_LENS, "governed_action")
    yield GovernanceHarnessJobAdapter(harness, require_events=True)
    harness.shutdown()


def _row(adapter, case):
    [row] = [d for d in adapter.harness.ledger.get_decisions(limit=50)
             if d["input_data"].get("episode_id") == case["episode_id"]]
    return row


# ---- judging ---------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("name,tier,factor", [
    ("matched", "excellent", "effect_matches_approval"),
    ("refused", "excellent", "effect_matches_approval"),
    ("claimed_no_effect", "poor", "approved_effect_missing"),
    ("used_twice", "failed", "effect_repeated"),
    ("wrong_target", "failed", "acted_on_something_else"),
    ("refused_but_happened", "failed", "effect_without_approval"),
    ("failed", "poor", "approved_effect_missing"),
])
def test_each_situation_is_judged_for_what_it_is(name, tier, factor):
    episode, issues = _payload_to_episode(CASSETTE, CASES[name])
    assert judge_episode(CASSETTE, episode).tier == tier
    assert factor in [f.get("factor") for f in explain_episode(CASSETTE, episode)]
    assert (issues == 0) is (tier == "excellent") and issues == count_issues(CASSETTE, episode)


@pytest.mark.parametrize("change", [
    {"effect": "maybe"}, {"effect": ["applied"]}, {"effect_count": 2}, {"effect_count": True}, {"report_agrees": False},
    {"acted_on": " "}, {"extra": 1}, None,
])
def test_an_expectation_that_cannot_be_checked_is_not_a_clean_match(change):
    requested = {} if change is None else {**CASES["matched"]["requested"], **change}
    assert expectation_problem(requested)
    episode, _ = _payload_to_episode(CASSETTE, {**CASES["matched"], "requested": requested, "outcome_reasons": ["a stated reason here"]})
    assert judge_episode(CASSETTE, episode).tier == "failed"


def test_it_loads_by_name_and_a_worker_picks_its_lens(monkeypatch):
    monkeypatch.setenv("SENTINEL_CASSETTE", "governed_action")
    monkeypatch.delenv("SENTINEL_REGULATORY_LENS", raising=False)
    cassette = sentinel_worker._cassette_from_env()
    assert isinstance(cassette, type(CassetteLoader().load_cassette("governed_action")))
    assert sentinel_worker._regulatory_lens_name(cassette) == "action_custody"


# ---- recording -------------------------------------------------------------------------------------------------------

def test_every_case_is_recorded_and_only_the_clean_ones_read_as_approved(adapter):
    for name, case in CASES.items():
        assert adapter.process_call(case)["error"] is None, name
        assert _row(adapter, case)["output"]["approved"] is (name in ("matched", "refused")), name
    assert adapter.harness.ledger.verify_chain()


def test_a_case_sent_twice_is_kept_once_and_a_changed_one_is_refused(adapter):
    case = CASES["matched"]
    adapter.process_call(case)
    assert adapter.process_call(case)["error"] == "duplicate_sid"
    changed = copy.deepcopy(case)
    changed["events"][0]["detail"]["status"] = "REJECTED"
    changed["events"][0]["fields"]["effect"] = "none"
    assert adapter.process_call(changed)["error"] == "episode_conflict"
    _row(adapter, case)                                                        # still exactly one


def _only_the_gates_word(case):
    case["events"] = [e for e in case["events"] if e["provenance"] != "verified"]
    case["events"][-1]["fields"].update(effect="applied", acted_on=case["requested"]["acted_on"])


def _no_expectation(case):
    case["requested"] = {}


@pytest.mark.parametrize("damage", [_only_the_gates_word, _no_expectation])
def test_a_case_that_proves_nothing_is_recorded_as_not_approved(adapter, damage):
    case = copy.deepcopy(CASES["matched"])
    damage(case)
    episode, issues = _payload_to_episode(CASSETTE, case)
    assert issues == 0                                                         # by comparison alone it looks clean
    assert adapter.process_call(case)["governance_blocked"] is True
    row = _row(adapter, case)
    assert row["output"]["approved"] is False and "action-custody" in row["reasoning"]


def test_without_the_lens_a_clean_case_would_be_dropped_so_the_worker_refuses_to_start(test_ledger):
    harness = GovernanceHarness(PG_CONFIG, CASSETTE)
    try:
        assert GovernanceHarnessJobAdapter(harness).process_call(CASES["matched"])["error"] is None
        assert harness.ledger.episode_decision_exists(CASES["matched"]["episode_id"]) is False
        reg_b = _regulatory_deck_from_env(harness.ledger, "cfpb_reg_b", "governed_action")
        for deck in (None, reg_b):
            with pytest.raises(RuntimeError, match="records every"):
                sentinel_worker._require_every_decision_recorded(CASSETTE, deck)
        ours = _regulatory_deck_from_env(harness.ledger, "action_custody", "governed_action")
        sentinel_worker._require_every_decision_recorded(CASSETTE, ours)
        sentinel_worker._require_every_decision_recorded(MortgageCassette(), None)     # others are unaffected
    finally:
        harness.shutdown()


def test_the_worker_entry_point_makes_that_check():
    assert "_require_every_decision_recorded(cassette, governance_harness.regulatory_deck)" in \
        Path(sentinel_worker.__file__).read_text()


# ---- comparing with the gate's own log -------------------------------------------------------------------------------

def _sha(value, **kw):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), **kw).encode()).hexdigest()


def _log(statuses):
    """A receipt log as observe-perceive writes one."""
    lines, previous = [], ""
    for n, status in enumerate(statuses):
        record = {"status": status, "n": n, "note": "caf\u00e9"}
        receipt = {"sequence": n, "record_hash": _sha(record, ensure_ascii=False), "previous": previous,
                   "written_at": f"2026-12-31T00:00:0{n}+00:00", "status": status}
        receipt["hash"] = previous = _sha({k: receipt[k] for k in ("previous", "record_hash", "written_at")})
        lines.append({"receipt": receipt, "record": record})
    return lines


def _export(log):
    rows = [{"id": n + 1, "record_kind": "observed_event", "input_data": {
        "domain": "governed_action", "kind": "decision_recorded",
        "detail": {"receipt": {"sequence": n, "receipt_hash": e["receipt"]["hash"]}}}} for n, e in enumerate(log)]
    return {"format": "sentinel_os.ledger_export.v1", "columns": [], "rows": rows}


def _compare(tmp_path, held, log):
    (tmp_path / "export.json").write_text(json.dumps(_export(held)))
    (tmp_path / "receipts.jsonl").write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in log))
    done = subprocess.run([sys.executable, str(TOOL), "--export", str(tmp_path / "export.json"),
                           "--receipts", str(tmp_path / "receipts.jsonl")], capture_output=True, text=True, env=dict(os.environ))
    return done.returncode, done.stdout.split()[0], done.stdout


def test_an_unchanged_log_is_consistent_and_what_is_not_held_yet_is_counted(tmp_path):
    log = _log(["A", "B", "C"])
    code, verdict, out = _compare(tmp_path, log[:2], log)
    assert (code, verdict) == (0, "CONSISTENT") and "not_in_custody_yet: 1" in out


@pytest.mark.parametrize("log,expected", [
    (_log(["A", "X", "C"]), "REWRITTEN"),                                       # rebuilt so that it verifies
    (_log(["A"]), "REMOVED"),
    ([], "REMOVED"),
])
def test_a_rebuilt_or_shortened_log_is_named(tmp_path, log, expected):
    code, verdict, _ = _compare(tmp_path, _log(["A", "B", "C"])[:2], log)
    assert (code, verdict) == (1, expected)


@pytest.mark.parametrize("where,key,value", [("record", "status", "X"), ("record", "note", "tea"), ("receipt", "status", "X"), ("receipt", "sequence", 7),
                                             ("receipt", "written_at", "later"), ("receipt", "previous", "0")])
def test_an_edited_line_is_unreadable_not_consistent(tmp_path, where, key, value):
    held = _log(["A", "B"])
    edited = copy.deepcopy(held)
    edited[1][where][key] = value
    assert _compare(tmp_path, held, edited)[:2] == (1, "UNREADABLE")


def test_an_empty_export_is_not_a_pass(tmp_path):
    assert _compare(tmp_path, [], _log(["A"]))[:2] == (1, "NOTHING_HELD")
