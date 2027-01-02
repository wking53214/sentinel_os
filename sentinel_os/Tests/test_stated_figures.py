"""A figure in a denial reason is in the applicant's file, or it is flagged (regulatory_cassettes/stated_figures.py).

Real HERALD, real signatures, real ledger, through the worker's own payload parser and deck builder.

Run: pytest Tests/test_stated_figures.py -q
"""
import copy
import dataclasses
import json

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from herald import STANDING_RECORD, SourceDocument, handoff

import sentinel_worker as sw
from cassette_forensics import compute_cassette_code_hash
from cassettes.mortgage_cassette import MortgageCassette
from governance_harness import GovernanceHarness
from regulatory_cassette_interface import DecisionMaterial
from regulatory_cassettes import stated_figures as sf

PG_CONFIG = {"postgres_host": "localhost", "postgres_port": 5432, "postgres_db": "iceberg",
             "postgres_user": "iceberg", "postgres_password": "iceberg", "claude_api_key": None}
KEY = Ed25519PrivateKey.generate()
KEYS = {handoff.export_key_id(KEY.public_key()): KEY.public_key()}
SECRET_LINE = "Applicant mentions a private family matter."
FILE = ("Gross income $3,150 per month. 18 months employed. Debt-to-income ratio is 43.5%. "
        f"Loan-to-value 97%. {SECRET_LINE}")

# The label names one code hash, as for the shipped lenses in test_cassette_version_labels.py. When this fails, give
# the lens a new LENS_VERSION and record the new pair here.
RECORDED = ("1.1.1", "3fa5c5da46f0baec8aa2b18605d1da726d012939efa83ee831b0d8d0324b78cb")


class StubDecider:
    def safety_check(self, action, details):
        return {"safe": True, "reasoning": "stub", "model_identity": "stub", "cost": None}


def herald_handoff(text=FILE, case="E-1", key=KEY, audience=None):
    document = SourceDocument(source_id="application", text=text, medium="document", standing=STANDING_RECORD, version="v1")
    return json.loads(json.dumps(handoff.read(
        document, export_signing_key=key, audience=audience or sf.audience_for("mortgage", case)).to_dict()))


def material(reason, sent=None, case="E-1", outcome="denied", **inputs):
    fields = {**inputs, **({} if sent is None else {sf.ATTRIBUTE: sent})}
    return DecisionMaterial(subject_id=case, domain="mortgage", reasons=(reason,), input_fields=fields,
                            mismatched_fields=("outcome",) if outcome == "denied" else (),
                            outcome={"outcome": outcome}, source="test", requested={"outcome": "approved"})


def flags(lens, case):
    return [(f.check, f.classification) for f in lens.review(case)]


@pytest.fixture
def lens():
    return sf.StatedFiguresLens(KEYS, ("dti_ratio", "ltv_ratio"))


GOOD = {"dti_ratio": 0.435, "ltv_ratio": 0.97}


def test_the_version_label_names_one_code_hash(lens):
    assert (sf.LENS_VERSION, compute_cassette_code_hash(lens)) == RECORDED


def test_figures_that_are_in_the_file_pass(lens):
    case = material("Debt-to-income ratio of 43.5% is above the 43% maximum", herald_handoff(), **GOOD)
    assert flags(lens, case) == []
    entry = lens.annotate(case)
    assert entry["status"] == sf.STATUS_COMPARED and entry["figures_in_file"] == ["43.5%"]
    assert entry["limits_not_checked"] == ["43%"] and entry["document_standing"] == STANDING_RECORD


def test_an_invented_figure_is_flagged(lens):
    case = material("Debt-to-income ratio of 72% is above the 43% maximum", herald_handoff(), **GOOD)
    assert flags(lens, case) == [(sf.CHECK_REASONS, "figure_not_in_file")]
    assert lens.annotate(case)["figures_not_in_file"] == ["72%"]


def test_a_factor_the_file_does_not_state_is_flagged(lens):
    case = material("Debt-to-income ratio too high", herald_handoff(), dti_ratio=0.61, ltv_ratio="0.97")
    assert flags(lens, case) == [(sf.CHECK_FACTORS, "factor_not_in_file"), (sf.CHECK_FACTORS, "factor_not_a_number")]


def test_a_factor_matches_at_the_precision_the_file_states(lens):
    for ratio, held in ((0.4349, True), (0.4351, True), (0.4361, False), (0.44, False)):
        found = flags(lens, material("Debt too high", herald_handoff(), dti_ratio=ratio, ltv_ratio=0.97))
        assert (found == []) is held, ratio


def changed(change):
    sent = copy.deepcopy(herald_handoff())
    change(sent)
    return sent


def _raise_income(sent):
    next(c for c in sent["admitted"] if c["kind"] == "percent")["value"] = 72.0


@pytest.mark.parametrize("sent, because", [
    (None, "none_sent"),
    ("a string", "not_a_version_4_handoff"),
    ({}, "not_a_version_4_handoff"),
    (herald_handoff(key=Ed25519PrivateKey.generate()), "not_verified"),
    (changed(_raise_income), "not_verified"),
    (changed(lambda s: s["identity"].update(audience="sentinel:mortgage:E-2")), "not_verified"),
    (changed(lambda s: s.pop("identity")), "not_verified"),
    (herald_handoff(case="E-2"), "addressed_to_another_case"),
    (herald_handoff(audience="sentinel:banking:E-1"), "addressed_to_another_case"),
])
def test_a_handoff_that_cannot_be_used_is_flagged_and_compares_nothing(lens, sent, because):
    case = material("Debt-to-income ratio of 72%", sent, **GOOD)
    assert flags(lens, case) == [(sf.CHECK_SOURCE, because)]
    entry = lens.annotate(case)
    assert entry["status"] == sf.STATUS_NO_FILE and "figures_in_file" not in entry


def test_an_approval_with_no_file_is_not_flagged_but_a_bad_file_still_is(lens):
    assert flags(lens, material("ok", None, outcome="approved")) == []
    bad = herald_handoff(key=Ed25519PrivateKey.generate())
    assert flags(lens, material("ok", bad, outcome="approved")) == [(sf.CHECK_SOURCE, "not_verified")]


def test_what_herald_does_not_read_is_counted_not_flagged(lens):
    case = material("Credit score of 612 is too low", herald_handoff(), **GOOD)
    assert flags(lens, case) == [] and lens.annotate(case)["numbers_not_read"] == ["612"]


@pytest.mark.parametrize("reason, listed", [
    ("Three bankruptcies and nine missed payments", ["Three", "nine"]),
    ("Ratio of fifty-three percent", ["fifty-three"]), ("Ratio of 53\uff05", ["53"]), ("Ratio of 0.53.", ["0.53"]),
    ("Income of two hundred and five thousand", ["two hundred and five thousand"]), ("No one second look", [])])
def test_a_number_in_words_or_an_unread_form_is_listed(lens, reason, listed):
    assert lens.annotate(material(reason, herald_handoff(), **GOOD))["numbers_not_read"] == listed


@pytest.mark.parametrize("line", ["Employed 1 year.", "Savings $0.", "1 account open.", "Employed 61 months."])
def test_a_factor_is_not_matched_to_a_figure_of_another_kind(lens, line):
    """EXECUTED before this check: 0.61 rounds to 1, so "Employed 1 year" hid a false debt ratio."""
    case = material("Debt too high", herald_handoff(FILE + " " + line), dti_ratio=0.61, ltv_ratio=0.97)
    assert flags(lens, case) == [(sf.CHECK_FACTORS, "factor_not_in_file")]


def test_a_factor_that_is_an_amount_is_matched_as_written():
    lens = sf.StatedFiguresLens(KEYS, ("income",))
    for income, held in ((3150, True), (3150.0, True), (3150.4, False), (31.5, False)):
        assert (flags(lens, material("x", herald_handoff(), income=income)) == []) is held, income


def test_a_figure_the_file_only_hedges_is_told_apart_from_one_it_does_not_hold(lens):
    sent = herald_handoff("Debt-to-income ratio is approximately 30%. Loan-to-value 97%. Ratio 43.5%.")
    case = material("Debt-to-income ratio of 30% too high", sent, **GOOD)
    assert flags(lens, case) == [(sf.CHECK_REASONS, "figure_unclear_in_file")]
    entry = lens.annotate(case)
    assert entry["figures_unclear_in_file"] == ["30%"] and entry["figures_not_in_file"] == []


@pytest.mark.parametrize("requested", [{"amount": 300000.0}, {}, None])
def test_a_denial_nobody_wrote_a_request_for_is_not_read_as_granted(lens, requested):
    """EXECUTED before this check: such a denial, with no file at all, was sealed with no finding."""
    case = dataclasses.replace(material("Ratio of 99%", None, **GOOD), requested=requested, mismatched_fields=())
    assert flags(lens, case) == [(sf.CHECK_SOURCE, "none_sent")]


def test_a_false_figure_worded_as_a_limit_is_listed_but_not_flagged(lens):
    """The documented gap, held here so it stays documented."""
    case = material("Ratio is over 72%", herald_handoff(), **GOOD)
    assert flags(lens, case) == [] and lens.annotate(case)["limits_not_checked"] == ["72%"]


def test_a_crash_inside_the_check_is_a_finding(lens, monkeypatch):
    monkeypatch.setattr(lens, "_file", lambda m: 1 / 0)
    case = material("Debt", herald_handoff(), **GOOD)
    assert flags(lens, case) == [(sf.CHECK_SOURCE, "check_failed")]
    assert lens.annotate(case) == {"status": "check_failed", "error": "ZeroDivisionError"}


def test_two_configurations_never_share_an_identity(lens):
    other = sf.StatedFiguresLens(KEYS, ("dti_ratio",))
    rekeyed = sf.StatedFiguresLens({"k": Ed25519PrivateKey.generate().public_key()}, ("dti_ratio", "ltv_ratio"))
    assert len({x.get_config().version for x in (lens, other, rekeyed)}) == 3


@pytest.fixture
def env(tmp_path, monkeypatch):
    path = tmp_path / "herald.pem"
    path.write_bytes(KEY.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo))
    monkeypatch.setenv("SENTINEL_HERALD_KEYS", str(path))
    monkeypatch.setenv("SENTINEL_HERALD_FACTORS", "dti_ratio, ltv_ratio")
    return monkeypatch


def test_the_worker_seals_the_check_and_none_of_the_document(test_ledger, env):
    [lens] = sw._connection_lenses_from_env()
    cassette = MortgageCassette()
    harness = GovernanceHarness(PG_CONFIG, cassette)
    harness.decider = StubDecider()
    harness.regulatory_deck = sw._regulatory_deck_from_env(
        harness.ledger, None, "mortgage", connection_lenses=[lens])
    try:
        episode, issues = sw._payload_to_episode(cassette, {
            "episode_id": "E-1", "requested": {"outcome": "approved"}, "actual": {"outcome": "denied"},
            "outcome_reasons": ["Debt-to-income ratio of 72% is above the 43% maximum"],
            "attributes": {**GOOD, sf.ATTRIBUTE: herald_handoff()}})
        result = harness.process(episode, issues)
        assert result["decision_recorded"] and not result["governance_blocked"]
        assert [f["classification"] for f in result["regulatory_findings"]] == ["figure_not_in_file"]
        rows = harness.ledger.get_decisions(limit=10)
        [entry] = rows[0]["output"]["live_lenses"].values()
        assert entry["figures_not_in_file"] == ["72%"]
        assert harness.ledger.verify_chain()["ok"] is True
        conn = harness.ledger.pool.getconn()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT string_agg(row_to_json(l)::text, ' ') FROM ledger_entries l")
            kept = cursor.fetchone()[0]
        finally:
            harness.ledger.pool.putconn(conn)
        assert "72%" in kept and SECRET_LINE not in kept and "3,150" not in kept and "3150" not in kept
    finally:
        harness.shutdown()


def test_it_is_off_by_default_and_refuses_half_a_configuration(env, tmp_path):
    env.delenv("SENTINEL_HERALD_KEYS")
    with pytest.raises(ValueError, match="without SENTINEL_HERALD_KEYS"):
        sw._connection_lenses_from_env()
    env.delenv("SENTINEL_HERALD_FACTORS")
    assert sw._connection_lenses_from_env() == []
    (tmp_path / "empty.pem").write_text("nothing here")
    env.setenv("SENTINEL_HERALD_KEYS", str(tmp_path / "empty.pem"))
    with pytest.raises(ValueError, match="no PEM public key"):
        sw._connection_lenses_from_env()
