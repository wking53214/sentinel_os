"""
The replay of a Binding Precedent record, attacked by the party that wrote it.

An independent check of the first-light delivery (RACE Phase 2) found ways a
record could be written, or an export of it dressed, so that the replay, a
person's statement and tools/verify_precedent.py all agreed with a record
the rule would not have produced. Each test here is one of those, on a
chain-sealed export built in memory: no database, and every row's hash is
the one twin_custody recomputes.

The writer is the adversary. `forge` is what a writer the operator controls
would seal in place of the lens's own entry; `_seal` is the operator
re-sealing the whole chain afterwards.

Run: pytest Tests/test_precedent_replay_attacks.py -q
"""
import copy
import importlib.util
import json
import os

import pytest

import twin_custody as tc
from cassette_forensics import compute_cassette_hash
from regulatory_cassette_interface import DecisionMaterial, validate_regulatory_cassette
from regulatory_cassettes import binding_precedent as bp

_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
_spec = importlib.util.spec_from_file_location(
    "verify_precedent", os.path.join(_REPO, "tools", "verify_precedent.py"))
vp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(vp)

PROFILE = {
    "factors": {
        "score": {"direction": "higher", "bands": [10, 20, 30]},
        "debt": {"direction": "lower", "bands": [10, 20, 30]},
    },
    "outcome_field": "decision",
    "favourable_values": ["approve"],
    "adverse_values": ["deny"],
    "on_break": "flag",
    "review_field": "precedent_review",
    "break_reasons": ["fraud_indicator"],
    "exception_reasons": ["compensating_assets", "policy_bar_lowered"],
    "bar_moving_reasons": ["policy_bar_lowered"],
    "pool_limit": 1000,
    "cited_precedents": 5,
    "counterparty_id": "acme_lending",
}
REVIEWER = "r.alvarez"

MIDDLE = {"score": 15, "debt": 15}
STRONG = {"score": 25, "debt": 5}
WEAK = {"score": 5, "debt": 25}


def _seal(rows):
    """Re-seal a whole chain, as someone holding the database could."""
    rows = json.loads(json.dumps(rows))
    previous = "genesis"
    for row in rows:
        row["previous_hash"] = previous
        row["current_hash"] = tc.recompute_current_hash(row)
        previous = row["current_hash"]
    return rows


class Record:
    """A lens over export rows that are chain-sealed as they are written, so
    the precedents each entry cites are real row hashes."""

    def __init__(self, profile=PROFILE, version="1.0"):
        self.profile = copy.deepcopy(profile)
        self.spec = {"name": "mortgage_precedent", "version": version,
                     "profile": self.profile, "regulation": "reg", "authority": "test"}
        self.lens = bp.BindingPrecedentLens(
            name=self.spec["name"], version=version, profile=self.profile,
            precedent_source=lambda limit: [r for r in self.rows
                                            if r["record_kind"] == "governance_decision"][-limit:],
            regulation="reg", authority="test")
        self.identity = self.lens.identity
        self.content_hash = compute_cassette_hash(validate_regulatory_cassette(self.lens))
        self.rows = _seal([{
            "id": 1, "record_kind": "regulatory_cassette_inserted",
            "cassette_version": self.identity, "cassette_hash": self.content_hash,
            "data": {"mode": "live", "regulation": "reg"}}])

    def decide(self, fields, decision, review=None, subject=None, forge=None):
        subject = subject or f"ep{len(self.rows)}"
        inputs = dict(fields)
        if review is not None:
            inputs[self.profile["review_field"]] = review
        entry = self.lens.annotate(DecisionMaterial(
            subject_id=subject, domain="mortgage", reasons=(), input_fields=inputs,
            mismatched_fields=(), outcome={"decision": decision}, source="episode"))
        if forge is not None:
            entry = forge(entry)
        self.rows.append({
            "id": len(self.rows) + 1, "record_kind": "governance_decision",
            "action_type": "governance_decision", "node": "mortgage",
            "cassette_version": "mortgage-1", "input_data": {"episode_id": subject},
            "policy_parameters": {}, "reason": "",
            "decision_output": {"approved": decision == "approve",
                                bp.OUTPUT_KEY: {self.identity: entry}},
            "previous_value": None, "applied_value": None, "data": {}})
        self.rows = _seal(self.rows)
        return self.rows[-1]["decision_output"][bp.OUTPUT_KEY][self.identity]

    def entry(self, rows, index):
        return rows[index]["decision_output"][bp.OUTPUT_KEY][self.identity]

    def verdict(self, rows=None, **more):
        return vp.check(self.rows if rows is None else rows, self.spec, **more)


def _with_a_break():
    record = Record()
    record.decide(MIDDLE, "approve")
    record.decide(STRONG, "deny")           # break_unexplained
    record.decide(WEAK, "deny")
    return record


def test_the_honest_record_is_consistent_and_a_resealed_forgery_is_not():
    record = _with_a_break()
    assert record.entry(record.rows, 2)["status"] == bp.STATUS_BREAK_UNEXPLAINED
    assert record.verdict()["verdict"] == vp.CONSISTENT

    forged = copy.deepcopy(record.rows)
    record.entry(forged, 2).update(status=bp.STATUS_CONSISTENT, binding=True,
                                   against=[], against_count=0)
    forged = _seal(forged)
    assert tc.verify_rows(forged) is None             # the chain itself is whole
    result = record.verdict(forged)
    assert result["verdict"] == vp.INCONSISTENT and result["reason"].startswith("replay:")


# --- the hashed column is the one that is read -------------------------------

def test_a_decoy_output_key_does_not_hide_what_the_hashed_column_says():
    """An export row is hashed over decision_output. A second, unhashed
    "output" key carrying an honest-looking history must not be what the
    replay reads."""
    record = _with_a_break()
    forged = copy.deepcopy(record.rows)
    record.entry(forged, 2).update(status=bp.STATUS_CONSISTENT, binding=True,
                                   against=[], against_count=0)
    forged = _seal(forged)
    for row, honest in zip(forged[1:], record.rows[1:]):
        row["output"] = copy.deepcopy(honest["decision_output"])      # not hashed
    assert tc.verify_rows(forged) is None

    assert bp.entry_of_row(forged[2], record.identity)["status"] == bp.STATUS_CONSISTENT
    assert bp.recheck_rows(forged, record.identity, record.profile)["ok"] is False
    result = record.verdict(forged)
    assert result["verdict"] == vp.INCONSISTENT and result["reason"].startswith("replay:")


def test_a_row_from_the_ledgers_own_read_path_is_still_read():
    """get_decisions names the column "output" and carries no decision_output."""
    record = _with_a_break()
    live = [{"current_hash": row["current_hash"], "output": row["decision_output"]}
            for row in record.rows[1:]]
    replay = bp.recheck_rows(live, record.identity, record.profile)
    assert replay == {"ok": True, "checked": 3, "mismatches": []}


# --- a signature is for one person's case ------------------------------------

def _reviewed():
    """Two people with the same banded facts are both refused against the
    record. A declared reviewer signs for the first one only."""
    private, public = tc.generate_signing_keypair()
    record = Record(dict(PROFILE, reviewers={REVIEWER: public}))
    record.decide(MIDDLE, "approve")
    bands, _ = bp.bands_for(STRONG, record.profile)
    signature = bp.sign_review(record.identity, "first", bands, bp.OUTCOME_ADVERSE,
                               "fraud_indicator", REVIEWER, private)
    signed = record.decide(STRONG, "deny", subject="first", review={
        "reason": "fraud_indicator", "reviewer": REVIEWER, "signature": signature})
    unsigned = record.decide(STRONG, "deny", subject="second")
    assert signed["status"] == bp.STATUS_BREAK_ACKNOWLEDGED
    assert unsigned["status"] == bp.STATUS_BREAK_UNEXPLAINED
    return record, private


def test_one_persons_signed_review_cannot_be_copied_onto_anothers_row():
    record, _ = _reviewed()
    assert record.verdict()["verdict"] == vp.CONSISTENT

    forged = copy.deepcopy(record.rows)
    copied = dict(record.entry(forged, 2), pool_size=record.entry(forged, 3)["pool_size"])
    forged[3]["decision_output"][bp.OUTPUT_KEY][record.identity] = copied
    forged = _seal(forged)
    assert tc.verify_rows(forged) is None
    assert forged[3]["input_data"]["episode_id"] == "second"
    assert record.entry(forged, 3)["subject"] == "first"

    replay = bp.recheck_rows(forged, record.identity, record.profile)
    assert replay["ok"] is False
    [mismatch] = replay["mismatches"]
    assert mismatch["hash"] == forged[3]["current_hash"]
    assert mismatch["recorded"]["status"] == bp.STATUS_BREAK_ACKNOWLEDGED
    assert mismatch["recomputed"]["status"] == bp.STATUS_BREAK_UNEXPLAINED
    assert record.verdict(forged)["verdict"] == vp.INCONSISTENT


def test_relabelling_the_copied_entry_with_the_rows_own_person_does_not_help():
    record, _ = _reviewed()
    forged = copy.deepcopy(record.rows)
    copied = dict(record.entry(forged, 2), subject="second",
                  pool_size=record.entry(forged, 3)["pool_size"])
    forged[3]["decision_output"][bp.OUTPUT_KEY][record.identity] = copied
    replay = bp.recheck_rows(_seal(forged), record.identity, record.profile)
    assert replay["ok"] is False
    assert replay["mismatches"][0]["recomputed"]["status"] == bp.STATUS_BREAK_UNEXPLAINED


def test_a_statement_cannot_be_made_from_a_copied_review():
    import equal_footing as ef
    record, _ = _reviewed()
    signer_private, signer_public = tc.generate_signing_keypair()
    forged = copy.deepcopy(record.rows)
    copied = dict(record.entry(forged, 2), pool_size=record.entry(forged, 3)["pool_size"])
    forged[3]["decision_output"][bp.OUTPUT_KEY][record.identity] = copied
    forged = _seal(forged)
    try:
        ef.build_statement(forged, forged[3]["current_hash"], record.identity,
                           record.profile, record.content_hash, signer_private, signer_public)
    except ef.StatementError as exc:
        assert "does not recheck" in str(exc)
    else:
        raise AssertionError("a statement was made from a review signed for someone else")


# --- "not comparable" is held to what the rows can settle --------------------

def _hidden_break(cause, pool_size=None):
    """A writer the operator controls seals a break as not comparable, then
    records the decisions after it honestly."""
    record = Record()
    record.decide(MIDDLE, "approve")
    record.decide(STRONG, "deny", forge=lambda entry: bp.not_comparable(
        cause, entry["pool_size"] if pool_size is None else pool_size))
    record.decide(WEAK, "deny")
    assert tc.verify_rows(record.rows) is None
    return record


def test_a_break_recorded_as_pool_limit_reached_under_the_limit_is_reported():
    record = _hidden_break(bp.CAUSE_POOL_LIMIT)
    replay = bp.recheck_rows(record.rows, record.identity, record.profile)
    assert replay["ok"] is False
    [mismatch] = replay["mismatches"]
    assert mismatch["hash"] == record.rows[2]["current_hash"]
    assert mismatch["fields"] == ["not_comparable_because"]
    assert mismatch["recorded"] == {"not_comparable_because": bp.CAUSE_POOL_LIMIT}
    assert mismatch["recomputed"] == {
        "not_comparable_because": bp.CAUSE_NOT_ONE_THE_RULE_GIVES}
    result = record.verdict()
    assert result["verdict"] == vp.INCONSISTENT and result["reason"].startswith("replay:")


def test_a_cause_the_rule_cannot_give_is_reported():
    for cause in ("reviewed_offline", "missing_factor:income", None, 7):
        record = _hidden_break(cause)
        replay = bp.recheck_rows(record.rows, record.identity, record.profile)
        assert replay["ok"] is False, cause
        assert replay["mismatches"][0]["fields"] == ["not_comparable_because"]


def test_a_not_comparable_entry_with_the_wrong_pool_size_or_binding_is_reported():
    record = _hidden_break("missing_factor:score", pool_size=40)
    replay = bp.recheck_rows(record.rows, record.identity, record.profile)
    assert replay["mismatches"][0]["fields"] == ["pool_size"]
    assert replay["mismatches"][0]["recomputed"] == {"pool_size": 1}

    forged = copy.deepcopy(_hidden_break("missing_factor:score").rows)
    forged[2]["decision_output"][bp.OUTPUT_KEY]["regulatory:acme_lending/mortgage_precedent:1.0"][
        "binding"] = True
    replay = bp.recheck_rows(_seal(forged), "regulatory:acme_lending/mortgage_precedent:1.0", PROFILE)
    assert replay["mismatches"][0]["fields"] == ["binding"]


def test_the_pool_limit_is_replayed_both_ways():
    """At the limit the rule gives no verdict: an honest record says so and
    replays; a verdict recorded there is reported."""
    record = Record(dict(PROFILE, pool_limit=2))
    record.decide(MIDDLE, "approve")
    record.decide(WEAK, "deny")
    stopped = record.decide(STRONG, "deny")
    assert stopped == bp.not_comparable(bp.CAUSE_POOL_LIMIT, 2)
    assert bp.recheck_rows(record.rows, record.identity, record.profile) == {
        "ok": True, "checked": 2, "mismatches": []}

    forged = copy.deepcopy(record.rows)
    forged[3]["decision_output"][bp.OUTPUT_KEY][record.identity] = {
        "bands": {"debt": 0, "score": 2}, "outcome": bp.OUTCOME_ADVERSE, "pool_size": 2,
        "against": [], "against_count": 0, "status": bp.STATUS_CONSISTENT, "binding": True}
    replay = bp.recheck_rows(_seal(forged), record.identity, record.profile)
    assert replay["ok"] is False
    assert replay["mismatches"][0]["recomputed"] == {"status": bp.STATUS_NOT_COMPARABLE}


def test_a_cause_the_rows_cannot_settle_is_shown_not_judged():
    """Whether a factor was missing is a fact about the case, not in the
    row. The replay takes it as recorded; the tool shows every such cause so
    a reader can see how much of the record was never compared."""
    record = _hidden_break("missing_factor:score")
    assert bp.recheck_rows(record.rows, record.identity, record.profile)["ok"] is True
    result = record.verdict()
    assert result["verdict"] == vp.CONSISTENT
    assert result["comparability"]["by_cause"] == {"missing_factor:score": 1}
    assert "  ? 1 not compared: missing_factor:score" in vp.report(result)


# --- an entry the rule could not have written --------------------------------

def _malformed(change):
    record = _with_a_break()
    forged = copy.deepcopy(record.rows)
    change(record.entry(forged, 2))
    forged = _seal(forged)
    return record, forged, bp.recheck_rows(forged, record.identity, record.profile)


def test_an_entry_missing_a_band_is_reported_not_a_crash():
    record, forged, replay = _malformed(lambda entry: entry["bands"].pop("debt"))
    assert replay["ok"] is False
    assert replay["mismatches"][0] == {
        "hash": forged[2]["current_hash"], "fields": ["bands"],
        "recorded": {"bands": {"score": 2}},
        "recomputed": {"bands": bp.ENTRY_NOT_ONE_THE_RULE_WRITES}}
    result = record.verdict(forged)
    assert result["verdict"] == vp.INCONSISTENT and result["reason"].startswith("replay:")


def test_bands_the_rule_does_not_write_are_reported():
    for change in (lambda e: e.update(bands=None),
                   lambda e: e["bands"].update(score=99),
                   lambda e: e["bands"].update(score=-1),
                   lambda e: e["bands"].update(score=True),
                   lambda e: e["bands"].update(score=1.5),
                   lambda e: e["bands"].update(income=1)):
        _, _, replay = _malformed(change)
        assert replay["mismatches"][0]["fields"] == ["bands"]


def test_an_outcome_that_is_neither_is_reported_and_sets_no_precedent():
    record, forged, replay = _malformed(lambda entry: entry.update(outcome="waived"))
    assert replay["mismatches"][0]["fields"] == ["outcome"]
    # the next decision was recorded against a pool that counted the forged
    # row; the replay does not, so it is named too
    assert [m["hash"] for m in replay["mismatches"]] == [
        forged[2]["current_hash"], forged[3]["current_hash"]]
    assert replay["mismatches"][1]["fields"] == ["pool_size"]


# --- a statement is about one pinned lens ------------------------------------

def test_a_statement_about_another_version_does_not_verify_under_this_one():
    """Versions 1.0 and 2.0 of a lens are both inserted. A decision is
    screened by 2.0 only and is a break under it. The signer makes that
    person's statement from the 2.0 entries and stamps it with the 1.0
    content hash. A verifier who pinned 1.0 must not be told it verifies."""
    import equal_footing as ef
    one, two = Record(version="1.0"), Record(version="2.0")
    two.rows = _seal([one.rows[0], dict(two.rows[0], id=2)])
    two.decide(MIDDLE, "approve")
    assert two.decide(STRONG, "deny")["status"] == bp.STATUS_BREAK_UNEXPLAINED
    rows, decision_hash = two.rows, two.rows[-1]["current_hash"]
    private, public = tc.generate_signing_keypair()

    statement = ef.build_statement(rows, decision_hash, two.identity, PROFILE,
                                   one.content_hash, private, public)
    assert statement["lens_identity"] == two.identity
    assert statement["lens_content_hash"] == one.content_hash

    pinned = ef.verify_statement(statement, rows, PROFILE, one.content_hash, public,
                                 lens_identity=one.identity)
    assert pinned["ok"] is False
    assert "lens identity is not the pinned one" in pinned["problems"]

    # the offline tool, holding the 1.0 lens file: 1.0 was sealed and its
    # (empty) record replays, so the statement is the only thing wrong
    result = one.verdict(rows, statement=statement, signer_pub=public)
    assert result["sealed"]["ok"] is True and result["replay"]["ok"] is True
    assert result["reasons"] == ["statement: lens identity is not the pinned one"]
    assert result["verdict"] == vp.INCONSISTENT


# --- a value that is not a finite number is no value -------------------------

def test_a_nan_or_infinite_factor_value_is_not_banded():
    """NaN compares false with every cut, so a bisect put it in the top
    band and the case became binding precedent."""
    for bad in (float("nan"), float("inf"), float("-inf")):
        bands, why = bp.bands_for({"score": bad, "debt": 5}, PROFILE)
        assert bands is None and why == "missing_factor:score", bad
        record = Record()
        entry = record.decide({"score": bad, "debt": 5}, "approve")
        assert entry == bp.not_comparable("missing_factor:score", 0)
    assert bp.bands_for({"score": 10 ** 400, "debt": 5}, PROFILE)[0] == {"debt": 0, "score": 3}


def test_a_factor_list_cannot_be_cut_at_nan_or_infinity():
    for cuts in ([10, float("nan")], [float("nan")], [10, float("inf")],
                 [float("-inf"), 10]):
        profile = copy.deepcopy(PROFILE)
        profile["factors"]["score"]["bands"] = cuts
        assert any("finite numbers" in v for v in bp.profile_violations(profile)), cuts


# --- the replay's pool is the rule's, not the record's -----------------------

def test_a_forged_binding_is_not_taken_as_precedent_for_the_rows_after_it():
    """An unexplained exception does not bind. A writer seals it as binding
    and the next decision is then judged against it. The replay reports the
    forged row and, because its own pool holds what the rule gives, the row
    that was judged against the forgery as well."""
    record = Record()
    record.decide(MIDDLE, "deny")
    forged = record.decide(WEAK, "approve", forge=lambda entry: dict(entry, binding=True))
    assert forged["status"] == bp.STATUS_EXCEPTION_UNEXPLAINED
    after = record.decide(WEAK, "deny")
    assert after["status"] == bp.STATUS_BREAK_UNEXPLAINED     # judged against the forgery

    replay = bp.recheck_rows(record.rows, record.identity, record.profile)
    assert [m["hash"] for m in replay["mismatches"]] == [
        record.rows[2]["current_hash"], record.rows[3]["current_hash"]]
    assert replay["mismatches"][0]["fields"] == ["binding"]
    assert replay["mismatches"][1]["recomputed"]["status"] == bp.STATUS_CONSISTENT


# --- found by the retest of the fixes above ----------------------------------

def test_an_entry_on_a_row_that_is_not_a_decision_is_not_read():
    """On any row but a decision, decision_output is outside what the hash
    covers. A forged, sealed "consistent" must not be explained away by an
    unhashed entry planted on an earlier row of another kind."""
    record = Record()
    record.decide(MIDDLE, "deny")
    record.rows.append({"id": 3, "record_kind": "cassette_binding",
                        "cassette_version": "mortgage-1", "cassette_hash": "c" * 64,
                        "data": {}})
    record.rows = _seal(record.rows)
    record.decide(WEAK, "approve", forge=lambda entry: dict(
        entry, status=bp.STATUS_CONSISTENT, binding=True, against=[], against_count=0,
        pool_size=2))
    assert record.verdict()["verdict"] == vp.INCONSISTENT

    doctored = copy.deepcopy(record.rows)
    doctored[2]["decision_output"] = {bp.OUTPUT_KEY: {record.identity: {
        "bands": {"debt": 2, "score": 0}, "outcome": bp.OUTCOME_FAVOURABLE, "pool_size": 1,
        "against": [doctored[1]["current_hash"]], "against_count": 1,
        "status": bp.STATUS_EXCEPTION_ACKNOWLEDGED, "binding": True,
        "reason": "policy_bar_lowered", "reviewer": "anyone"}}}
    assert tc.verify_rows(doctored) is None           # that column is not hashed there
    assert bp.entry_of_row(doctored[2], record.identity) is None
    assert record.verdict(doctored)["verdict"] == vp.INCONSISTENT


def test_a_row_that_names_the_lens_but_seals_no_entry_is_reported():
    """The lens floor counts a row as screened when the lens is named. A
    writer that names it and seals nothing in its place has hidden the
    decision from every comparison."""
    for nothing in (None, "x", [], 0, False):
        record = Record()
        record.decide(MIDDLE, "approve")
        record.decide(STRONG, "deny", forge=lambda entry, nothing=nothing: nothing)
        record.decide(WEAK, "deny")
        assert tc.verify_rows(record.rows) is None
        replay = bp.recheck_rows(record.rows, record.identity, record.profile)
        assert replay["ok"] is False, nothing
        assert replay["mismatches"][0]["hash"] == record.rows[2]["current_hash"]
        assert replay["mismatches"][0]["fields"] == ["entry"]
        assert record.verdict()["verdict"] == vp.INCONSISTENT


def test_a_row_another_lens_screened_is_not_this_lenses_business():
    record = _with_a_break()
    rows = copy.deepcopy(record.rows)
    rows.append(dict(rows[1], id=5, input_data={"episode_id": "other"},
                     decision_output={"approved": True,
                                      bp.OUTPUT_KEY: {"regulatory:cfpb-ecoa-reg-b:1.0.0": None}}))
    assert bp.recheck_rows(_seal(rows), record.identity, record.profile)["ok"] is True


def test_a_copied_review_is_not_accepted_on_a_row_whose_input_names_no_one():
    """The row's own hashed input is what a signature is held to. When that
    input names no episode, the entry's word for whose review it was is not
    a substitute."""
    record, _ = _reviewed()
    for nameless in ({}, {"episode_id": None}, {"case": "second"}, [], "second", None):
        forged = copy.deepcopy(record.rows)
        forged[3]["input_data"] = nameless
        copied = dict(record.entry(forged, 2), pool_size=record.entry(forged, 3)["pool_size"])
        forged[3]["decision_output"][bp.OUTPUT_KEY][record.identity] = copied
        forged = _seal(forged)
        replay = bp.recheck_rows(forged, record.identity, record.profile)
        assert replay["ok"] is False, nameless
        assert replay["mismatches"][0]["recomputed"]["status"] == bp.STATUS_BREAK_UNEXPLAINED


def test_a_statement_checked_under_another_counterparty_is_refused_not_raised():
    """A verifier who pinned another counterparty's lens identity (same lens
    name and version) is told the statement does not verify. The check
    answers with problems; it does not raise, and it does not pass."""
    import equal_footing as ef
    record = Record()
    record.decide(MIDDLE, "approve")
    assert record.decide(STRONG, "deny")["status"] == bp.STATUS_BREAK_UNEXPLAINED
    private, public = tc.generate_signing_keypair()
    statement = ef.build_statement(record.rows, record.rows[-1]["current_hash"],
                                   record.identity, PROFILE, record.content_hash,
                                   private, public)
    assert ef.verify_statement(statement, record.rows, PROFILE, record.content_hash, public,
                               lens_identity=record.identity) == {"ok": True, "problems": []}

    elsewhere = Record(dict(PROFILE, counterparty_id="borealis_bank")).identity
    assert bp.counterparty_of(elsewhere) == "borealis_bank"
    pinned = ef.verify_statement(statement, record.rows, PROFILE, record.content_hash, public,
                                 lens_identity=elsewhere)
    assert pinned["ok"] is False
    assert "lens identity is not the pinned one" in pinned["problems"]

    renamed = ef.verify_statement(dict(statement, lens_identity=elsewhere), record.rows,
                                  PROFILE, record.content_hash, public,
                                  lens_identity=record.identity)
    assert renamed["ok"] is False
    assert "signature does not verify under the pinned key" in renamed["problems"]


@pytest.mark.parametrize("name, version", [
    ("mortgage:precedent", "1.0"), ("mortgage_precedent", "2026:1")])
def test_a_lens_whose_name_or_version_holds_the_separator_is_refused(name, version):
    """':' separates the parts of a lens identity. A lens with one inside
    its name or version would run and seal entries under an identity the
    replay cannot read, so the record could never be checked. It is refused
    at validation, before it screens anything."""
    lens = bp.BindingPrecedentLens(name=name, version=version, profile=copy.deepcopy(PROFILE),
                                   precedent_source=lambda limit: [],
                                   regulation="reg", authority="test")
    with pytest.raises(Exception, match="failed validation"):
        validate_regulatory_cassette(lens)


@pytest.mark.parametrize("change", [
    lambda p: p.pop("counterparty_id"), lambda p: p.update(counterparty_id=None)])
def test_the_replay_refuses_an_identity_that_names_no_counterparty(change):
    """A profile naming no counterparty and an identity naming none agree
    with each other, and are still refused: since counterparty scoping no
    lens has an unscoped identity, so there is no pool to replay."""
    record = Record()
    record.decide(MIDDLE, "approve")
    profile = copy.deepcopy(PROFILE)
    change(profile)
    with pytest.raises(ValueError, match="does not name"):
        bp.recheck_rows(record.rows, "regulatory:mortgage_precedent:1.0", profile)


def test_a_statement_checked_under_another_counterparty_that_also_screened_it_is_refused():
    """A deck holding both counterparties' lenses seals an entry under each
    identity in the same row. Checked under the other counterparty's pinned
    identity (with this counterparty's profile), the statement is refused
    with problems; the check does not raise."""
    import equal_footing as ef
    record = Record()
    record.decide(MIDDLE, "approve")
    record.decide(STRONG, "deny")
    elsewhere = Record(dict(PROFILE, counterparty_id="borealis_bank")).identity
    rows = copy.deepcopy(record.rows)
    for row in rows:
        entries = (row.get("decision_output") or {}).get(bp.OUTPUT_KEY)
        if entries:
            entries[elsewhere] = copy.deepcopy(entries[record.identity])
    # not re-sealed: re-sealing would move the hashes the entries cite, and
    # the links this check reads are unchanged
    private, public = tc.generate_signing_keypair()
    statement = ef.build_statement(rows, rows[-1]["current_hash"], record.identity, PROFILE,
                                   record.content_hash, private, public)
    result = ef.verify_statement(statement, rows, PROFILE, record.content_hash, public,
                                 lens_identity=elsewhere)
    assert result["ok"] is False
    assert "lens identity is not the pinned one" in result["problems"]
    assert any(p.startswith("cannot be recomputed from the rows") for p in result["problems"])


def test_a_row_that_names_no_kind_is_not_read_as_a_decision_by_the_tool():
    """Dropping a decision row's record_kind and re-sealing leaves every hash
    recomputing: a row with no kind hashes as a base row, whose hash does not
    cover the decision columns. The replay defaults a missing kind to a
    decision (the ledger's own decision read path names none), so the tool
    refuses an export with such a row instead of reading it."""
    record = Record()
    record.decide(MIDDLE, "approve")
    record.decide(STRONG, "deny")
    rows = copy.deepcopy(record.rows)
    del rows[-1]["record_kind"]
    rows = _seal(rows)
    assert tc.verify_rows(rows) is None
    result = record.verdict(rows)
    assert result["verdict"] == vp.INCONSISTENT
    assert "names no record_kind" in str(result["reason"])


def test_a_statement_that_cannot_be_checked_is_a_verdict_not_a_traceback():
    """A doctored export with a number where a cited row's hash belongs."""
    import equal_footing as ef
    record = Record()
    record.decide(MIDDLE, "approve")
    record.decide(STRONG, "deny")
    private, public = tc.generate_signing_keypair()
    statement = ef.build_statement(record.rows, record.rows[-1]["current_hash"],
                                   record.identity, record.profile, record.content_hash,
                                   private, public)
    assert record.verdict(statement=statement, signer_pub=public)["verdict"] == vp.CONSISTENT

    doctored = copy.deepcopy(record.rows)
    doctored[1]["current_hash"] = 5
    record.entry(doctored, 2)["against"] = [5]
    result = record.verdict(doctored, statement=statement, signer_pub=public)
    assert result["verdict"] == vp.INCONSISTENT
    assert result["statement"]["ok"] is False
    assert result["reason"].startswith("rows:")           # the rows failed first
