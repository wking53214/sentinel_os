"""A letter leaves only as written, for the decision in force, with a grant for that exact text (letter_release.py).

Real ledger, real ZTS, real Enforcer. See letter_kit.py for the stand-ins.

Run: pytest Tests/test_letter_release.py -q
"""
import psycopg2
import pytest
from psycopg2.extras import Json

import letter_release as lr
from cassettes.mortgage_cassette import MortgageCassette
from governance.authorized_by_attestation import STATUS_OK
from governance_harness import GovernanceHarness
from letter_kit import SENDER, build_tower, mint
from sentinel_worker import _payload_to_episode
from twin_custody import recompute_current_hash

PG_CONFIG = {"postgres_host": "localhost", "postgres_port": 5432, "postgres_db": "iceberg",
             "postgres_user": "iceberg", "postgres_password": "iceberg", "claude_api_key": None}
REASON = "Debt-to-income ratio of 48.2% is above the 43% maximum for this program"
LETTER = f"The application dated October 2, 2026 was denied.\nReason for the decision: {REASON}."


class StubDecider:
    safe = True

    def safety_check(self, action, details):
        return {"safe": self.safe, "reasoning": "stub", "model_identity": "stub", "cost": None}


def episode(outcome="denied", reason=REASON, case="L-1"):
    return _payload_to_episode(MortgageCassette(), {
        "episode_id": case, "requested": {"outcome": "approved", "rate": 6.5},
        "actual": {"outcome": outcome, "rate": 6.5}, "outcome_reasons": [reason], "attributes": {}})


@pytest.fixture
def harness(test_ledger):
    made = GovernanceHarness(PG_CONFIG, MortgageCassette(), service_identity="sentinel_worker:mortgage")
    made.decider = StubDecider()
    yield made
    made.shutdown()


@pytest.fixture
def mailed():
    return []


@pytest.fixture
def send(harness, tmp_path, mailed):
    tower = build_tower(tmp_path, mailed)

    def go(letter=LETTER, about=None, approve=lambda checked, candidate: mint(candidate), using=None):
        return lr.release_letter(harness.ledger, using or tower, about or episode()[0], letter, SENDER, "letter-1", approve)
    return go


def decide(harness, **kw):
    about, issues = episode(**kw)
    assert harness.process(about, issues)["decision_recorded"]
    return about


def refused(code, call, *args, **kw):
    with pytest.raises(lr.LetterRefused) as caught:
        call(*args, **kw)
    assert caught.value.code == code


def test_an_approved_letter_leaves_exactly_as_written(harness, send, mailed):
    decide(harness)
    shown = []
    result = send(approve=lambda checked, candidate: (shown.append(checked), mint(candidate))[1])
    assert result.released and mailed == [LETTER]
    assert shown == [result.checked] and result.checked.decision_hash == harness.ledger.latest_episode_decision_hash("L-1")
    assert result.checked.decision_hash in result.checked.scope


@pytest.mark.parametrize("approve", [
    lambda checked, candidate: None,
    lambda checked, candidate: b"yes, send it",
    lambda checked, candidate: mint(candidate, key=b"someone else's key"),
    lambda checked, candidate: mint(candidate, evidence_sha256="0" * 64),        # a grant for other words
    lambda checked, candidate: mint(candidate, target_id="sentinel:mortgage:another-decision"),
])
def test_without_a_grant_for_these_words_and_this_decision_nothing_leaves(harness, send, mailed, approve):
    decide(harness)
    result = send(approve=approve)
    assert not result.released and mailed == [] and result.state == "denied"


def test_a_grant_works_once(harness, send, mailed):
    decide(harness)
    grants = []

    def reuse(checked, candidate):
        grants.append(grants[0] if grants else mint(candidate))
        return grants[-1]
    assert send(approve=reuse).released
    assert not send(approve=reuse).released and mailed == [LETTER]


def test_a_letter_zts_would_reword_is_refused_before_anybody_is_asked(harness, send, mailed):
    decide(harness)
    asked = []
    result = send(letter=f"Thank you for applying. We are unable to approve this.\n{REASON}.",
                  approve=lambda *a: asked.append(a))
    assert not result.released and result.reason == lr.WOULD_BE_CHANGED and mailed == asked == []


def test_a_letter_must_match_the_decision_in_force(harness, send, mailed):
    refused(lr.NO_DECISION, send)
    decide(harness)
    refused(lr.REASON_MISSING, send, letter="The application was denied.")
    refused(lr.REASON_MISSING, send, letter=LETTER.replace("48.2%", "58.2%"))
    refused(lr.OTHER_EPISODE, send, letter=LETTER.replace("48.2", "44.0"), about=episode(reason=REASON.replace("48.2", "44.0"))[0])
    assert mailed == []


def test_a_recorded_reason_may_wrap_onto_the_next_line(harness, send, mailed):
    decide(harness)
    letter = LETTER.replace("is above the", "is above\nthe")
    assert send(letter=letter).released and mailed == [letter]


def test_a_withheld_decision_sends_no_letter(harness, send, mailed, monkeypatch):
    monkeypatch.setattr(StubDecider, "safe", False)
    decide(harness)
    refused(lr.WITHHELD, send)
    assert mailed == []


def test_a_decision_corrected_while_the_approver_was_reading_is_not_announced(harness, send, mailed):
    decide(harness)

    def slow(checked, candidate):
        about, issues = episode(reason=REASON.replace("48.2", "44.0"))
        harness.process(about, issues, replaces_hash=checked.decision_hash)
        return mint(candidate)
    result = send(approve=slow)
    assert not result.released and result.reason == lr.DECISION_CHANGED and mailed == []


def _insert_forged(harness, **changed):
    """A newer row for this episode, written by somebody who can insert but holds no key: real content, a right hash,
    posing as a correction because the database refuses a second original."""
    row, status = harness.ledger.decision_in_force("L-1")
    assert status == STATUS_OK
    row = {**row, **changed, "id": row["id"] + 1, "previous_hash": row["current_hash"],
           "replaces_hash": row["current_hash"]}
    row["current_hash"] = recompute_current_hash(row)
    conn = psycopg2.connect(host="localhost", port=5432, dbname="iceberg", user="iceberg", password="iceberg")
    with conn, conn.cursor() as cursor:
        cursor.execute(f"INSERT INTO ledger_entries ({', '.join(row)}) VALUES ({', '.join(['%s'] * len(row))})",
                       [Json(value) if isinstance(value, (dict, list)) else value for value in row.values()])
    conn.close()
    assert harness.ledger.latest_episode_decision_hash("L-1") == row["current_hash"]


@pytest.mark.parametrize("change", [
    {"authorized_by": "somebody else"}, {"authorized_by_sig": None}, {"reason": "another reason"}])
def test_a_forged_newer_decision_is_not_announced(harness, send, mailed, change):
    decide(harness)
    _insert_forged(harness, **change)
    refused(lr.NOT_VERIFIED, send)
    assert mailed == []


@pytest.mark.parametrize("options", [
    {"require_enforcer": False}, {"require_enforcer": False, "release_gate": None}, {"release_sink": None}])
def test_a_tower_without_an_authority_or_a_destination_is_refused(harness, send, mailed, tmp_path, options):
    decide(harness)
    (tmp_path / "other").mkdir()
    refused(lr.NO_AUTHORITY, send, using=build_tower(tmp_path / "other", mailed, **options))
    assert mailed == []
