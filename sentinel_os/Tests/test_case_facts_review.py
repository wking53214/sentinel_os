"""The AI reviewer that is shown the facts (regulatory_cassettes/case_facts_review.py).

Real UAI-2 and a real ledger. The provider is a stand-in on this machine that speaks the Anthropic wire format and keeps
every byte it was sent, so what leaves is read off the wire and not off the code. No real model is called.

Run: pytest Tests/test_case_facts_review.py -q
"""
import dataclasses
import json
import sys
import threading
import types
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
import uai

import sentinel_worker as sw
from cassette_forensics import compute_cassette_code_hash
from cassettes.mortgage_cassette import MortgageCassette
from governance.ledger_postgres import jsonb_unfaithful
from governance_harness import GovernanceHarness
from regulatory_cassette_interface import DecisionMaterial
from regulatory_cassettes import case_facts_review as cf

PG_CONFIG = {"postgres_host": "localhost", "postgres_port": 5432, "postgres_db": "iceberg",
             "postgres_user": "iceberg", "postgres_password": "iceberg", "claude_api_key": None}
FIELDS = ("requested.amount", "outcome.outcome", "input.dti_ratio", "reasons")
MODEL = "stand-in-model"

# The label names one code hash, as for the shipped lenses in test_cassette_version_labels.py. When this fails, give
# the lens a new LENS_VERSION and record the new pair here.
RECORDED = ("1.1.0", "76e2325a1fbf427737057a74421cbb79ad456de13134ce1afb7daa9746b81560")


class StubDecider:
    def safety_check(self, action, details):
        return {"safe": True, "reasoning": "stub", "model_identity": "stub", "cost": None}


def answer(verdict="pass", reasons=(), **extra):
    return json.dumps({"verdict": verdict, "reasons": list(reasons), "evidence": {}, "escalate": False, **extra})


class Provider:
    def __init__(self):
        self.sent, self.says, self.status = [], answer(), 200
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                outer.sent.append(self.rfile.read(int(self.headers["Content-Length"])).decode())
                body = json.dumps({"id": "msg_1", "model": MODEL + "-reported", "stop_reason": "end_turn",
                                   "usage": {"input_tokens": 1, "output_tokens": 1},
                                   "content": [{"type": "text", "text": outer.says}]}).encode()
                self.send_response(outer.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True).start()

    def connect(self, **kw):
        return uai.connect("anthropic", MODEL, environ={"ANTHROPIC_API_KEY": "test-key-not-real"}, base_url=self.url, **kw)


@pytest.fixture
def provider():
    stand_in = Provider()
    yield stand_in
    stand_in.server.shutdown()
    stand_in.server.server_close()


def case(denied=True, **inputs):
    fields = {"dti_ratio": 0.43, "applicant_name": "Jordan Example", "zip_code": "43215", **inputs}
    return DecisionMaterial(
        subject_id="CASE-77", domain="mortgage", reasons=("Debt-to-income ratio too high",), input_fields=fields,
        mismatched_fields=("outcome",) if denied else (), outcome={"outcome": "denied" if denied else "approved"},
        source="test", requested={"outcome": "approved", "amount": 300000.0})


def test_the_version_label_names_one_code_hash(provider):
    lens = cf.CaseFactsReviewLens(provider.connect(), FIELDS)
    assert (cf.LENS_VERSION, compute_cassette_code_hash(lens)) == RECORDED


def test_only_the_listed_fields_leave(provider):
    entry = cf.CaseFactsReviewLens(provider.connect(), FIELDS).annotate(case())
    [body] = provider.sent
    for shown in ("300000.0", "0.43", "denied", "Debt-to-income ratio too high"):
        assert shown in body, shown
    for kept in ("CASE-77", "Jordan", "applicant_name", "43215", "zip", "mortgage"):
        assert kept not in body, kept
    assert entry["status"] == cf.STATUS_NO_CONCERN and entry["model_reported"] == MODEL + "-reported"
    assert entry["fields"] == sorted(FIELDS)
    assert not any(value in json.dumps(entry) for value in ("300000", "0.43", "too high"))


def test_a_case_that_got_what_it_asked_for_is_not_sent(provider):
    lens = cf.CaseFactsReviewLens(provider.connect(), FIELDS)
    assert lens.annotate(case(denied=False))["status"] == cf.STATUS_NOT_ASKED
    assert lens.review(case(denied=False)) == [] and provider.sent == []


@pytest.mark.parametrize("says, status", [
    (answer("pass"), cf.STATUS_NO_CONCERN),
    (answer("retry", ["the ratio is under the stated limit"]), cf.STATUS_CONCERN),
    (answer("terminal_breach", ["no"]), cf.STATUS_CONCERN),
    (answer("pass", escalate=True), cf.STATUS_CONCERN),
    (answer("pass", approved=True), cf.STATUS_FAILED),
    ("Looks fine to me, pass.", cf.STATUS_FAILED),
    ("```json\n" + answer("pass") + "\n```", cf.STATUS_FAILED),
    (answer("approve"), cf.STATUS_FAILED),
])
@pytest.mark.parametrize("action", ["flag", "block"])
def test_anything_but_a_clean_pass_is_a_finding(provider, says, status, action):
    provider.says = says
    lens = cf.CaseFactsReviewLens(provider.connect(), FIELDS, action)
    assert lens.annotate(case())["status"] == status
    found = [(f.classification, f.action) for f in lens.review(case())]
    assert found == ([] if status == cf.STATUS_NO_CONCERN else [(status, action)])
    assert len(provider.sent) == 1                       # one decision is one question


@pytest.mark.parametrize("says", [
    answer("pass", ["a\u0000b"]), answer("retry", ["a\u0000b"]), answer("retry", ["\u001b[2Jok"]),
    answer("retry", ["\u202edevorppa"])])
def test_an_answer_that_does_not_print_is_a_failed_review(provider, says):
    provider.says = says
    [finding] = cf.CaseFactsReviewLens(provider.connect(), FIELDS).review(case())
    assert (finding.classification, finding.evidence["because"]) == (cf.STATUS_FAILED, "unprintable_answer")
    assert jsonb_unfaithful(finding.evidence) is None


def test_a_model_name_that_does_not_print_is_a_failed_review(provider, monkeypatch):
    lens = cf.CaseFactsReviewLens(provider.connect(), FIELDS)
    monkeypatch.setattr(sys.modules[__name__], "MODEL", "m\u0000")            # the stand-in reports this one
    [finding] = lens.review(case())
    assert finding.evidence["because"] == "unprintable_answer" and jsonb_unfaithful(finding.evidence) is None


@pytest.mark.parametrize("requested", [{"amount": 300000.0}, None])
def test_a_denial_nobody_wrote_a_request_for_is_reviewed(provider, requested):
    unnamed = dataclasses.replace(case(), requested=requested, mismatched_fields=())
    lens = cf.CaseFactsReviewLens(provider.connect(), ("outcome.outcome", "reasons"))
    assert lens.annotate(unnamed)["status"] == cf.STATUS_NO_CONCERN and len(provider.sent) == 1


def test_two_threads_sharing_one_lens_keep_their_own_answers(provider):
    lens = cf.CaseFactsReviewLens(provider.connect(), FIELDS)
    provider.says = answer("retry", ["look"])
    lens.annotate(case())
    provider.says = answer("pass")
    other = threading.Thread(target=lens.annotate, args=(case(dti_ratio=0.2),))
    other.start()
    other.join()
    assert [f.classification for f in lens.review(case())] == [cf.STATUS_CONCERN] and len(provider.sent) == 2


def test_a_changed_reader_is_a_new_lens(provider, monkeypatch):
    before = cf.CaseFactsReviewLens(provider.connect(), FIELDS).get_config().version
    monkeypatch.setattr(cf, "_source_hash", lambda *packages: "another release")
    assert cf.CaseFactsReviewLens(provider.connect(), FIELDS).get_config().version != before


def test_a_provider_that_is_down_or_refuses_is_a_finding_without_its_text(provider):
    lens = cf.CaseFactsReviewLens(provider.connect(timeout_s=2), FIELDS)
    provider.status = 500
    [finding] = lens.review(case())
    assert finding.classification == cf.STATUS_FAILED and finding.evidence["because"] == "Refused:provider"
    provider.server.shutdown()
    provider.server.server_close()
    assert lens.review(case(dti_ratio=0.44))[0].classification == cf.STATUS_FAILED


@pytest.mark.parametrize("inputs", [{"dti_ratio": None}, {"dti_ratio": {"applicant_name": "Jordan"}}, {"dti_ratio": [1]}])
def test_a_missing_or_nested_listed_field_is_flagged_and_nothing_is_sent(provider, inputs):
    [finding] = cf.CaseFactsReviewLens(provider.connect(), FIELDS).review(case(**inputs))
    assert finding.evidence["because"] == "missing:input.dti_ratio" and finding.evidence["sent"] is False
    assert provider.sent == []


@pytest.mark.parametrize("name", [
    "input.applicant_race", "input.age", "input.sex", "input.zip_code", "input.last_name", "requested.postal_code",
    "input.ethnicity", "input.date_of_birth", "input.ssn", "input.applicant_name", "input.property_address",
    "input.citizenship", "input.postcode", "input.disability_status", "input.social_security_number",
    "input", "input.", "dti_ratio", "attributes.dti_ratio", "input.DTI"])
def test_a_protected_or_unaddressed_field_is_refused(provider, name):
    with pytest.raises(ValueError):
        cf.CaseFactsReviewLens(provider.connect(), ("reasons", name))


def test_a_changed_case_is_asked_again(provider):
    lens = cf.CaseFactsReviewLens(provider.connect(), FIELDS)
    lens.annotate(case())
    provider.says = answer("retry", ["look"])
    assert lens.review(case(dti_ratio=0.2))[0].classification == cf.STATUS_CONCERN
    assert len(provider.sent) == 2 and lens._connection.log.records == []


@pytest.fixture
def run(test_ledger, provider, monkeypatch):
    real = uai.connect
    monkeypatch.setattr(uai, "connect", lambda *a, **kw: real(*a, base_url=provider.url, **kw))
    monkeypatch.setenv("SENTINEL_AI_REVIEW_FIELDS", ",".join(FIELDS))
    monkeypatch.setenv("UAI_PROVIDER", "anthropic")
    monkeypatch.setenv("UAI_MODEL", MODEL)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")
    harnesses = []

    def go(outcome="denied"):
        cassette = MortgageCassette()
        harness = GovernanceHarness(PG_CONFIG, cassette)
        harnesses.append(harness)
        harness.decider = StubDecider()
        harness.regulatory_deck = sw._regulatory_deck_from_env(
            harness.ledger, None, "mortgage", connection_lenses=sw._connection_lenses_from_env())
        episode, issues = sw._payload_to_episode(cassette, {
            "episode_id": "CASE-77", "requested": {"outcome": "approved", "amount": 300000.0},
            "actual": {"outcome": outcome, "amount": 300000.0 if outcome == "approved" else 0.0},
            "outcome_reasons": ["Debt-to-income ratio is over the published limit for this loan"],
            "attributes": {"dti_ratio": 0.43}})
        result = harness.process(episode, issues)
        row = harness.ledger.get_decisions(limit=1)[0]
        assert harness.ledger.verify_chain()["ok"] is True
        return result, row
    yield go
    for harness in harnesses:
        harness.shutdown()


def test_the_worker_asks_once_flags_and_seals_the_answer(run, provider):
    provider.says = answer("retry", ["the ratio shown is at the limit, not over it"])
    result, row = run()
    assert result["decision_recorded"] and not result["governance_blocked"] and len(provider.sent) == 1
    assert [f["classification"] for f in result["regulatory_findings"]] == [cf.STATUS_CONCERN]
    [entry] = row["output"]["live_lenses"].values()
    assert entry["reasons"] == ["the ratio shown is at the limit, not over it"] and entry["sent"] is True


def test_the_worker_can_be_told_to_withhold_the_action(run, provider, monkeypatch):
    monkeypatch.setenv("SENTINEL_AI_REVIEW_ON_CONCERN", "block")
    provider.says = "no answer at all"
    result, row = run()
    assert result["governance_blocked"] and result["decision_recorded"]
    assert row["output"]["approved"] is False


def test_a_pass_cannot_overrule_the_governor(run, provider, monkeypatch):
    monkeypatch.setattr(StubDecider, "safety_check", lambda self, action, details: {
        "safe": False, "reasoning": "no", "model_identity": "stub", "cost": None})
    result, row = run()
    assert len(provider.sent) == 1 and result["governance_blocked"] and row["output"]["approved"] is False


def test_an_approval_is_recorded_as_not_asked(run, provider):
    result, row = run("approved")
    [entry] = row["output"]["live_lenses"].values()
    assert provider.sent == [] and result["decision_recorded"] and entry["status"] == cf.STATUS_NOT_ASKED


def test_it_is_off_by_default_and_refuses_half_a_configuration(monkeypatch):
    for name in ("SENTINEL_AI_REVIEW_FIELDS", "SENTINEL_AI_REVIEW_ON_CONCERN", "UAI_PROVIDER", "UAI_MODEL",
                 "UAI_ANTHROPIC_API_KEY", "ANTHROPIC_API_KEY", "SENTINEL_HERALD_KEYS", "SENTINEL_HERALD_FACTORS"):
        monkeypatch.delenv(name, raising=False)
    assert sw._connection_lenses_from_env() == []
    monkeypatch.setenv("UAI_PROVIDER", "anthropic")
    with pytest.raises(ValueError, match="without SENTINEL_AI_REVIEW_FIELDS"):
        sw._connection_lenses_from_env()
    monkeypatch.setenv("SENTINEL_AI_REVIEW_FIELDS", "reasons")
    with pytest.raises(ValueError, match="model name"):
        sw._connection_lenses_from_env()
    monkeypatch.setenv("UAI_MODEL", MODEL)
    with pytest.raises(ValueError, match="no key for anthropic"):
        sw._connection_lenses_from_env()
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key-not-real")
    monkeypatch.setenv("SENTINEL_AI_REVIEW_ON_CONCERN", "approve")
    with pytest.raises(ValueError, match="not 'approve'"):
        sw._connection_lenses_from_env()


def test_a_missing_package_says_what_to_install(monkeypatch):
    import sys
    monkeypatch.setenv("SENTINEL_AI_REVIEW_FIELDS", "reasons")
    monkeypatch.setitem(sys.modules, "uai", None)
    with pytest.raises(RuntimeError, match="requirements-connections.txt"):
        sw._connection_lenses_from_env()


@pytest.mark.parametrize("answer_given", [
    None, types.SimpleNamespace(verdict="pass", reasons=None), types.SimpleNamespace(verdict=None, reasons=[]),
    types.SimpleNamespace(verdict="retry", reasons=[7])])
def test_an_answer_of_the_wrong_shape_is_a_failed_review_and_not_a_lost_decision(provider, answer_given):
    lens = cf.CaseFactsReviewLens(provider.connect(), FIELDS)
    lens._judge = lambda *_: answer_given
    [finding] = lens.review(case())
    assert finding.classification == cf.STATUS_FAILED and finding.evidence["sent"] is True


def test_the_whole_review_has_one_limit(provider, monkeypatch):
    monkeypatch.setattr(cf, "CALL_LIMIT_S", 0.2)
    lens = cf.CaseFactsReviewLens(provider.connect(), FIELDS)
    lens._judge = lambda *_: threading.Event().wait(3)
    assert lens.annotate(case())["because"] == "TimeoutError"
