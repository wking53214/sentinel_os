"""
test_counted_rows -- a row somebody added with the database login alone changes nothing.

verify_chain always reported such a row. The programs that act on rows read it all the same: one
unsigned decision closed a real obligation for good, made a real job disappear as a duplicate, was
handed out with integrity_verified True, and became precedent. governance/counted_rows.py is the
one question they all ask now.

The attacker holds the restricted login and no key (_forge, _insert_as_the_writer), unless a test
says otherwise. Requires a live Postgres whose user may create databases.
"""
import json
import logging
import subprocess
import sys

import psycopg2
import pytest

import bar_proofs as bpf
import readable_json
import twin_custody as tc
from Tests.conftest import PG_CONFIG, before_the_link_check
from Tests.test_anchor_guard import _KEY, world  # noqa: F401  (fixture)
from Tests.test_bar_ledger_rows import PINNED, SIGNER, _entry
from Tests.test_signed_decisions import _decide, _insert, _rows, harness, verify_receipts  # noqa: F401  (fixture)
from Tests.test_signed_evidence import WHO, NOW, _forge, _insert_as_the_writer
from canonical_fields import OPTIONAL_HASHED_FIELDS
from cns.gate import subject_digest
from governance import authorized_by_attestation as att
from governance import counted_rows as cr
from governance import floor_policy as fp
from governance.ledger_postgres import BAR_PINNED_KEYS_ENV, GovernanceDecisionRecord, UnvouchedRowError
from loan_results import STATUS_NOT_COUNTED, STATUS_UNKNOWN_LOAN, LoanResult, decide, fetch_decisions
from obligation_supersession import (STATUS_UNRESOLVABLE, fetch_old_decision_rows, fetch_replacement_candidates,
                                     resolve_candidate)
from obligation_sweep import fetch_decision_materials
from sentinel_worker import EPISODE_UNVOUCHED, GovernanceHarnessJobAdapter

JOB = {"episode_id": "S-2", "requested": {"amount": 300000.0}, "actual": {"amount": 250000.0},
       "outcome_reasons": ["reduced based on updated appraisal value on file"]}


def _false_decision(world, episode_id="S-2", key=None, **columns):  # noqa: F811
    """A copy of the newest decision under another id, hashed and linked correctly. Unsigned, or signed by `key`."""
    open_ledger, run, _ = world
    rows = _rows(run)
    row = {**[r for r in rows if r["record_kind"] == "governance_decision"][-1], "authorized_by": None,
           "authorized_by_sig": None, "previous_hash": rows[-1]["current_hash"], **columns}
    row["input_data"] = {**row["input_data"], "episode_id": episode_id}
    row["subject_digest"] = subject_digest(row["input_data"])
    if key:
        row["authorized_by"] = "sentinel_worker:mortgage"
        row["authorized_by_sig"] = att.sign_authorized_by(
            row["authorized_by"], row["previous_hash"], row["record_kind"], key, tc.content_prehash_of(row))
    row["current_hash"] = tc.recompute_current_hash(row)
    return {**row, "id": _insert_as_the_writer(open_ledger.dbname, row)}


@pytest.fixture
def decided(world, harness):  # noqa: F811
    """A harness with one real decision, S-1, under a maturation rule."""
    started = harness()
    _decide(started, "S-1")
    return started


@pytest.fixture
def raw(world):  # noqa: F811
    conn = psycopg2.connect(**{**PG_CONFIG, "dbname": world[0].dbname})
    yield conn
    conn.close()


# -- decisions -----------------------------------------------------------------------------------

@pytest.mark.parametrize("key", [None, b"a key this ledger does not hold"])
def test_a_false_decision_is_not_read_and_not_built_on(world, decided, key, caplog):  # noqa: F811
    ledger = decided.ledger
    real = ledger.get_decisions(limit=1)[0]
    false = _false_decision(world, key=key)
    with caplog.at_level(logging.ERROR):
        assert [d["id"] for d in ledger.get_decisions(limit=1)] == [real["id"]]  # the real one takes its place
    assert f"row {false['id']} is not counted" in caplog.text
    assert [d["id"] for d in ledger.get_decisions(limit=None)] == [real["id"]]

    found = ledger.get_decision_with_cassette(false["id"])["cassette_proof"]
    assert found["integrity_verified"] is False and found["written_by_this_ledger"] is False
    found = ledger.get_decision_with_cassette(real["id"])["cassette_proof"]
    assert found["integrity_verified"] is True and found["written_by_this_ledger"] is True

    before = len(_rows(world[1]))
    with pytest.raises(UnvouchedRowError):
        ledger.record_human_selection(false["current_hash"], "concur", "ann", "fine")
    with pytest.raises(UnvouchedRowError):
        ledger.supersede_decision(false["id"], "ann", "appeal", {"approved": True})
    with pytest.raises(UnvouchedRowError):
        ledger.append_decision(GovernanceDecisionRecord(
            action_type="governance_decision", node="mortgage", cassette_version=real["cassette_version"],
            input_data={"episode_id": "S-3"}, policy_parameters={"t": 1}, reasoning="r", output={"approved": True},
            authorized_by="sentinel_worker:mortgage", replaces_hash=false["current_hash"]))
    assert len(_rows(world[1])) == before


def test_without_a_key_nothing_is_said_about_who_wrote_it(world, decided, monkeypatch):  # noqa: F811
    real = decided.ledger.get_decisions(limit=1)[0]["id"]
    monkeypatch.delenv(att.ENV_KEY)
    found = decided.ledger.get_decision_with_cassette(real)["cassette_proof"]
    assert found["integrity_verified"] is True and found["written_by_this_ledger"] is None


def test_a_real_job_does_not_vanish_behind_a_false_decision(world, decided):  # noqa: F811
    false = _false_decision(world)
    adapter = GovernanceHarnessJobAdapter(decided)
    result = adapter.process_call(JOB)
    assert result["error"] == EPISODE_UNVOUCHED and str(false["id"]) in result["detail"]
    assert adapter.process_call({**JOB, "episode_id": "S-1"})["error"] == "duplicate_sid"  # a real one still is
    with pytest.raises(UnvouchedRowError):
        decided.ledger.latest_episode_decision_hash("S-2")


def test_a_false_correction_does_not_replace_the_real_decision(world, decided):  # noqa: F811
    real = decided.ledger.latest_episode_decision_hash("S-1")
    _false_decision(world, "S-1", replaces_hash=real)
    assert decided.ledger.latest_episode_decision_hash("S-1") == real


def test_a_name_only_signature_does_not_fit_other_content(world, decided):  # noqa: F811
    """Rows were once signed over name, kind and place. That signature on other content in the same place holds."""
    _, run, _ = world
    rows = _rows(run)
    first = {**rows[-1], "id": None, "previous_hash": rows[-1]["current_hash"]}
    first["input_data"] = {**first["input_data"], "episode_id": "OLD"}
    first["subject_digest"] = subject_digest(first["input_data"])
    first["authorized_by_sig"] = att.sign_authorized_by(
        first["authorized_by"], first["previous_hash"], first["record_kind"], _KEY.encode())
    first["current_hash"] = tc.recompute_current_hash(first)
    _insert(run, first)
    copy = {**first, "reason": "other content", "input_data": {**first["input_data"], "episode_id": "COPY"}}
    copy["subject_digest"] = subject_digest(copy["input_data"])
    copy["current_hash"] = tc.recompute_current_hash(copy)
    with before_the_link_check(run):
        _insert_as_the_writer(world[0].dbname, copy)
    episodes = [d["input_data"]["episode_id"] for d in decided.ledger.get_decisions()]
    assert episodes == ["OLD", "S-1"]


def test_every_row_a_writer_names_is_signed_over_its_content(world, decided):  # noqa: F811
    ledger = decided.ledger
    ledger.record_human_selection(ledger.latest_episode_decision_hash("S-1"), "concur", "ann", "fine")
    ledger.record_reviewer_revocation("r:l:1", "bob", "ann")
    ledger.supersede_decision(ledger.get_decisions()[0]["id"], "ann", "appeal", {"approved": True})
    named = [r for r in _rows(world[1]) if r["authorized_by"]]
    assert len(named) > 5 and all(r["authorized_by_sig"].startswith("abv3.") for r in named)
    assert ledger.verify_chain()["ok"]


def test_a_signature_that_does_not_hold_counts_no_row(world, decided):  # noqa: F811
    """It names the key held here, and the signature itself is not that key's."""
    real = [r for r in _rows(world[1]) if r["record_kind"] == "governance_decision"][0]
    _false_decision(world, authorized_by=real["authorized_by"], authorized_by_sig=real["authorized_by_sig"])
    assert [d["input_data"]["episode_id"] for d in decided.ledger.get_decisions()] == ["S-1"]


def test_a_real_row_copied_under_another_hash_is_not_counted_twice(world, decided):  # noqa: F811
    ledger = decided.ledger
    ledger.record_human_selection(ledger.latest_episode_decision_hash("S-1"), "concur", "ann", "fine")
    with before_the_link_check(world[1]):
        _insert_as_the_writer(world[0].dbname, {**_rows(world[1])[-1], "current_hash": "c" * 64})
    assert len(ledger.get_human_selections()) == 1


def test_a_retired_key_signs_nothing_that_counts_after_the_current_one(world, decided, monkeypatch):  # noqa: F811
    """What it signed while it was in use goes on counting: that decision was made."""
    monkeypatch.setenv(att.ENV_KEY, "the-next-key-" + "n" * 32)
    monkeypatch.setenv(att.ENV_KEYS_RETIRED, _KEY)
    _decide(decided, "S-2")
    _false_decision(world, "S-3", key=_KEY.encode())
    ledger = decided.ledger
    enforced = ledger.record_floor_policy(fp.LENS_FLOOR, fp.LEVEL_ENFORCED, "ann") and _rows(world[1])[-1]["id"]
    _forge(world, "floor_policy", {"floor": fp.LENS_FLOOR, "level": fp.LEVEL_REPORT, "set_at": NOW.isoformat()},
           name="ann", key=_KEY.encode())
    assert [d["input_data"]["episode_id"] for d in ledger.get_decisions()] == ["S-2", "S-1"]
    assert ledger.floor_enforced_since(fp.LENS_FLOOR) == enforced
    assert ledger.episode_decision_exists("S-1")
    with pytest.raises(UnvouchedRowError):
        ledger.episode_decision_exists("S-3")


def test_a_false_correction_sets_the_real_one_aside(world, decided):  # noqa: F811
    """One row may replace a decision, and a false one holds that place. It was retried as a database fault."""
    _false_decision(world, "OTHER", replaces_hash=decided.ledger.latest_episode_decision_hash("S-1"))
    before = len(_rows(world[1]))
    answer = GovernanceHarnessJobAdapter(decided).process_call(
        {**JOB, "episode_id": "S-1", "actual": {"amount": 200000.0}, "correction": True})
    assert answer["error"] == EPISODE_UNVOUCHED and "stands where this decision goes" in answer["detail"]
    assert len(_rows(world[1])) == before


def test_a_false_score_does_not_take_a_run_off_the_list(world, decided):  # noqa: F811
    ledger = decided.ledger
    run = ledger.record_recommendation_shadow_run("k", "s", "d:n:1", {"a": 1}, {"b": 1}, "ann")
    _forge(world, "recommendation_shadow_score", {}, name="ann", shadow_run_hash=run["current_hash"])
    _forge(world, "recommendation_shadow_run", {"recommendation_kind": "k", "subject": "false"}, name="ann")
    assert [r["subject"] for r in ledger.get_unscored_shadow_runs()] == ["s"]
    ledger.record_recommendation_shadow_score(run["current_hash"], {"a": 1}, {"error": 0}, "ann")
    assert ledger.get_unscored_shadow_runs() == []


def test_a_false_decision_marker_does_not_stand_in_for_the_real_one(world, harness):  # noqa: F811
    ledger = world[0]()
    _forge(world, "decision_attestation", {"required_from": NOW.isoformat()})
    assert ledger.require_signed_decisions("sentinel_worker:mortgage") is True
    assert ledger.require_signed_decisions("sentinel_worker:mortgage") is False


@pytest.mark.parametrize("level_row_first", [True, False])
def test_false_rows_set_no_floor_for_an_honest_one(world, decided, level_row_first):  # noqa: F811
    """A false decision screened by a lens, and a false row that enforces the floor, and the next honest decision was
    reported as a breach."""
    real = [r for r in _rows(world[1]) if r["record_kind"] == "governance_decision"][0]

    def policy():
        _forge(world, "floor_policy", {"floor": fp.LENS_FLOOR, "level": fp.LEVEL_ENFORCED, "set_at": NOW.isoformat()},
               authorized_by="ann")
    if level_row_first:
        policy()
    _false_decision(world, "F", decision_output={**real["decision_output"], "live_lenses": {"regulatory:x:1": "ok"}})
    if not level_row_first:
        policy()
    _decide(decided, "S-2")
    honest = _rows(world[1])[-1]["id"]
    report = decided.ledger.verify_chain(mode="audit")
    assert not [v for v in report["violations"] + report.get("unscreened", []) if v.startswith(f"Entry {honest}:")]


def test_a_gutted_decision_is_called_the_same_by_both_verifiers(world, decided):  # noqa: F811
    """Its output taken out and the hash made right: the signature no longer holds, and the gate record is gone."""
    _decide(decided, "S-2")
    _, run, _ = world
    row = {**_rows(run)[-1], "decision_output": None}
    run("ALTER TABLE ledger_entries DISABLE TRIGGER USER")
    run("UPDATE ledger_entries SET decision_output = NULL, current_hash = %s WHERE id = %s",
        tc.recompute_current_hash(row), row["id"])
    kind = tc.verify_rows(_rows(run), att.attestation_keyset())
    first = [v for v in decided.ledger.verify_chain(mode="audit")["violations"] if v.startswith("Entry")][0]
    assert kind[:2] == (row["id"], tc.VIOLATION_TAMPERED)
    assert first.startswith(f"Entry {row['id']}: authorized_by attestation invalid")


def test_a_signed_decision_tied_to_no_input_is_named_by_both_verifiers(world, decided):  # noqa: F811
    """It carries no gate record. Everything else holds, so only the rule that every decision is bound by now names it."""
    _false_decision(world, "S-3", key=_KEY.encode(), decision_output={"approved": True})
    row = _rows(world[1])[-1]
    assert tc.verify_rows(_rows(world[1]), att.attestation_keyset())[:2] == (row["id"], tc.VIOLATION_TRANSPLANTED)
    violations = decided.ledger.verify_chain(mode="audit")["violations"]
    assert len(violations) == 1 and violations[0].startswith(f"Entry {row['id']}: TRANSPLANTED")


# -- what is done once ---------------------------------------------------------------------------

def test_a_false_replacement_closes_no_obligation(world, decided, raw):  # noqa: F811
    real = decided.ledger.latest_episode_decision_hash("S-1")
    _false_decision(world, replaces_hash=real)
    [candidate] = fetch_replacement_candidates(raw)
    assert "no signature" in candidate.not_counted
    outcome = resolve_candidate(candidate, fetch_old_decision_rows(raw, {real})[real], {"state": "OPEN"})
    assert outcome.status == STATUS_UNRESOLVABLE and "never reopened" in outcome.detail


def test_a_real_replacement_closes_nothing_for_a_job_that_cannot_check_it(world, decided, raw, monkeypatch):  # noqa: F811
    episode = dict(JOB, episode_id="S-1", actual={"amount": 240000.0})
    from sentinel_worker import _payload_to_episode
    assert decided.process(*_payload_to_episode(decided.cassette, episode),
                           replaces_hash=decided.ledger.latest_episode_decision_hash("S-1"))["decision_recorded"]
    assert [c.not_counted for c in fetch_replacement_candidates(raw)] == [None]
    monkeypatch.delenv(att.ENV_KEY)
    assert [c.not_counted for c in fetch_replacement_candidates(raw)] == [cr.HOLD_A_KEY]


def test_a_loan_result_resolves_nothing_on_a_row_that_was_not_checked(world, decided, raw, monkeypatch):  # noqa: F811
    result = LoanResult("S-2", {}, 1.0, 2)
    _false_decision(world)
    found = fetch_decisions(raw, ["S-1", "S-2"])
    assert [d["not_counted"] for d in found["S-1"]] == [None] and found["S-2"] == []
    assert decide(result, found["S-2"], {}, lambda _: True).status == STATUS_UNKNOWN_LOAN
    monkeypatch.delenv(att.ENV_KEY)
    found = fetch_decisions(raw, ["S-1"])
    assert decide(result, found["S-1"], {}, lambda _: True).status == STATUS_NOT_COUNTED


def test_the_cohort_sweep_reads_no_false_decision(world, decided, raw):  # noqa: F811
    real = decided.ledger.latest_episode_decision_hash("S-1")
    false = _false_decision(world)["current_hash"]
    assert set(fetch_decision_materials(raw, {real, false})) == {real}


# -- the other control rows ----------------------------------------------------------------------

def test_false_control_rows_change_nothing(world, decided):  # noqa: F811
    ledger = decided.ledger
    _forge(world, "floor_policy", {"floor": fp.LENS_FLOOR, "level": fp.LEVEL_ENFORCED, "set_at": NOW.isoformat()})
    _forge(world, "reviewer_revocation", {"lens_identity": "r:l:1", "reviewer": "ann", "revoked_at": NOW.isoformat()})
    _forge(world, "human_selection", {"human_selection": "override", "rationale": "x"},
           decision_hash=ledger.latest_episode_decision_hash("S-1"))
    _forge(world, "regulatory_cassette_removed", {"mode": "live", "regulation": "Reg B"}, cassette_version="r:l:1")
    assert ledger.floor_enforced_since(fp.LENS_FLOOR) is None
    assert ledger.revoked_reviewers("r:l:1") == []
    assert ledger.get_human_selections() == [] and ledger.get_regulatory_cassette_history() == []


@pytest.mark.parametrize("body", [None, {}])
def test_a_control_row_with_no_body_stops_no_reader(world, decided, body):  # noqa: F811
    """Signed with a made-up key, such a row is not thrown out by every reader, so each has to be able to read it."""
    ledger = decided.ledger
    for kind in ("floor_policy", "reviewer_revocation", "human_selection", "regulatory_cassette_removed",
                 "custodian_checkpoint"):
        _forge(world, kind, body, key=b"a key this ledger does not hold")
    for floor in (fp.LENS_FLOOR, fp.STRICTNESS_FLOOR):
        ledger.floor_enforced_since(floor)
        assert ledger.floor_enforced_since(floor, certain=True) is None
    assert ledger.revoked_reviewers("r:l:1") == [] and ledger.get_human_selections() == []
    assert ledger.get_regulatory_cassette_history() == []
    _decide(decided, "S-9")


@pytest.mark.parametrize("odd", ["[" * 300 + "]" * 300, "1" * 5000])
def test_a_finding_nobody_can_read_does_not_hide_the_others(world, decided, odd):  # noqa: F811
    """Whoever is about to release a letter asks what was said about the decision. One unreadable row is one answer."""
    ledger = decided.ledger
    _, run, _ = world
    row = {**dict.fromkeys(tc.SHIPPED_COLUMNS), "record_kind": "regulatory_disclosure", "current_hash": "e" * 64,
           "previous_hash": _rows(run)[-1]["current_hash"],
           "data": '{"subject": "S-1", "x": ' + odd + "}"}
    bad = _insert_as_the_writer(world[0].dbname, row)
    decision = ledger.latest_episode_decision_hash("S-1")
    override = _insert_as_the_writer(world[0].dbname, {
        **row, "record_kind": "human_selection", "current_hash": "d" * 64, "decision_hash": decision,
        "previous_hash": "e" * 64,
        "data": '{"human_selection": "override", "x": ' + odd + "}"})
    said = ledger.said_about_decision(decision, "S-1")
    assert [r["id"] for r in said["disclosed"]][-1] == bad
    assert [r["id"] for r in said["contested"]] == [override]
    assert {r["signature"] for r in said["contested"] + said["disclosed"][-1:]} == {att.STATUS_INVALID}


def test_a_false_bar_row_moves_no_head_and_stops_no_decision(world, monkeypatch):  # noqa: F811
    monkeypatch.setenv(BAR_PINNED_KEYS_ENV, json.dumps(PINNED))
    ledger = world[0]()
    real = _entry("acme", 0, bpf.GENESIS)
    ledger.record_bar_entry(real, authorized_by=SIGNER)
    _forge(world, "bar_notice", {"bar_counterparty": "acme", "seq": 1, "entry": {"seq": 41, "digest": "f" * 64}})
    _forge(world, "bar_commitment", {"bar_counterparty": "acme"})
    assert ledger.bar_chain("acme") == [real]
    conn = ledger.pool.getconn()
    try:
        heads = ledger._bar_heads_with(conn.cursor(), {"binding_precedent:acme/p:1.0": {}})
        assert ledger._bar_not_current_with(conn.cursor(), heads) == []
    finally:
        ledger.pool.putconn(conn)
    assert heads == {"acme": {"seq": 0, "digest": real["digest"]}}
    ledger.record_bar_entry(_entry("acme", 1, real["digest"]), authorized_by=SIGNER)
    assert [e["seq"] for e in ledger.bar_chain("acme")] == [0, 1]


def test_a_contract_report_sees_every_row(world):  # noqa: F811
    """It read the oldest 5,000 and said nothing about the rest: the newest, where a missed deletion is."""
    ledger = world[0]()
    world[1]("ALTER TABLE ledger_entries DISABLE TRIGGER USER")
    world[1]("INSERT INTO ledger_entries (record_kind, action_type, data, current_hash, previous_hash) "
             "SELECT 'contract_egress', 'contract_egress', jsonb_build_object('counterparty', %s::text), "
             "md5(n::text), 'x' FROM generate_series(1, 5001) n", WHO)
    ledger._evidence_that_counts = lambda cursor, rows, limit: rows[:limit]  # these were made without a key
    assert len(ledger.get_contract_rows(WHO)) == 5001


# -- the verifiers agree -------------------------------------------------------------------------

def _first_named(world, ledger):  # noqa: F811
    """The row each of the three names first."""
    _, run, anchor = world
    rows = _rows(run)
    primary = ledger.verify_chain(mode="audit")["violations"]
    offline = verify_receipts.verify(rows, tc.read_head_anchor(str(anchor)), att.KeySet(_KEY.encode()))
    return int(primary[0].split(":")[0].split()[1]), tc.verify_rows(rows, _KEY.encode())[0], offline[1]


@pytest.mark.parametrize("kind, data", [
    ("observed_event", {"episode_id": "S-1", "event_id": "E-1", "kind": "k", "at": 1.0, "detail": {}}),
    (None, {"note": "older append path"})])
@pytest.mark.parametrize("column", OPTIONAL_HASHED_FIELDS)
def test_a_column_the_hash_does_not_cover_is_a_finding_everywhere(world, decided, kind, data, column):  # noqa: F811
    row = {column: {"a": 1} if column == "ai_cost" else "ab" * 32}
    canonical = tc.canonical_form({**dict.fromkeys(tc.SHIPPED_COLUMNS), "record_kind": kind, "data": data, **row})
    if column in canonical:
        return  # covered, so a change to it changes the hash
    if column == "authorized_by_sig":
        row["authorized_by"] = None
    forged = _forge(world, kind, data, **row)
    assert _first_named(world, decided.ledger) == (forged, forged, forged)


def test_a_digest_on_a_row_that_judged_nothing_is_a_finding_everywhere(world, decided):  # noqa: F811
    forged = _forge(world, "outcome_harm_event", {"harmed_decision": "h", "harm_kind": "k", "subject": "s",
                                                  "discovered_at": NOW.isoformat()}, subject_digest="ab" * 32)
    assert _first_named(world, decided.ledger) == (forged, forged, forged)


def test_a_binding_with_a_copied_name_only_signature_takes_no_label(world, decided):  # noqa: F811
    """It claimed a version nobody had used yet, and the real one could not start under it."""
    _, run, _ = world
    rows = _rows(run)
    old = {**[r for r in rows if r["record_kind"] == "cassette_binding"][0], "cassette_version": "old:label:1",
           "previous_hash": rows[-1]["current_hash"]}
    old["authorized_by_sig"] = att.sign_authorized_by(
        old["authorized_by"], old["previous_hash"], "cassette_binding", _KEY.encode())
    old["current_hash"] = tc.recompute_current_hash(old)
    _insert(run, old)
    copy = {**old, "cassette_version": "new:label:2", "cassette_hash": "0" * 64}
    copy["current_hash"] = tc.recompute_current_hash(copy)
    with before_the_link_check(run):
        _insert_as_the_writer(world[0].dbname, copy)
    assert decided.ledger.bind_cassette_version("new:label:2", "ef" * 32, authorized_by="svc")["status"] == "created"
    assert decided.ledger.bind_cassette_version("old:label:1", old["cassette_hash"], old["cassette_code_hash"],
                                                authorized_by="svc")["status"] == "exists"


def test_a_subject_nested_too_deep_is_a_finding_everywhere(world, decided):  # noqa: F811
    deep = {}
    for _ in range(600):
        deep = {"d": deep}
    _, run, _ = world
    rows = _rows(run)
    row = {**rows[-1], "authorized_by": None, "authorized_by_sig": None, "previous_hash": rows[-1]["current_hash"],
           "input_data": {"episode_id": "DEEP", "x": deep}}
    row["current_hash"] = tc.recompute_current_hash(row)
    forged = _insert_as_the_writer(world[0].dbname, row)
    assert _first_named(world, decided.ledger) == (forged, forged, forged)


@pytest.mark.parametrize("body", ['{"a":' * 300 + "1" + "}" * 300, "[" * 3000 + "]" * 3000, '{"n": ' + "1" * 5000 + "}"])
@pytest.mark.parametrize("column", ["policy_parameters", "data"])
def test_a_body_no_program_can_read_is_a_finding_everywhere(world, decided, body, column):  # noqa: F811
    """Also in a column the row's hash does not cover, and after the export has replaced it."""
    _, run, anchor = world
    last = _rows(run)[-1]
    row = {**dict.fromkeys(tc.SHIPPED_COLUMNS), "action_type": "x", "previous_hash": last["current_hash"],
           column: readable_json.readable_json(body)}
    row["current_hash"] = tc.recompute_current_hash(row)
    forged = _insert_as_the_writer(world[0].dbname, {**row, column: body})
    sent = [json.loads(json.dumps(readable_json.writable_row(dict(r)), default=str)) for r in _rows(run)]
    keys = att.KeySet(_KEY.encode())
    primary = decided.ledger.verify_chain(mode="audit")["violations"]
    assert primary[0].startswith(f"Entry {forged}:")
    assert tc.verify_rows(sent, keys)[0] == forged
    assert verify_receipts.verify(sent, tc.read_head_anchor(str(anchor)), keys)[1] == forged


@pytest.mark.parametrize("column", ["input_data", "policy_parameters", "decision_output"])
def test_a_body_that_is_not_an_object_reads_the_same_everywhere(world, decided, column):  # noqa: F811
    """A bare JSON number or text is stored as given. The primary tried to parse it a second time."""
    _, run, _ = world
    row = {**dict.fromkeys(tc.SHIPPED_COLUMNS), "action_type": "x", "data": {"note": "older"},
           "previous_hash": _rows(run)[-1]["current_hash"], column: 1.5}
    row["current_hash"] = tc.recompute_current_hash(row)
    forged = _insert_as_the_writer(world[0].dbname, {**row, column: "1.5"})
    named = [v for v in decided.ledger.verify_chain(mode="audit")["violations"] if v.startswith(f"Entry {forged}:")]
    found = tc.verify_rows(_rows(run), att.KeySet(_KEY.encode()))
    assert bool(named) == bool(found), (named, found)


# -- many false rows -----------------------------------------------------------------------------

def test_many_false_rows_do_not_cost_a_query_each(world, decided, monkeypatch):  # noqa: F811
    for n in range(12):
        _false_decision(world, f"F-{n}")
    calls, check = [], decided.ledger._decisions_written_here
    monkeypatch.setattr(decided.ledger, "_decisions_written_here", lambda *a: calls.append(1) or check(*a))
    assert [d["input_data"]["episode_id"] for d in decided.ledger.get_decisions(limit=1)] == ["S-1"]
    assert len(calls) == 2


def test_a_false_row_is_read_once(world, decided, monkeypatch):  # noqa: F811
    """Anybody who may insert can add markers, and every read that acts on a row looks for the first real one."""
    for _ in range(5):
        _forge(world, "evidence_attestation", {"required_from": "x" * 1000})
        _forge(world, "bar_notice", {"bar_counterparty": "c", "entry": {}})
    ledger = decided.ledger
    ledger.get_decisions()
    seen, read = [], cr.whole_rows
    monkeypatch.setattr(cr, "whole_rows", lambda *a, **k: seen.append(1) or read(*a, **k))
    assert ledger.episode_decision_exists("S-1") and len(ledger.get_decisions()) == 1
    assert seen == [1]      # the decision, which is read again each time it is believed, and no false row


def test_the_look_ups_have_an_index(world, decided, raw):  # noqa: F811
    with raw.cursor() as cur:
        cur.execute("SET enable_seqscan = off")
        for where, value, index in (("record_kind = %s", "evidence_attestation", "idx_ledger_record_kind"),
                                    (f"{cr.SIGNED_BY} = %s", "abv3.ab", "idx_ledger_signed_by")):
            cur.execute(f"EXPLAIN SELECT id FROM ledger_entries WHERE {where} AND id > 0 ORDER BY id LIMIT 200", (value,))
            assert index in str(cur.fetchall())


def test_a_job_reads_past_a_marker_nobody_can_read(world, decided):  # noqa: F811
    """These jobs do not load the ledger, so nothing had told them how to read such a row."""
    conn = psycopg2.connect(**{**PG_CONFIG, "dbname": world[0].dbname})
    with conn, conn.cursor() as cur:
        cur.execute("INSERT INTO ledger_entries (record_kind, action_type, current_hash, data, previous_hash) "
                    "VALUES ('evidence_attestation', 'x', 'x', %s, %s)",
                    ('{"n": ' + "1" * 5000 + "}", _rows(world[1])[-1]["current_hash"]))
    conn.close()
    code = ("import json, sys, psycopg2; from loan_results import fetch_decisions; "
            "c = psycopg2.connect(**json.loads(sys.argv[1])); print(len(fetch_decisions(c, [sys.argv[2]])))")
    done = subprocess.run([sys.executable, "-c", code, json.dumps({**PG_CONFIG, "dbname": world[0].dbname}), "S-1"],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr[-600:]


def test_the_window_of_one_queue_holds_no_false_decision(world, decided):  # noqa: F811
    real = [r for r in _rows(world[1]) if r["record_kind"] == "governance_decision"][0]
    _false_decision(world)
    found = decided.ledger.get_decisions_by_node_in_window(real["node"], "2000-01-01", "2100-01-01")
    assert [d["input_data"]["episode_id"] for d in found] == ["S-1"]


# -- what goes in is what comes out --------------------------------------------------------------

@pytest.mark.parametrize("value", [-0.0, 1e-7, 0.1 + 0.2, 9999999999999998.0])
def test_a_number_the_database_rewrites_raises_no_false_alarm(world, decided, value):  # noqa: F811
    ledger, real = decided.ledger, decided.ledger.get_decisions()[0]
    ledger.supersede_decision(real["id"], "ann", "appeal", {"approved": True, "amount": value})
    ledger.record_regulatory_disclosure("lens:1", "Reg X", "check", "flag", "S-1", {"n": value})
    ledger.record_outcome_harm_event("d:n:1", real["current_hash"], "reversed", "S-1", {"a": value},
                                     NOW.isoformat(), "ann")
    shadow = ledger.record_recommendation_shadow_run("k", "s", "d:n:1", {"a": value}, {"b": value}, "ann")
    ledger.record_recommendation_shadow_score(shadow["current_hash"], {"a": value}, {"error": value}, "ann")
    ledger.record_contract_egress("c:1", WHO, "authorized", "records", "v", "subcontractor", "p",
                                  NOW.isoformat(), {"n": value})
    assert ledger.verify_chain()["ok"]


@pytest.mark.parametrize("number", [300000, -0.0, 0, True, 1.5, None])
def test_a_whole_number_in_the_two_number_columns_reads_back_as_written(world, decided, number):  # noqa: F811
    """PostgreSQL hands 300000 back as 300000.0, so an honest row read as tampered for good."""
    ledger = decided.ledger
    ledger.append("older", "n", number, number, "r", {"n": 1})
    ledger.append_decision(GovernanceDecisionRecord(
        action_type="governance_decision", node="mortgage", cassette_version=ledger.get_decisions()[0]["cassette_version"],
        input_data={"episode_id": f"N-{number}"}, policy_parameters={"t": 1}, reasoning="r", output={"approved": True},
        previous_value=number, applied_value=number, authorized_by="sentinel_worker:mortgage"))
    assert ledger.verify_chain()["ok"]
    with pytest.raises(ValueError, match="would not be stored as given"):
        ledger.append("older", "n", 1.0, 1.0, "r", {"n": 1e16})


def test_a_number_the_database_would_change_is_refused_by_every_writer(world, decided):  # noqa: F811
    """As decisions always were. Written, it would read as tampering for good."""
    ledger, real = decided.ledger, decided.ledger.get_decisions()[0]
    before = len(_rows(world[1]))
    now, big = NOW.isoformat(), 1e16
    for write in (
            lambda: ledger.supersede_decision(real["id"], "ann", "appeal", {"amount": big}),
            lambda: ledger.record_regulatory_disclosure("lens:1", "Reg X", "check", "flag", "S-1", {"n": big}),
            lambda: ledger.record_outcome_harm_event("d:n:1", real["current_hash"], "r", "S-1", {"a": big}, now, "ann"),
            lambda: ledger.record_recommendation_shadow_run("k", "s", "d:n:1", {"a": big}, {"b": 1}, "ann"),
            lambda: ledger.record_recommendation_shadow_run("k", "s", "d:n:1", {"a": 1}, {"b": big}, "ann"),
            lambda: ledger.record_contract_egress("c:1", WHO, "authorized", "records", "v", "subcontractor", "p",
                                                  now, {"n": big})):
        with pytest.raises(ValueError, match="would not be stored as given"):
            write()
    assert len(_rows(world[1])) == before and ledger.verify_chain()["ok"]


def test_a_body_nested_too_deep_is_refused_before_it_is_written(world, decided):  # noqa: F811
    real, deep = decided.ledger.get_decisions()[0], 1
    for _ in range(tc.MAX_NESTING + 2):
        deep = {"d": deep}
    before = len(_rows(world[1]))
    with pytest.raises(ValueError, match="nested more than"):
        decided.ledger.supersede_decision(real["id"], "ann", "appeal", deep)
    assert len(_rows(world[1])) == before


def test_a_digest_that_is_not_one_is_refused_before_it_is_written(world, decided, monkeypatch):  # noqa: F811
    from governance import ledger_postgres
    before = len(_rows(world[1]))
    monkeypatch.setattr(ledger_postgres, "cns_subject_digest", lambda _: "sha256:abc")
    with pytest.raises(ValueError, match="not a digest"):
        decided.ledger.append_decision(GovernanceDecisionRecord(
            action_type="governance_decision", node="mortgage", cassette_version="mortgage:m:1",
            input_data={"episode_id": "S-9"}, policy_parameters={"t": 1}, reasoning="r", output={"approved": True},
            authorized_by="sentinel_worker:mortgage"))
    assert len(_rows(world[1])) == before


# -- every kind of row, every odd body, every reader ---------------------------------------------

_KINDS = ("governance_decision", "cassette_binding", "regulatory_cassette_inserted", "regulatory_disclosure",
          "outcome_harm_event", "contract_ingest", "contract_deletion", "decision_supersession",
          "recommendation_shadow_run", "recommendation_shadow_score", "human_selection", "observed_event",
          "attestation_policy", "floor_policy", "reviewer_revocation", "bar_notice", "bar_commitment", "bar_roster",
          "custodian_checkpoint", "decision_attestation", "binding_attestation", "evidence_attestation",
          "anchor_reseal", None)
_FIELDS = ("subject", "episode_id", "bar_counterparty", "entry", "counterparty", "checkpoint", "lens_identity",
           "reviewer", "floor", "level", "live_lenses", "kernel", "event_id", "received_at", "human_selection")
_BODIES = ["null", "1.5", '"x"', "[1]", "{}", '{"n": ' + "1" * 5000 + "}",
           *("{" + ", ".join(f'"{name}": {value}' for name in _FIELDS) + "}"
             for value in ("null", "1.5", "[1]", "{}", '"S-1"', '"acme"'))]


def _fill_with_odd_rows(world, key):  # noqa: F811
    """One row for each kind, body and column, linked, hashed where that can be done, and signed if there is a key."""
    previous, number = _rows(world[1])[-1]["current_hash"], 0
    for kind in _KINDS:
        for body in _BODIES:
            for column in ("data", "input_data", "decision_output"):
                number += 1
                row = {**dict.fromkeys(tc.SHIPPED_COLUMNS), "record_kind": kind, "action_type": "x", "node": "mortgage",
                       "reason": "forged", "cassette_version": "c:1", "data": {}, "previous_hash": previous,
                       "input_data": {"n": number}, column: readable_json.readable_json(body)}
                try:
                    if key:
                        row["authorized_by"] = "x"
                        row["authorized_by_sig"] = att.sign_authorized_by(
                            "x", previous, kind, key, tc.content_prehash_of(row))
                    row["current_hash"] = tc.recompute_current_hash(row)
                except AttributeError:  # this body has no canonical form
                    row["current_hash"] = f"{number:064x}"
                try:
                    _insert_as_the_writer(world[0].dbname, {**row, column: body})
                except psycopg2.errors.UniqueViolation:  # one decision for each episode
                    continue
                previous = row["current_hash"]


@pytest.mark.parametrize("key", [None, b"a key this ledger does not hold"])
def test_no_reader_stops_at_a_row_of_an_odd_shape(world, decided, raw, key, monkeypatch):  # noqa: F811
    """One decision whose body was a bare number stopped verify_chain itself, and so the whole report."""
    monkeypatch.setenv(BAR_PINNED_KEYS_ENV, json.dumps(PINNED))
    ledger, run, anchor = decided.ledger, world[1], world[2]
    decision = ledger.latest_episode_decision_hash("S-1")
    honest = _rows(run)[-1]["id"]
    _fill_with_odd_rows(world, key)

    found = ledger.verify_chain(mode="audit")
    sent = [json.loads(json.dumps(readable_json.writable_row(dict(r)), default=str)) for r in _rows(run)]
    keys = att.KeySet(_KEY.encode())
    first = int(found["violations"][0].split()[1].rstrip(":"))
    assert first > honest
    assert first == tc.verify_rows(sent, keys)[0]
    assert first == verify_receipts.verify(sent, tc.read_head_anchor(str(anchor)), keys)[1]

    assert [d["id"] for d in ledger.get_decisions(limit=None)] == [honest]
    assert ledger.get_entries(limit=10 ** 6) and ledger.validate_cassette_snapshot_chain()["all_ok"]
    for floor in (fp.LENS_FLOOR, fp.EVIDENCE_FLOOR, fp.STRICTNESS_FLOOR):
        ledger.floor_enforced_since(floor)
    for name in ("S-1", "acme", "1.5"):
        ledger.revoked_reviewers(name), ledger.get_contract_rows(name), ledger.recorded_event_ids([name])
        ledger.said_about_decision(decision, name)
        assert ledger.bar_chain(name) == []
    assert ledger.latest_episode_decision_hash("S-1") == decision
    ledger.get_human_selections(), ledger.get_unscored_shadow_runs(), ledger.get_regulatory_cassette_history()
    for (row_id,) in run("SELECT id FROM ledger_entries WHERE record_kind = 'governance_decision'"):
        assert ledger.reconstruct_decision(row_id)["ok"] is False
    everything = {r["current_hash"] for r in _rows(run)}
    assert [d["current_hash"] for d in fetch_decisions(raw, ["S-1", "1.5"])["S-1"]] == [decision]
    assert set(fetch_decision_materials(raw, everything)) == {decision}
    fetch_old_decision_rows(raw, everything), fetch_replacement_candidates(raw)
    _decide(decided, "S-77")
