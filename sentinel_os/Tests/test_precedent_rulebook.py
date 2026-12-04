"""Step 49: the mortgage rulebook (placeholder values), its separate reviewer
roster, and the reviewer keygen command.

Run: pytest Tests/test_precedent_rulebook.py -q
"""
import copy
import json
import os
import stat

import pytest

import precedent_rulebook as pr
from episode import make_episode
from regulatory_cassette_interface import material_from_episode
from regulatory_cassettes import binding_precedent as bp
from witness_checks import sealed_lens

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RULEBOOK = os.path.join(HERE, "rulebooks", "mortgage_precedent.placeholder.json")


@pytest.fixture
def roster(tmp_path):
    path = str(tmp_path / "roster.json")
    for i in (1, 2):
        pr.keygen(f"placeholder_reviewer_{i}", path, str(tmp_path / f"r{i}.key"))
    return path


def _rulebook():
    with open(RULEBOOK, encoding="utf-8") as fh:
        return json.load(fh)


def _lens(spec, rows):
    return bp.BindingPrecedentLens(
        name=spec["name"], version=spec["version"], profile=spec["profile"],
        precedent_source=lambda limit: list(rows)[-limit:],
        regulation=spec["regulation"], authority=spec["authority"])


def _decision(score, dti, ltv, outcome, granted=300000.0, asked=300000.0, subject="app"):
    episode = make_episode(
        subject, "mortgage", requested={"outcome": "approved", "amount": asked},
        actual={"outcome": outcome, "amount": granted}, outcome_reasons=("reason on file",),
        attributes={"credit_score": score, "dti_ratio": dti, "ltv_ratio": ltv})
    return material_from_episode(episode)


def test_the_placeholder_rulebook_loads_with_a_roster_and_is_a_sealable_lens(roster):
    spec = pr.load_spec(RULEBOOK, roster)
    assert sorted(spec) == sorted(pr.LENS_KEYS)
    assert sorted(spec["profile"]["reviewers"]) == ["placeholder_reviewer_1",
                                                    "placeholder_reviewer_2"]
    assert bp.profile_violations(spec["profile"]) == []
    sealed = sealed_lens([], spec)
    assert sealed["content_hash"] and sealed["identity"] == \
        "regulatory:demo_lender/mortgage_precedent:0.1-placeholder"
    assert pr.placeholder_note(RULEBOOK).startswith("PLACEHOLDER VALUES")


def test_the_rulebook_in_the_repository_carries_no_key():
    rulebook = _rulebook()
    assert "reviewers" not in rulebook["profile"]
    assert "reviewers" not in json.dumps(rulebook)


@pytest.mark.parametrize("score, dti, ltv, status", [
    (620, 0.43, 0.97, bp.STATUS_CONSISTENT),           # exactly on the baseline
    (619, 0.43, 0.97, bp.STATUS_EXCEPTION_UNEXPLAINED),
    (620, 0.4301, 0.97, bp.STATUS_EXCEPTION_UNEXPLAINED),
    (620, 0.43, 0.9701, bp.STATUS_EXCEPTION_UNEXPLAINED),
])
def test_the_baseline_is_620_43_percent_97_percent(roster, score, dti, ltv, status):
    lens = _lens(pr.load_spec(RULEBOOK, roster), [])
    assert lens.annotate(_decision(score, dti, ltv, "approved"))["status"] == status


def test_a_denial_at_the_baseline_is_a_break_before_any_case_exists(roster):
    lens = _lens(pr.load_spec(RULEBOOK, roster), [])
    entry = lens.annotate(_decision(700, 0.30, 0.75, "denied"))
    assert entry["status"] == bp.STATUS_BREAK_UNEXPLAINED
    [finding] = lens.review(_decision(700, 0.30, 0.75, "denied"))
    assert finding.action == "flag"


def test_an_approval_for_less_than_was_asked_is_a_cut(roster):
    lens = _lens(pr.load_spec(RULEBOOK, roster), [])
    entry = lens.annotate(_decision(700, 0.30, 0.75, "approved", granted=250000.0))
    assert entry["outcome"] == bp.OUTCOME_ADVERSE
    assert entry["status"] == bp.STATUS_BREAK_UNEXPLAINED


def test_a_factor_sent_as_text_is_not_comparable_and_flagged(roster):
    lens = _lens(pr.load_spec(RULEBOOK, roster), [])
    entry = lens.annotate(_decision("700", 0.30, 0.75, "approved"))
    assert entry["not_comparable_because"] == "missing_factor:credit_score"


def test_a_reviewer_key_from_keygen_acknowledges_a_break(tmp_path, roster):
    spec = pr.load_spec(RULEBOOK, roster)
    lens = _lens(spec, [])
    material = _decision(700, 0.30, 0.75, "denied", subject="app-7")
    bands, _ = bp.bands_for(material.input_fields, spec["profile"])
    with open(tmp_path / "r1.key", encoding="utf-8") as fh:
        private = fh.read().strip()
    signature = bp.sign_review(lens.identity, "app-7", bands, bp.OUTCOME_ADVERSE,
                               "fraud_indicator", "placeholder_reviewer_1", private)
    material.input_fields["precedent_review"] = {
        "reason": "fraud_indicator", "reviewer": "placeholder_reviewer_1",
        "signature": signature}
    assert lens.annotate(material)["status"] == bp.STATUS_BREAK_ACKNOWLEDGED


def test_keygen_writes_a_private_key_only_its_owner_reads_and_never_overwrites(tmp_path):
    roster, key = str(tmp_path / "roster.json"), str(tmp_path / "a.key")
    public = pr.keygen("a", roster, key)
    assert stat.S_IMODE(os.stat(key).st_mode) == 0o600
    assert json.load(open(roster)) == {"a": public}
    with pytest.raises(pr.RulebookError, match="never overwritten"):
        pr.keygen("b", roster, key)
    with pytest.raises(pr.RulebookError, match="already in the roster"):
        pr.keygen("a", roster, str(tmp_path / "c.key"))


def test_without_a_roster_the_loader_refuses(tmp_path):
    with pytest.raises(pr.RulebookError, match="cannot be read"):
        pr.load_spec(RULEBOOK, str(tmp_path / "missing.json"))


@pytest.mark.parametrize("count", [0, 1])
def test_fewer_than_two_reviewers_is_refused(tmp_path, count):
    roster = str(tmp_path / "roster.json")
    for i in range(count):
        pr.keygen(f"r{i}", roster, str(tmp_path / f"{i}.key"))
    if not count:
        open(roster, "w").write("{}")
    with pytest.raises(pr.RulebookError, match="at least 2 are required"):
        pr.load_spec(RULEBOOK, roster)


def test_a_roster_key_that_is_not_a_public_key_is_refused():
    with pytest.raises(pr.RulebookError, match="public key"):
        pr.spec_from(_rulebook(), {"a": "not-a-key", "b": "also-not"})


@pytest.mark.parametrize("mutate, expected", [
    (lambda r: r.update(mode="live"), "mode must be 'watch_only'"),
    (lambda r: r["profile"].update(on_break="block"), "on_break must be 'flag'"),
    (lambda r: r["profile"].update(on_not_comparable="block"), "on_not_comparable must be"),
    (lambda r: r["profile"].update(reviewers={}), "must not carry reviewers"),
    (lambda r: r["profile"]["factors"].update(
        zip_code={"direction": "higher", "bands": [1]}), "factor 'zip_code' is an excluded"),
    (lambda r: r.pop("version"), "missing 'version'"),
    (lambda r: r["profile"].update(bar_moving_reasons=["policy_bar_raised"]),
     "bar_moving_reason must also be an exception_reason"),
])
def test_a_rulebook_that_is_not_watch_only_or_not_valid_is_refused(roster, mutate, expected):
    rulebook = copy.deepcopy(_rulebook())
    mutate(rulebook)
    with pytest.raises(pr.RulebookError, match=expected):
        pr.spec_from(rulebook, json.load(open(roster)))


def test_spec_command_prints_the_lens_for_the_witness(roster, capsys):
    assert pr.main(["spec", "--rulebook", RULEBOOK, "--roster", roster]) == 0
    assert json.loads(capsys.readouterr().out) == pr.load_spec(RULEBOOK, roster)
    assert pr.main(["spec", "--rulebook", RULEBOOK, "--roster", "/nonexistent"]) == 2
    assert "refused" in capsys.readouterr().err


def test_one_key_under_two_names_is_refused(roster):
    """Retest 5, D3."""
    key = next(iter(json.load(open(roster)).values()))
    with pytest.raises(pr.RulebookError, match="share one key"):
        pr.spec_from(_rulebook(), {"a": key, "b": key})
    with pytest.raises(pr.RulebookError, match="2 are required"):
        pr.spec_from(_rulebook(), {"a": key, "b": key})


@pytest.mark.parametrize("mutate, expected", [
    (lambda r: r["profile"]["factors"].update(
        ZIP_CODE={"direction": "higher", "bands": [1]}), "factor 'ZIP_CODE' is an excluded"),
    (lambda r: r["profile"]["factors"].update(
        {"zip_code ": {"direction": "higher", "bands": [1]}}), "is an excluded field"),
    (lambda r: r["profile"].update(shortfall_field="annual_income"),
     "shortfall_field 'annual_income' is an excluded"),
    (lambda r: r.pop("excluded_fields"), "excluded_fields must be a non-empty list"),
    (lambda r: r.update(excluded_fields=[]), "excluded_fields must be a non-empty list"),
    (lambda r: r.update(version="0.1:x"), "the deck would refuse this lens"),
])
def test_excluded_fields_and_the_lens_identity_are_checked_strictly(roster, mutate, expected):
    """Retest 5, D4 and D6."""
    rulebook = copy.deepcopy(_rulebook())
    mutate(rulebook)
    with pytest.raises(pr.RulebookError, match=expected):
        pr.spec_from(rulebook, json.load(open(roster)))


def test_keygen_refuses_one_file_for_the_roster_and_the_key(tmp_path):
    """Retest 5, D5: the roster used to overwrite the private key just written."""
    path = str(tmp_path / "both.json")
    with pytest.raises(pr.RulebookError, match="different files"):
        pr.keygen("a", path, path)
    assert not os.path.exists(path)
