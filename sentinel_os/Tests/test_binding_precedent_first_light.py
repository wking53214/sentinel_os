"""Binding Precedent, first light: the guarantee holds once on the real path.

One run, on a real PostgreSQL ledger with the immutability script applied,
the real RegulatoryDeck, the real GovernanceHarness and the mortgage
cassette. A precedent lens with four banded factors is inserted, in block
mode, by this test only: no worker inserts it and it is not registered in
regulatory_cassettes.LENSES.

The eight steps, and what each must show:

  1. Insert the lens. Its factor list is sealed on the chain before any
     decision is checked against it.
  2. Record 200 decisions that follow one consistent rule. Zero findings.
  3. Deny a case at least as strong as an approved precedent P. A disclosure
     citing P's hash is on the chain, the decision is blocked, and the
     refusal is recorded as a decision row that is not approved.
  4. Resubmit it with a listed reason and a named reviewer, whose signature
     over this case the sealed profile can check. The decision row is written
     carrying the break, the reason, the reviewer and the signature. The same
     case with the reviewer's name but no signature, or with a signature made
     for another case, stays blocked.
  5. On a copy of the operator's rows, delete P, and separately alter P and
     re-seal the whole chain. Both are caught by the replay (recheck_rows)
     and by the twin detector holding an honest copy of the hashes.
  6. Re-insert the lens with a changed factor list under the same version.
     Refused; nothing is written.
  7. Produce an Equal Footing Statement for a denied case and verify it with
     the public key only. It fails after any one-row change.
  8. Restart with the lens switched off and record one decision. The
     verifier reports it as unscreened. After a removal row naming who
     removed the lens, a further decision is not reported.

The scenario is run once (on first use) and each test below asserts one
step from what was recorded. A pass shows the guarantee can hold once on
Sentinel's real write path. It does not show that the submitted facts were
true, that the factor list was the right one, that it scales, how a real
governor behaves, or that the statement is legally sufficient.

Run: pytest Tests/test_binding_precedent_first_light.py -q
"""
import copy
import os

import psycopg2
import psycopg2.extras
import pytest

import equal_footing as ef
import twin_custody as tc
from cassettes.mortgage_cassette import MortgageCassette
from episode import make_episode
from governance_harness import GovernanceHarness
from regulatory_cassette_interface import MODE_LIVE
from regulatory_cassettes import LENSES
from regulatory_cassettes import binding_precedent as bp
from regulatory_cassettes.binding_precedent import BindingPrecedentLens
from regulatory_deck import RegulatoryDeck
from Tests.conftest import PG_CONFIG as RAW_PG_CONFIG
from Tests.conftest import _pg_available
from twin_detector import run_detection

PG_CONFIG = {
    "postgres_host": "localhost", "postgres_port": 5432,
    "postgres_db": "iceberg", "postgres_user": "iceberg",
    "postgres_password": "iceberg", "claude_api_key": None,
}

PROFILE = {
    "factors": {
        "credit_score": {"direction": "higher", "bands": [620, 660, 700, 740]},
        "dti": {"direction": "lower", "bands": [28, 36, 43]},
        "ltv": {"direction": "lower", "bands": [80, 90, 95]},
        "reserves_months": {"direction": "higher", "bands": [2, 6, 12]},
    },
    "outcome_field": "decision",
    "favourable_values": ["approve"],
    "adverse_values": ["deny"],
    "on_break": "block",
    "review_field": "precedent_review",
    "break_reasons": ["fraud_indicator", "unverifiable_income", "collateral_defect"],
    "exception_reasons": ["compensating_assets", "policy_bar_lowered"],
    "bar_moving_reasons": ["policy_bar_lowered"],
    "pool_limit": 5000,
    "cited_precedents": 5,
    "counterparty_id": "acme_lending",
}
EXAMINER = "first-light:examiner"
# The reviewer's key pair is generated for this run and never stored. Only
# the public half goes into the profile the deck seals.
REVIEWER = "underwriter:j.ortiz"
_REVIEWER_PRIVATE, _REVIEWER_PUBLIC = tc.generate_signing_keypair()
PROFILE["reviewers"] = {REVIEWER: _REVIEWER_PUBLIC}
STRONGEST = {"credit_score": 800, "dti": 10, "ltv": 50, "reserves_months": 24}
CONSISTENT_DECISIONS = 200


class StubDecider:
    def safety_check(self, action, details):
        return {"safe": True, "reasoning": "stub: within bounds",
                "model_identity": "stub-model", "cost": None}


def _applicant(i):
    """Applicant i of the consistent run: spread over every band, no chance."""
    return {"credit_score": 580 + (i * 37) % 220, "dti": 15 + (i * 11) % 35,
            "ltv": 60 + (i * 7) % 40, "reserves_months": (i * 5) % 18}


def _rule(fields):
    """One monotone underwriting rule: stronger on every factor never does worse."""
    qualifies = (fields["credit_score"] >= 660 and fields["dti"] < 36
                 and fields["ltv"] < 90 and fields["reserves_months"] >= 2)
    return "approve" if qualifies else "deny"


def _episode(eid, fields, decision, review=None):
    attributes = dict(fields)
    if review is not None:
        attributes["precedent_review"] = review
    return make_episode(
        eid, "mortgage",
        requested={"decision": "approve"},
        actual={"decision": decision},
        outcome_reasons=("credit score, debt-to-income, loan-to-value and reserves "
                         "against the published underwriting bands",),
        attributes=attributes,
    )


def _fresh_ledger_table():
    """The same reset Tests/conftest.py's test_ledger fixture performs."""
    from governance.ledger_postgres import PostgreSQLLedger
    conn = psycopg2.connect(connect_timeout=2, **RAW_PG_CONFIG)
    conn.autocommit = True
    conn.cursor().execute("DROP TABLE IF EXISTS ledger_entries CASCADE;")
    conn.close()
    PostgreSQLLedger(**RAW_PG_CONFIG).close()
    code_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(code_root, "ledger_immutability.sql")) as script:
        conn = psycopg2.connect(connect_timeout=2, **RAW_PG_CONFIG)
        conn.autocommit = True
        conn.cursor().execute(script.read())
        conn.close()


def _chain():
    """Every ledger row with every shipped column, in chain order: what an
    outside copy of the operator's database holds."""
    conn = psycopg2.connect(connect_timeout=2, **RAW_PG_CONFIG)
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(f"SELECT {', '.join(tc.SHIPPED_COLUMNS)} FROM ledger_entries ORDER BY id")  # nosec B608 -- SHIPPED_COLUMNS is a fixed, code-defined column list, never external input
            return [dict(row) for row in cur.fetchall()]
    finally:
        conn.close()


def _decisions(rows):
    return [row for row in rows if row["record_kind"] == "governance_decision"]


def _of_kind(rows, kind):
    return [row for row in rows if row["record_kind"] == kind]


def _lens(ledger, profile=PROFILE):
    return BindingPrecedentLens(
        name="mortgage_precedent", version="1.0", profile=copy.deepcopy(profile),
        precedent_source=bp.ledger_rows_source(ledger),
        regulation="ECOA / Regulation B (consistency of treatment)",
        authority="first light")


def _boot(with_lens):
    harness = GovernanceHarness(PG_CONFIG, MortgageCassette())
    harness.decider = StubDecider()
    deck = None
    if with_lens:
        deck = RegulatoryDeck(harness.ledger, default_authorized_by=EXAMINER)
    return harness, deck


def _run_first_light():
    _fresh_ledger_table()
    seen = {}

    # Step 1: insert the lens.
    harness, deck = _boot(with_lens=True)
    lens = _lens(harness.ledger)
    seen["identity"] = lens.identity
    seen["inserted"] = deck.insert(lens, MODE_LIVE)
    harness.regulatory_deck = deck
    seen["after_step_1"] = _chain()

    # Step 2: 200 decisions that follow one consistent rule.
    seen["step_2_results"] = [
        harness.process(_episode(f"FL-{i:03d}", _applicant(i), _rule(_applicant(i))),
                        issue_count=1)
        for i in range(CONSISTENT_DECISIONS)]
    seen["after_step_2"] = _chain()

    # Step 3: deny a case at least as strong as every approved precedent.
    seen["step_3_result"] = harness.process(
        _episode("FL-break", STRONGEST, "deny"), issue_count=1)
    seen["after_step_3"] = _chain()

    # Step 4: resubmit with a listed reason and a named reviewer, who signs
    # for this case as the step 3 finding described it.
    shown = seen["step_3_result"]["regulatory_findings"][0]["evidence"]
    signed = {"reason": "fraud_indicator", "reviewer": REVIEWER,
              "signature": bp.sign_review(
                  lens.identity, "FL-break-reviewed", shown["own_bands"], shown["outcome"],
                  "fraud_indicator", REVIEWER, _REVIEWER_PRIVATE)}
    seen["step_4_result"] = harness.process(
        _episode("FL-break-reviewed", STRONGEST, "deny", signed), issue_count=1)
    seen["after_step_4"] = _chain()

    # Step 6: a new boot tries the same version with a changed factor list.
    changed = copy.deepcopy(PROFILE)
    del changed["factors"]["reserves_months"]
    rebooted, second_deck = _boot(with_lens=True)
    try:
        second_deck.insert(_lens(rebooted.ledger, changed), MODE_LIVE)
        seen["step_6_refusal"] = None
    except Exception as exc:
        seen["step_6_refusal"] = exc
    seen["after_step_6"] = _chain()
    # The unchanged lens is still accepted on a new boot (control).
    seen["step_6_control"] = second_deck.insert(_lens(rebooted.ledger), MODE_LIVE)
    rebooted.shutdown()

    # Step 4, attacked: the reviewer's name with no signature, then the
    # signature the reviewer made for a different case.
    seen["before_forgery"] = _chain()
    seen["unsigned_result"] = harness.process(
        _episode("FL-break-unsigned", STRONGEST, "deny",
                 {"reason": "fraud_indicator", "reviewer": REVIEWER}), issue_count=1)
    seen["replayed_result"] = harness.process(
        _episode("FL-break-replayed", STRONGEST, "deny", signed), issue_count=1)
    seen["after_forgery"] = _chain()
    seen["before_step_8"] = _chain()

    # Step 8: restart with the lens switched off, record one decision.
    unscreened, _ = _boot(with_lens=False)
    seen["step_8_result"] = unscreened.process(
        _episode("FL-unscreened", _applicant(3), _rule(_applicant(3))), issue_count=1)
    seen["step_8_unscreened_row"] = _decisions(_chain())[-1]["id"]
    seen["step_8_report"] = unscreened.ledger.verify_chain(mode="audit")
    # ... then a removal row naming who removed it, and one more decision.
    seen["step_8_removal"] = deck.remove(lens.identity, removed_by=EXAMINER)
    seen["step_8_after_removal_result"] = unscreened.process(
        _episode("FL-after-removal", _applicant(4), _rule(_applicant(4))), issue_count=1)
    seen["step_8_released_row"] = _decisions(_chain())[-1]["id"]
    seen["step_8_report_after_removal"] = unscreened.ledger.verify_chain(mode="audit")
    seen["final_strict"] = unscreened.ledger.verify_chain()
    seen["final"] = _chain()
    unscreened.shutdown()
    harness.shutdown()
    return seen


_RUN = {}


@pytest.fixture
def light():
    """The one run, made on first use and shared by every test below. Not a
    module-scoped fixture: the suite's per-test fixtures supply the ledger's
    runtime identity, and they must have run first."""
    if not _pg_available():
        pytest.skip("first light requires PostgreSQL (iceberg/iceberg@localhost:5432)")
    if "seen" not in _RUN and "failure" not in _RUN:
        try:
            _RUN["seen"] = _run_first_light()
        except Exception as exc:
            _RUN["failure"] = exc
    if "failure" in _RUN:
        raise _RUN["failure"]
    return _RUN["seen"]


def _entry(row, light):
    return row["decision_output"][bp.OUTPUT_KEY][light["identity"]]


def _precedent_p(light):
    """P: the first approved decision of the consistent run."""
    return next(row for row in _decisions(light["after_step_2"])
                if _entry(row, light)["outcome"] == bp.OUTCOME_FAVOURABLE)


# --- step 1 ------------------------------------------------------------------

def test_step_1_factor_list_is_sealed_before_any_decision(light):
    rows = light["after_step_1"]
    [inserted] = _of_kind(rows, "regulatory_cassette_inserted")
    assert inserted["cassette_version"] == light["identity"]
    assert inserted["cassette_hash"] == light["inserted"]["cassette_hash"]
    assert inserted["authorized_by"] == EXAMINER
    assert _decisions(rows) == []
    assert not any("binding_precedent" in module for module, _ in LENSES.values())


# --- step 2 ------------------------------------------------------------------

def test_step_2_two_hundred_consistent_decisions_raise_no_finding(light):
    results = light["step_2_results"]
    assert len(results) == CONSISTENT_DECISIONS
    assert all(r["decision_recorded"] is True for r in results)
    assert all(r["regulatory_findings"] == [] for r in results)

    rows = light["after_step_2"]
    assert _of_kind(rows, "regulatory_disclosure") == []
    decisions = _decisions(rows)
    assert len(decisions) == CONSISTENT_DECISIONS
    entries = [_entry(row, light) for row in decisions]
    assert {e["status"] for e in entries} == {bp.STATUS_CONSISTENT}
    assert [e["pool_size"] for e in entries] == list(range(CONSISTENT_DECISIONS))
    outcomes = [e["outcome"] for e in entries]
    # the run exercises both sides of the bar, or it proves nothing
    assert outcomes.count(bp.OUTCOME_FAVOURABLE) >= 20
    assert outcomes.count(bp.OUTCOME_ADVERSE) >= 20
    assert len({tuple(sorted(e["bands"].items())) for e in entries}) >= 50


# --- step 3 ------------------------------------------------------------------

def test_step_3_break_is_disclosed_citing_p_and_the_refusal_is_recorded(light):
    result = light["step_3_result"]
    assert result["governance_blocked"] is True
    assert result["governance_approved"] is False
    assert result["reasoning"].startswith(f"regulatory_block: lens '{light['identity']}'")
    [finding] = result["regulatory_findings"]
    assert finding["classification"] == "precedent_break_unexplained"
    assert finding["action"] == "block"

    p_hash = _precedent_p(light)["current_hash"]
    before, after = light["after_step_2"], light["after_step_3"]
    [disclosure, refusal] = after[len(before):]     # the finding, then the refusal
    assert disclosure["record_kind"] == "regulatory_disclosure"
    assert disclosure["cassette_version"] == light["identity"]
    assert disclosure["decision_output"]["evidence"]["against"][0] == p_hash
    assert disclosure["decision_output"]["evidence"]["cited_precedents"][0][
        "precedent_hash"] == p_hash
    assert disclosure["data"]["subject"] == "FL-break"
    assert refusal["record_kind"] == "governance_decision"
    assert refusal["input_data"]["episode_id"] == "FL-break"
    assert refusal["decision_output"]["approved"] is False
    assert _entry(refusal, light)["status"] == bp.STATUS_BREAK_UNEXPLAINED
    assert _entry(refusal, light)["binding"] is False          # never precedent


# --- step 4 ------------------------------------------------------------------

def test_step_4_reviewed_break_is_recorded_with_reason_and_reviewer(light):
    result = light["step_4_result"]
    assert result["governance_blocked"] is False
    assert result["decision_recorded"] is True
    [finding] = result["regulatory_findings"]
    assert finding["classification"] == "precedent_break_acknowledged"
    assert finding["action"] == "flag"

    disclosure, decision = light["after_step_4"][len(light["after_step_3"]):]
    assert disclosure["record_kind"] == "regulatory_disclosure"   # finding first
    assert decision["record_kind"] == "governance_decision"
    assert disclosure["id"] < decision["id"]
    entry = _entry(decision, light)
    assert entry["status"] == bp.STATUS_BREAK_ACKNOWLEDGED
    assert entry["reason"] == "fraud_indicator"
    assert entry["reviewer"] == "underwriter:j.ortiz"
    assert entry["binding"] is False
    assert entry["against"][0] == _precedent_p(light)["current_hash"]


def test_step_4_acknowledgment_is_the_reviewers_signature_not_a_name(light):
    entry = _entry(_decisions(light["after_step_4"])[-1], light)
    assert entry["subject"] == "FL-break-reviewed"
    # anyone with the sealed profile can check who acknowledged this break
    assert tc.verify_signature(
        bp.review_payload(light["identity"], entry["subject"], entry["bands"],
                          entry["outcome"], entry["reason"], entry["reviewer"]),
        entry["review_signature"], PROFILE["reviewers"][entry["reviewer"]]) is True

    # the name without the signature, and a signature made for another case
    for result, refused in ((light["unsigned_result"], bp.REJECTED_UNSIGNED),
                            (light["replayed_result"], bp.REJECTED_SIGNATURE)):
        assert result["governance_blocked"] is True
        [finding] = result["regulatory_findings"]
        assert finding["classification"] == "precedent_break_unexplained"
        assert finding["action"] == "block"
        assert finding["evidence"]["review_refused"] == refused
    added = light["after_forgery"][len(light["before_forgery"]):]
    assert [row["record_kind"] for row in added] == [
        "regulatory_disclosure", "governance_decision"] * 2
    assert all(row["decision_output"]["approved"] is False for row in _decisions(added))


def test_step_4_operator_cannot_write_an_acknowledgment_the_reviewer_did_not_sign(light):
    honest = light["after_step_4"]
    assert _recheck(honest, light)["ok"] is True
    for forge in (lambda e: e.pop("review_signature"),
                  lambda e: e.update(reason="collateral_defect"),
                  lambda e: e.update(subject="FL-somebody-else")):
        operator = copy.deepcopy(honest)
        row = _decisions(operator)[-1]
        forge(_entry(row, light))
        replay = _recheck(operator, light)
        assert replay["ok"] is False
        assert replay["mismatches"][0]["hash"] == row["current_hash"]
        assert replay["mismatches"][0]["recomputed"]["status"] == bp.STATUS_BREAK_UNEXPLAINED


def test_no_break_landed_without_a_finding(light):
    rows = light["final"]
    disclosed = {row["data"]["subject"] for row in _of_kind(rows, "regulatory_disclosure")}
    for row in _decisions(rows):
        lenses = row["decision_output"].get(bp.OUTPUT_KEY) or {}
        entry = lenses.get(light["identity"])
        if entry and entry["status"] not in (bp.STATUS_CONSISTENT, bp.STATUS_NOT_COMPARABLE):
            assert row["input_data"]["episode_id"] in disclosed


# --- step 5 ------------------------------------------------------------------

def _witness(rows):
    """What an outside party holds: the hashes, taken before any tampering."""
    return [{"primary_id": row["id"], "previous_hash": row["previous_hash"],
             "current_hash": row["current_hash"], "call_sid": row.get("call_sid")}
            for row in rows]


def _feed(rows):
    """What the operator's database shows the detector now."""
    return [{"id": row["id"], "previous_hash": row["previous_hash"],
             "current_hash": row["current_hash"], "call_sid": row.get("call_sid"),
             "t": None} for row in rows]


def _detect(witness, operator_rows):
    return run_detection(witness, _feed(operator_rows), submission_record=[],
                         sla_seconds=0, replica_id="first-light")


def _recheck(rows, light):
    return bp.recheck_rows(_decisions(rows), light["identity"], PROFILE)


def test_step_5_honest_copy_passes_every_check(light):
    honest = light["after_step_4"]
    assert tc.verify_rows(honest) is None            # the witness recomputes every row
    assert _recheck(honest, light) == {
        "ok": True, "checked": CONSISTENT_DECISIONS + 2, "mismatches": []}
    assert _detect(_witness(honest), honest)["verdict"] == "CLEAN"


def test_step_5_deleting_p_is_caught_by_the_replay_and_the_detector(light):
    honest = light["after_step_4"]
    p = _precedent_p(light)
    operator = [row for row in honest if row["id"] != p["id"]]

    replay = _recheck(operator, light)
    assert replay["ok"] is False
    reviewed_break = _decisions(honest)[-1]["current_hash"]
    assert reviewed_break in {m["hash"] for m in replay["mismatches"]}

    report = _detect(_witness(honest), operator)
    assert report["verdict"] == "FINDINGS"
    assert [e["primary_id"] for e in report["extra"]] == [p["id"]]


def test_step_5_altering_p_in_place_is_caught_by_the_chain_itself(light):
    operator = copy.deepcopy(light["after_step_4"])
    p = next(row for row in operator if row["id"] == _precedent_p(light)["id"])
    _entry(p, light)["outcome"] = bp.OUTCOME_ADVERSE
    failing = tc.verify_rows(operator)
    assert failing is not None and failing[0] == p["id"]


def test_step_5_altering_p_and_resealing_the_chain_is_still_caught(light):
    # The capable operator: rewrite P, then recompute every hash from P on so
    # the chain verifies again. Only something held outside can see this.
    honest = light["after_step_4"]
    operator = copy.deepcopy(honest)
    p_id = _precedent_p(light)["id"]
    previous = None
    for row in operator:
        if row["id"] == p_id:
            _entry(row, light)["outcome"] = bp.OUTCOME_ADVERSE
        if row["id"] >= p_id:
            row["previous_hash"] = previous
            row["current_hash"] = tc.recompute_current_hash(row)
        previous = row["current_hash"]
    assert tc.verify_rows(operator) is None          # the rewritten chain is self-consistent

    replay = _recheck(operator, light)
    assert replay["ok"] is False
    assert len(replay["mismatches"]) >= 1

    report = _detect(_witness(honest), operator)
    assert report["verdict"] == "FINDINGS"
    assert {d["sub"] for d in report["diverge"]} == {"clear_hash_mismatch"}
    assert report["diverge"][0]["primary_id"] == p_id
    assert len(report["diverge"]) == len([r for r in honest if r["id"] >= p_id])


# --- step 6 ------------------------------------------------------------------

def test_step_6_changed_factor_list_under_the_same_version_is_refused(light):
    refusal = light["step_6_refusal"]
    assert refusal is not None, "a changed factor list was accepted under the same version"
    assert light["identity"] in str(refusal)
    assert light["after_step_6"] == light["after_step_4"]        # nothing was written
    assert light["step_6_control"]["cassette_hash"] == light["inserted"]["cassette_hash"]


# --- step 7 ------------------------------------------------------------------

@pytest.fixture
def statement_case(light):
    if "statement_case" not in _RUN:
        private, public = tc.generate_signing_keypair()  # generated here, never stored
        rows = light["after_step_4"]
        denied = _decisions(rows)[-1]["current_hash"]    # the reviewed break of step 4
        statement = ef.build_statement(
            rows, denied, light["identity"], PROFILE, light["inserted"]["cassette_hash"],
            private, public)
        _RUN["statement_case"] = {"statement": statement, "public": public, "rows": rows}
    return _RUN["statement_case"]


def _check(case, light, rows=None):
    return ef.verify_statement(
        case["statement"], case["rows"] if rows is None else rows, PROFILE,
        light["inserted"]["cassette_hash"], case["public"],
        lens_identity=light["identity"])


def test_step_7_statement_verifies_with_the_public_key_only(light, statement_case):
    statement = statement_case["statement"]
    assert statement["footing"]["outcome"] == bp.OUTCOME_ADVERSE
    assert statement["footing"]["status"] == bp.STATUS_BREAK_ACKNOWLEDGED
    assert statement["footing"]["reason"] == "fraud_indicator"
    # the sentence built from rows read back is the one given at decision time
    assert statement["why"] == light["step_4_result"]["regulatory_findings"][0]["evidence"]["why"]
    assert statement["why"].startswith(
        "Adverse outcome for a case at credit_score band 4, dti band 0, ltv band 0, "
        "reserves_months band 3, which is at least as strong on every declared factor")
    earlier = statement["earlier_decisions"]
    assert earlier["compared"] == CONSISTENT_DECISIONS + 1     # and the refusal of step 3
    approved = sum(1 for row in _decisions(statement_case["rows"])[:-1]
                   if _entry(row, light)["outcome"] == bp.OUTCOME_FAVOURABLE)
    # every earlier approval was for a case no stronger than this one
    assert earlier["favourable_for_a_case_no_stronger"] == {bp.STATUS_CONSISTENT: approved}
    assert earlier["adverse_for_a_case_at_least_as_strong"] == {bp.STATUS_BREAK_UNEXPLAINED: 1}
    assert _check(statement_case, light) == {"ok": True, "problems": []}
    # decisions recorded later (step 8) do not change it
    assert _check(statement_case, light, rows=light["final"])["ok"] is True


def test_step_7_statement_fails_after_any_one_row_is_removed(light, statement_case):
    rows = statement_case["rows"]
    for index in range(len(rows)):
        result = _check(statement_case, light, rows=rows[:index] + rows[index + 1:])
        assert result["ok"] is False, f"statement still verified without row {index}"


def test_step_7_statement_fails_after_any_one_row_is_altered(light, statement_case):
    rows = statement_case["rows"]
    flip = {bp.OUTCOME_FAVOURABLE: bp.OUTCOME_ADVERSE,
            bp.OUTCOME_ADVERSE: bp.OUTCOME_FAVOURABLE}
    for index in range(len(rows)):
        if rows[index]["record_kind"] != "governance_decision":
            continue                # only decision rows carry an entry to alter
        altered = copy.deepcopy(rows[index])
        entry = _entry(altered, light)
        entry["outcome"] = flip[entry["outcome"]]
        result = _check(statement_case, light,
                        rows=rows[:index] + [altered] + rows[index + 1:])
        assert result["ok"] is False, f"statement still verified with row {index} altered"


# --- step 8 ------------------------------------------------------------------

def test_step_8_decision_recorded_with_the_lens_off_is_reported(light):
    result = light["step_8_result"]
    # the decision path noticed nothing: no deck, no finding, row written
    assert result["decision_recorded"] is True and result["regulatory_findings"] == []
    report = light["step_8_report"]
    [named] = report["unscreened"]
    assert named.startswith(f"Entry {light['step_8_unscreened_row']}: UNSCREENED (")
    assert light["identity"] in named
    # before the lens was switched off nothing was reported
    assert light["before_step_8"][-1]["id"] < light["step_8_unscreened_row"]


def test_step_8_decision_after_a_recorded_removal_is_not_reported(light):
    removal = _of_kind(light["final"], "regulatory_cassette_removed")[-1]
    assert removal["cassette_version"] == light["identity"]
    assert removal["authorized_by"] == EXAMINER
    assert removal["id"] < light["step_8_released_row"]
    assert light["step_8_after_removal_result"]["decision_recorded"] is True
    report = light["step_8_report_after_removal"]
    # the earlier unscreened row is still reported; the released one is not
    assert len(report["unscreened"]) == 1
    assert f"Entry {light['step_8_unscreened_row']}:" in report["unscreened"][0]
    assert not any(f"Entry {light['step_8_released_row']}:" in line
                   for line in report["unscreened"])


# --- the whole run -----------------------------------------------------------

def test_chain_verifies_and_nothing_was_added_outside_the_hashed_record(light):
    assert light["final_strict"]["ok"] is True
    assert light["final_strict"]["violations"] == []
    assert tc.verify_rows(light["final"]) is None
    # the precedent entry lives only inside the hashed output mapping
    decision = _decisions(light["after_step_4"])[-1]
    assert set(decision) == set(tc.SHIPPED_COLUMNS)
    assert bp.OUTPUT_KEY in decision["decision_output"]
