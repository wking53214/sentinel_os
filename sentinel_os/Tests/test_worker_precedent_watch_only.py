"""Step 50: the worker inserts the mortgage precedent lens watch-only.

On a real ledger, through the worker's own payload parser and deck builder:
the lens is inserted live (so its entry is sealed with each recorded
decision and the casebook grows), every finding it raises is a flag, and no
decision is blocked. The rulebook is the placeholder one.

Run: pytest Tests/test_worker_precedent_watch_only.py -q
"""
import os

import pytest

import precedent_rulebook as pr
from cassettes.mortgage_cassette import MortgageCassette
from governance_harness import GovernanceHarness
from regulatory_cassettes import binding_precedent as bp
from sentinel_worker import (_payload_to_episode, _precedent_spec_from_env,
                             _regulatory_deck_from_env)

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RULEBOOK = os.path.join(HERE, "rulebooks", "mortgage_precedent.placeholder.json")
PG_CONFIG = {"postgres_host": "localhost", "postgres_port": 5432, "postgres_db": "iceberg",
             "postgres_user": "iceberg", "postgres_password": "iceberg",
             "claude_api_key": None}
REASON = "credit score, debt to income and loan to value against the published bands"


class StubDecider:
    def safety_check(self, action, details):
        return {"safe": True, "reasoning": "stub", "model_identity": "stub", "cost": None}


@pytest.fixture
def roster(tmp_path):
    path = str(tmp_path / "roster.json")
    for i in (1, 2):
        pr.keygen(f"placeholder_reviewer_{i}", path, str(tmp_path / f"r{i}.key"))
    return path


@pytest.fixture
def worker(test_ledger, roster):
    """A harness built the way main() builds it, Reg B left out."""
    cassette = MortgageCassette()
    harness = GovernanceHarness(PG_CONFIG, cassette)
    harness.decider = StubDecider()
    spec = pr.load_spec(RULEBOOK, roster)
    harness.regulatory_deck = _regulatory_deck_from_env(
        harness.ledger, None, "mortgage", precedent_spec=spec)
    yield harness, cassette, bp.BindingPrecedentLens(
        name=spec["name"], version=spec["version"], profile=spec["profile"],
        precedent_source=lambda limit: [], regulation="", authority="").identity
    harness.shutdown()


def _submit(worker, eid, score, dti, ltv, outcome, granted=300000.0):
    harness, cassette, _ = worker
    payload = {"episode_id": eid,
               "requested": {"outcome": "approved", "amount": 300000.0},
               "actual": {"outcome": outcome, "amount": granted},
               "outcome_reasons": [REASON],
               "attributes": {"credit_score": score, "dti_ratio": dti, "ltv_ratio": ltv}}
    episode, issue_count = _payload_to_episode(cassette, payload)
    return harness.process(episode, issue_count)


def _entries(worker):
    harness, _, identity = worker
    rows = list(reversed(harness.ledger.get_decisions(limit=100)))
    return [bp.entry_of_row(row, identity) for row in rows]


def _precedent_findings(result):
    return [f for f in result["regulatory_findings"] if f["check"] == bp.CHECK_NAME]


def test_the_lens_is_inserted_live_alone_when_reg_b_is_off(worker):
    harness, _, identity = worker
    [active] = harness.regulatory_deck.active()
    assert active["identity"] == identity and active["mode"] == "live"


def test_a_recorded_denial_becomes_precedent_a_later_case_is_held_to(worker):
    denied = _submit(worker, "W-1", 600, 0.48, 0.99, "denied")
    assert denied["decision_recorded"] and _precedent_findings(denied) == []
    [entry] = _entries(worker)
    assert entry["status"] == bp.STATUS_CONSISTENT and entry["binding"] is True
    # A full approval no stronger than the recorded denial: governed or not,
    # it is screened, and the finding cites the recorded case, not only the baseline.
    approved = _submit(worker, "W-2", 590, 0.49, 0.99, "approved")
    [finding] = _precedent_findings(approved)
    assert finding["classification"] == "precedent_exception_unexplained"
    assert finding["action"] == "flag" and not approved["governance_blocked"]
    assert len([c for c in finding["evidence"]["against"] if c != bp.BASELINE_UNMET]) == 1


def test_a_break_and_a_cut_approval_are_flagged_recorded_and_never_blocked(worker):
    for eid, outcome, granted in (("W-3", "denied", 0.0), ("W-4", "approved", 200000.0)):
        result = _submit(worker, eid, 760, 0.30, 0.70, outcome, granted)
        [finding] = _precedent_findings(result)
        assert finding["classification"] == "precedent_break_unexplained"
        assert finding["action"] == "flag"
        assert result["decision_recorded"] and not result["governance_blocked"]
    assert [e["status"] for e in _entries(worker)] == [bp.STATUS_BREAK_UNEXPLAINED] * 2


def test_a_factor_sent_as_text_is_flagged_not_comparable(worker):
    result = _submit(worker, "W-5", "760", 0.30, 0.70, "denied")
    [finding] = _precedent_findings(result)
    assert finding["evidence"]["not_comparable_because"] == "missing_factor:credit_score"
    assert finding["action"] == "flag"


def test_both_lenses_go_in_together(test_ledger, roster):
    deck = _regulatory_deck_from_env(test_ledger, "cfpb_reg_b", "mortgage",
                                     precedent_spec=pr.load_spec(RULEBOOK, roster))
    assert sorted(a["mode"] for a in deck.active()) == ["live", "live"]
    assert len(deck.active()) == 2


def test_the_env_switch_is_off_by_default_and_refuses_half_a_config(monkeypatch, roster):
    monkeypatch.delenv("SENTINEL_PRECEDENT_RULEBOOK", raising=False)
    monkeypatch.delenv("SENTINEL_PRECEDENT_ROSTER", raising=False)
    assert _precedent_spec_from_env() is None
    monkeypatch.setenv("SENTINEL_PRECEDENT_RULEBOOK", RULEBOOK)
    with pytest.raises(pr.RulebookError, match="set together"):
        _precedent_spec_from_env()
    monkeypatch.setenv("SENTINEL_PRECEDENT_ROSTER", roster)
    assert _precedent_spec_from_env() == pr.load_spec(RULEBOOK, roster)
    monkeypatch.delenv("SENTINEL_PRECEDENT_RULEBOOK")
    with pytest.raises(pr.RulebookError, match="set together"):
        _precedent_spec_from_env()


@pytest.mark.parametrize("read", ["get_decisions", "revoked_reviewers"])
def test_a_check_that_fails_inside_the_lens_is_flagged_and_the_decision_recorded(
        worker, monkeypatch, read):
    """Retest 5, D1: a failing ledger read inside the lens used to escape
    and stop the decision being written."""
    harness, _, identity = worker
    _submit(worker, "W-0", 600, 0.48, 0.99, "denied")       # the index is built

    def broken(*args, **kwargs):
        raise RuntimeError("read failed")
    monkeypatch.setattr(harness.ledger, read, broken)
    result = _submit(worker, "W-6", 760, 0.30, 0.70, "denied")
    monkeypatch.undo()
    [finding] = _precedent_findings(result)
    assert finding["classification"] == pr.CHECK_FAILED and finding["action"] == "flag"
    assert finding["evidence"]["error"] == "RuntimeError"
    assert result["decision_recorded"] and not result["governance_blocked"]
    newest = harness.ledger.get_decisions(limit=1)[0]
    assert newest["output"][bp.OUTPUT_KEY] == {identity: None}


def test_the_watch_only_lens_has_the_plain_lens_content_hash(test_ledger, roster):
    from cassette_forensics import compute_cassette_hash
    from regulatory_cassette_interface import validate_regulatory_cassette
    from witness_checks import sealed_lens
    spec = pr.load_spec(RULEBOOK, roster)
    watch_only = pr.build_lens(spec, test_ledger)
    assert isinstance(watch_only, pr.WatchOnlyPrecedentLens)
    assert compute_cassette_hash(validate_regulatory_cassette(watch_only)) == \
        sealed_lens([], spec)["content_hash"]


@pytest.mark.parametrize("smuggled", [200000.0, "300000"])
def test_an_amount_among_the_attributes_cannot_hide_a_cut(worker, smuggled):
    """Retest 5, D2: attributes override requested in the decision's
    input fields, so an attribute "amount" used to stand in for the amount
    asked and turn a cut approval favourable (or not comparable)."""
    harness, cassette, _ = worker
    payload = {"episode_id": "W-8",
               "requested": {"outcome": "approved", "amount": 300000.0},
               "actual": {"outcome": "approved", "amount": 200000.0},
               "outcome_reasons": [REASON],
               "attributes": {"credit_score": 760, "dti_ratio": 0.30, "ltv_ratio": 0.70,
                              "amount": smuggled}}
    episode, issue_count = _payload_to_episode(cassette, payload)
    harness.process(episode, issue_count)
    [entry] = _entries(worker)
    assert entry["outcome"] == bp.OUTCOME_ADVERSE
