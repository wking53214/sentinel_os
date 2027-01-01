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

import psycopg2
import pytest

import bar_proofs as bpf
import readable_json
import twin_custody as tc
from Tests.conftest import PG_CONFIG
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
    _insert_as_the_writer(world[0].dbname, {**_rows(world[1])[-1], "current_hash": "c" * 64})
    assert len(ledger.get_human_selections()) == 1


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
    _forge(world, "floor_policy", {"floor": fp.LENS_FLOOR, "level": "enforce", "set_at": NOW.isoformat()})
    _forge(world, "reviewer_revocation", {"lens_identity": "r:l:1", "reviewer": "ann", "revoked_at": NOW.isoformat()})
    _forge(world, "human_selection", {"human_selection": "override", "rationale": "x"},
           decision_hash=ledger.latest_episode_decision_hash("S-1"))
    _forge(world, "regulatory_cassette_removed", {"mode": "live", "regulation": "Reg B"}, cassette_version="r:l:1")
    assert ledger.floor_enforced_since(fp.LENS_FLOOR) is None
    assert ledger.revoked_reviewers("r:l:1") == []
    assert ledger.get_human_selections() == [] and ledger.get_regulatory_cassette_history() == []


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
