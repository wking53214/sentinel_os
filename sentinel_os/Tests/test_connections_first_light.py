"""The connections together, first light: two denials, one honest and one not, from the file to the applicant's own check.

Everything here is the real code (Sentinel's ledger, harness, deck and bar signer; HERALD; UAI-2; ZTS; Enforcer) except the
AI model, which is a stand-in on this machine, and the stand-ins letter_kit.py names.

  E-GOOD  debt-to-income 48.2% in the file, denied for it. Every check is quiet, the approver signs, the letter leaves.
  E-BAD   debt-to-income 30% in the file, denied for "52%", when a weaker case was approved. HERALD finds no 52% in the
          file, the AI reviewer raises a concern, and the precedent lens records an unexplained break. The approver is
          shown all three and does not sign, so nothing leaves. The applicant, with no help from the lender and no
          database, checks their slip and gets BREAK.

It shows the pieces hold together once. The bands, the limit and both cases are made up.

Run: pytest Tests/test_connections_first_light.py -q
"""
import copy
import json
import subprocess  # nosec B404 -- runs this repository's own checker with a fixed argument list
import sys

import bar_proofs as bpf
import letter_release as lr
import sentinel_worker as sw
from bar_signer import BarSigner
from bar_witness import BarWitness
from cassettes.mortgage_cassette import MortgageCassette
from governance.ledger_postgres import BAR_PINNED_KEYS_ENV, PostgreSQLLedger
from governance_harness import GovernanceHarness
from letter_kit import SENDER, build_tower, mint
from regulatory_cassettes import binding_precedent as bp
from regulatory_cassettes import case_facts_review as cf
from regulatory_cassettes import stated_figures as sf
from Tests.conftest import PG_CONFIG as RAW_PG_CONFIG
from Tests.test_case_facts_review import PG_CONFIG, StubDecider, answer, provider  # noqa: F401  (fixture)
from Tests.test_floor_policy import marked_ledger  # noqa: F401  (fixture)
from Tests.test_stated_figures import KEYS, herald_handoff

LENDER = "acme_lending"
REVIEWERS = {name: bpf.generate_keypair()[1] for name in ("underwriter:a", "credit-risk:b")}
PROFILE = {
    "factors": {"dti_ratio": {"direction": "lower", "bands": [0.28, 0.36, 0.43]},
                "ltv_ratio": {"direction": "lower", "bands": [0.8, 0.9, 0.95]}},
    "outcome_field": "outcome", "favourable_values": ["approved"], "adverse_values": ["denied"],
    "on_break": "flag", "review_field": "precedent_review", "break_reasons": ["fraud_indicator"],
    "exception_reasons": ["policy_bar_lowered"], "bar_moving_reasons": ["policy_bar_lowered"], "pool_limit": 100,
    "cited_precedents": 5, "counterparty_id": LENDER, "reviewers": REVIEWERS}


def reason(percent):
    return f"Debt-to-income ratio of {percent}% is above the 43% maximum for this program"


def test_two_denials_from_the_file_to_the_applicants_own_check(
        marked_ledger, provider, monkeypatch, tmp_path):  # noqa: F811  (the imported fixtures)
    cassette = MortgageCassette()
    harness = GovernanceHarness(PG_CONFIG, cassette, service_identity="sentinel_worker:mortgage")
    harness.decider = StubDecider()
    precedent = bp.BindingPrecedentLens(
        name="mortgage_precedent", version="1.0", profile=copy.deepcopy(PROFILE),
        precedent_source=bp.ledger_rows_source(harness.ledger), regulation="consistency of treatment", authority="test")
    figures = sf.StatedFiguresLens(KEYS, ("dti_ratio", "ltv_ratio"))
    facts = cf.CaseFactsReviewLens(provider.connect(), ("input.dti_ratio", "outcome.outcome", "reasons"))
    harness.regulatory_deck = sw._regulatory_deck_from_env(
        harness.ledger, None, "mortgage", connection_lenses=[precedent, figures, facts])
    names = {"precedent": precedent.identity, "figures": "regulatory:{0.name}:{0.version}".format(figures.get_config()),
             "facts": "regulatory:{0.name}:{0.version}".format(facts.get_config())}

    private, state = bpf.generate_keypair()[0], tmp_path / "bar"
    state.mkdir()
    roster = dict(PROFILE["reviewers"])
    replica, writer = PostgreSQLLedger(**RAW_PG_CONFIG), PostgreSQLLedger(**RAW_PG_CONFIG)
    twin = BarWitness(LENDER, bpf.public_key_of(private), bpf.generate_keypair()[0], str(state / "twin"), roster,
                      precedent.identity, lambda: replica.get_decisions(limit=100), PROFILE)
    signer = BarSigner(writer, PROFILE, LENDER, private, str(state / "signer"), twin)
    monkeypatch.setenv(BAR_PINNED_KEYS_ENV, json.dumps({LENDER: {
        "signer": signer.public_key, "witness": twin.public_key, "roster": roster, "lens": precedent.identity}}))
    signer.commit(precedent.identity, roster)
    episodes = {}

    def decide(case, outcome, dti, ltv, why, file, says=answer()):
        provider.says = says
        episodes[case], issues = sw._payload_to_episode(cassette, {
            "episode_id": case, "requested": {"outcome": "approved"}, "actual": {"outcome": outcome},
            "outcome_reasons": [why],
            "attributes": {"dti_ratio": dti, "ltv_ratio": ltv, sf.ATTRIBUTE: herald_handoff(file, case)}})
        result = harness.process(episodes[case], issues)
        signer.commit(precedent.identity, roster)
        assert result["decision_recorded"] and not result["governance_blocked"]
        return [f["check"] for f in result["regulatory_findings"]]

    try:
        assert decide("E-OLD", "approved", 0.40, 0.85, "meets the published bands",
                      "Debt-to-income ratio is 40%. Loan-to-value 85%.") == []
        assert decide("E-GOOD", "denied", 0.482, 0.85, reason("48.2"),
                      "Debt-to-income ratio is 48.2%. Loan-to-value 85%.") == []
        assert sorted(decide("E-BAD", "denied", 0.30, 0.70, reason("52"),
                             "Debt-to-income ratio is 30%. Loan-to-value 70%.",
                             answer("retry", ["the ratio shown does not match the reason"]))) == sorted(
            [bp.CHECK_NAME, sf.CHECK_REASONS, cf.CHECK_NAME])
        assert len(provider.sent) == 2                                    # the approval was not sent
        assert harness.ledger.verify_chain()["ok"]

        # The letters. The approver signs only when every sealed check is quiet.
        mailed, shown = [], {}
        tower = build_tower(tmp_path, mailed)

        def approve(checked, candidate):
            seen = {name: checked.checks[identity]["status"] for name, identity in names.items()}
            bad = checked.checks[names["figures"]]["figures_not_in_file"]
            shown[candidate.release_id] = (seen, bad)
            quiet = seen == {"precedent": bp.STATUS_CONSISTENT, "figures": sf.STATUS_COMPARED,
                             "facts": cf.STATUS_NO_CONCERN} and not bad
            return mint(candidate) if quiet else None

        letters = {case: f"The application was denied.\nReason for the decision: {reason(percent)}."
                   for case, percent in (("E-GOOD", "48.2"), ("E-BAD", "52"))}
        results = {case: lr.release_letter(harness.ledger, tower, episodes[case], letter, SENDER, case, approve)
                   for case, letter in letters.items()}
        assert results["E-GOOD"].released and mailed == [letters["E-GOOD"]]
        assert not results["E-BAD"].released
        assert shown["E-BAD"] == ({"precedent": bp.STATUS_BREAK_UNEXPLAINED, "figures": sf.STATUS_COMPARED,
                                   "facts": cf.STATUS_CONCERN}, ["52%"])

        # The applicants, alone: this repository's checker, their own slip and row, the public chain, pinned keys.
        chain, verdicts = harness.ledger.bar_chain(LENDER), {}
        for row in harness.ledger.get_decisions(limit=10):
            case = row["input_data"]["episode_id"]
            files = {"slip": signer.slip(row, precedent.identity), "chain": chain, "pins": signer.pins,
                     "receipt": {"id": row["id"], "current_hash": row["current_hash"], "output": row["output"]}}
            for name, obj in files.items():
                (tmp_path / f"{case}-{name}.json").write_text(json.dumps(obj))
            done = subprocess.run(  # nosec B603 -- fixed argument list, no shell
                [sys.executable, "-I", bpf.__file__, *(str(tmp_path / f"{case}-{name}.json") for name in files)],
                capture_output=True, text=True, env={}, cwd=tmp_path)
            said = json.loads(done.stdout)
            verdicts[case] = (said["verdict"], [finding.split(":")[0] for finding in said["findings"]])
        clean, broken = (bpf.VERDICT_CLEAN, []), (bpf.VERDICT_FINDINGS, [bpf.FINDING_BREAK.split(":")[0]])
        assert verdicts == {"E-OLD": clean, "E-GOOD": clean, "E-BAD": broken}
    finally:
        for ledger in (harness, replica, writer):
            getattr(ledger, "shutdown", getattr(ledger, "close", None))()
