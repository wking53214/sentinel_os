"""
Floor policy: the recorded act that turns the lens floor from a report into
a chain violation, and the recorded act that turns it back.

Before a floor_policy row the lens floor is reported and fails nothing
(Tests/test_lens_floor.py). These tests are the other half: once a named
person records that the floor is enforced, an unscreened decision after
that row fails verify_chain, one before it does not, and only a second
named row releases it. The marker is an ordinary hashed row, so the witness
recomputes it and an edit to it is caught like an edit to any other row.

Run: pytest Tests/test_floor_policy.py -q
"""
import copy
import os

import psycopg2
import psycopg2.extras
import pytest

import twin_custody as tc
from canonical_fields import CONTRACT_CANONICAL_FIELDS, FLOOR_POLICY_RECORD_KIND
from cassettes.mortgage_cassette import MortgageCassette
from episode import make_episode
from governance import floor_policy as fp
from governance.lens_floor import UNSCREENED, lens_floor_findings, lens_floor_violations
from governance_harness import GovernanceHarness
from regulatory_cassette_interface import MODE_LIVE, regulatory_cassette_version_of
from regulatory_cassettes.cfpb_reg_b import CFPBRegBLens
from regulatory_deck import RegulatoryDeck
from Tests.conftest import PG_CONFIG as RAW_PG_CONFIG

PG_CONFIG = {
    "postgres_host": "localhost", "postgres_port": 5432,
    "postgres_db": "iceberg", "postgres_user": "iceberg",
    "postgres_password": "iceberg", "claude_api_key": None,
}

L1 = "regulatory:lens_one:1.0"
OFFICER = "compliance:m.alvarez"


def decision(row_id, lenses=None, node="mortgage"):
    output = {"approved": True}
    if lenses is not None:
        output["live_lenses"] = {identity: None for identity in lenses}
    return {"id": row_id, "record_kind": "governance_decision", "node": node,
            "cassette_version": "mortgage:mortgage-v1:1.0.1", "authorized_by": None,
            "output": output}


def marker(row_id, level, floor=fp.LENS_FLOOR, who=OFFICER):
    return {"id": row_id, "record_kind": FLOOR_POLICY_RECORD_KIND, "node": "ledger",
            "cassette_version": None, "authorized_by": who, "output": None,
            "data": {"floor": floor, "level": level, "set_at": "2026-12-04T00:00:00+00:00"}}


def enforced(rows):
    return [(row_id, since) for row_id, _, since in lens_floor_findings(rows)]


# --- the rule ----------------------------------------------------------------

def test_without_a_marker_nothing_is_enforced():
    rows = [decision(1, [L1]), decision(2)]
    assert enforced(rows) == [(2, None)]
    assert fp.enforced_since(rows, fp.LENS_FLOOR) is None


def test_enforcement_starts_at_the_marker_and_not_before():
    rows = [decision(1, [L1]), decision(2), marker(3, fp.LEVEL_ENFORCED), decision(4)]
    assert enforced(rows) == [(2, None), (4, 3)]
    assert fp.enforced_since(rows, fp.LENS_FLOOR) == 3


def test_a_floor_raised_before_the_marker_is_held_after_it():
    """The attack the marker exists for: screen, enforce, restart with no
    lens. The lens was last seen before the marker and is still owed."""
    rows = [decision(1, [L1]), marker(2, fp.LEVEL_ENFORCED), decision(3)]
    assert enforced(rows) == [(3, 2)]


def test_a_named_release_turns_the_violation_back_into_a_report():
    rows = [decision(1, [L1]), marker(2, fp.LEVEL_ENFORCED), decision(3),
            marker(4, fp.LEVEL_REPORT), decision(5), marker(6, fp.LEVEL_ENFORCED), decision(7)]
    assert enforced(rows) == [(3, 2), (5, None), (7, 6)]


def test_a_second_enforced_marker_does_not_move_the_start():
    rows = [decision(1, [L1]), marker(2, fp.LEVEL_ENFORCED), marker(3, fp.LEVEL_ENFORCED),
            decision(4)]
    assert enforced(rows) == [(4, 2)]


@pytest.mark.parametrize("who", [None, "", "   "])
def test_a_marker_that_names_no_one_changes_nothing(who):
    unsigned_on = [decision(1, [L1]), marker(2, fp.LEVEL_ENFORCED, who=who), decision(3)]
    assert enforced(unsigned_on) == [(3, None)]
    unsigned_off = [decision(1, [L1]), marker(2, fp.LEVEL_ENFORCED),
                    marker(3, fp.LEVEL_REPORT, who=who), decision(4)]
    assert enforced(unsigned_off) == [(4, 2)]


def test_a_marker_for_another_floor_or_an_unknown_level_changes_nothing():
    for odd in (marker(2, fp.LEVEL_ENFORCED, floor="no_such_floor"), marker(2, "strict"),
                dict(marker(2, fp.LEVEL_ENFORCED), data=None),
                dict(marker(2, fp.LEVEL_ENFORCED), data="enforced")):
        assert enforced([decision(1, [L1]), odd, decision(3)]) == [(3, None)]


def test_the_marker_does_not_change_which_rows_are_unscreened():
    plain = [decision(1, [L1]), decision(2), decision(3, [L1]), decision(4)]
    marked = plain[:2] + [marker(9, fp.LEVEL_ENFORCED)] + plain[2:]
    assert lens_floor_violations(marked) == lens_floor_violations(plain)
    assert [row_id for row_id, _ in lens_floor_violations(marked)] == [2, 4]


def test_the_marker_is_hashed_through_the_one_shared_list():
    assert CONTRACT_CANONICAL_FIELDS[FLOOR_POLICY_RECORD_KIND] == ("floor", "level", "set_at")
    assert fp.KNOWN_FLOORS == (fp.LENS_FLOOR, fp.EVIDENCE_FLOOR, fp.STRICTNESS_FLOOR, fp.SOURCE_FLOOR)
    assert set(fp.LEVELS) == {fp.LEVEL_ENFORCED, fp.LEVEL_REPORT}


# --- on the real ledger ------------------------------------------------------

class StubDecider:
    def safety_check(self, action, details):
        return {"safe": True, "reasoning": "stub: within bounds",
                "model_identity": "stub-model", "cost": None}


def _episode(eid):
    return make_episode(
        eid, "mortgage",
        requested={"granted": True, "amount": 500.0},
        actual={"granted": True, "amount": 350.0},
        outcome_reasons=("credit score 574 is below the 620 minimum "
                         "required for the requested loan amount",),
    )


def _worker(with_lens):
    harness = GovernanceHarness(PG_CONFIG, MortgageCassette())
    harness.decider = StubDecider()
    deck = None
    if with_lens:
        deck = RegulatoryDeck(harness.ledger, default_authorized_by="test:worker")
        deck.insert(CFPBRegBLens(), MODE_LIVE)
        harness.regulatory_deck = deck
    return harness, deck


def _chain():
    conn = psycopg2.connect(connect_timeout=2, **RAW_PG_CONFIG)
    try:
        with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute(f"SELECT {', '.join(tc.SHIPPED_COLUMNS)} FROM ledger_entries ORDER BY id")  # nosec B608 -- SHIPPED_COLUMNS is a fixed, code-defined column list, never external input
            return [dict(row) for row in cur.fetchall()]
    finally:
        conn.close()


@pytest.fixture
def marked_ledger(test_ledger):
    """A fresh ledger for a test that enforces a floor, wiped again afterwards.
    An enforced marker left behind would turn the screened rows other suites
    leave in this shared database into violations for whoever runs next."""
    yield test_ledger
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


def test_enforced_floor_fails_the_chain_from_the_marker_forward(marked_ledger):
    first, _ = _worker(with_lens=True)
    first.process(_episode("E-1"), issue_count=1)
    first.shutdown()

    # Restarted with no lens, before anyone enforced the floor: a report.
    restarted, _ = _worker(with_lens=False)
    restarted.process(_episode("E-2"), issue_count=1)
    before = restarted.ledger.verify_chain(mode="audit")
    assert before["ok"] is True and len(before["unscreened"]) == 1

    made = restarted.ledger.record_floor_policy(fp.LENS_FLOOR, fp.LEVEL_ENFORCED, OFFICER)
    assert made["status"] == "created" and made["level"] == fp.LEVEL_ENFORCED
    still = restarted.ledger.verify_chain(mode="audit")
    # the row written before the marker is still only reported
    assert still["ok"] is True and still["unscreened"] == before["unscreened"]

    restarted.process(_episode("E-3"), issue_count=1)
    after = restarted.ledger.verify_chain(mode="audit")
    assert after["ok"] is False
    assert after["unscreened"] == before["unscreened"]
    [violation] = after["violations"]
    marker_id = [r["id"] for r in _chain() if r["record_kind"] == FLOOR_POLICY_RECORD_KIND][0]
    last_decision = restarted.ledger.get_decisions(limit=1)[0]["id"]
    assert violation.startswith(f"Entry {last_decision}: {UNSCREENED} (")
    assert regulatory_cassette_version_of(CFPBRegBLens()) in violation
    assert violation.endswith(f"the lens floor has been enforced since entry {marker_id})")
    with pytest.raises(Exception, match=UNSCREENED):
        restarted.ledger.verify_chain()
    restarted.shutdown()


def test_enforced_floor_is_met_by_a_screened_decision_or_a_recorded_removal(marked_ledger):
    harness, deck = _worker(with_lens=True)
    harness.process(_episode("E-1"), issue_count=1)
    harness.ledger.record_floor_policy(fp.LENS_FLOOR, fp.LEVEL_ENFORCED, OFFICER)
    harness.process(_episode("E-2"), issue_count=1)
    assert harness.ledger.verify_chain()["ok"] is True
    deck.remove(regulatory_cassette_version_of(CFPBRegBLens()), removed_by="auditor:r.chen")
    harness.process(_episode("E-3"), issue_count=1)
    report = harness.ledger.verify_chain()
    assert report["ok"] is True and report["unscreened"] == []
    harness.shutdown()


def test_release_is_a_second_named_row_and_repeats_write_nothing(marked_ledger):
    first, _ = _worker(with_lens=True)
    first.process(_episode("E-1"), issue_count=1)
    first.shutdown()
    harness, _ = _worker(with_lens=False)
    ledger = harness.ledger

    assert ledger.record_floor_policy(fp.LENS_FLOOR, fp.LEVEL_REPORT, OFFICER)["status"] == "unchanged"
    assert ledger.record_floor_policy(fp.LENS_FLOOR, fp.LEVEL_ENFORCED, OFFICER)["status"] == "created"
    again = ledger.record_floor_policy(fp.LENS_FLOOR, fp.LEVEL_ENFORCED, "someone:else")
    assert again["status"] == "unchanged" and again["enforced_since"] is not None
    harness.process(_episode("E-2"), issue_count=1)
    assert ledger.verify_chain(mode="audit")["ok"] is False

    assert ledger.record_floor_policy(fp.LENS_FLOOR, fp.LEVEL_REPORT, "cco:d.okafor")["status"] == "created"
    harness.process(_episode("E-3"), issue_count=1)
    report = ledger.verify_chain(mode="audit")
    # E-2 was written while the floor was enforced and stays a violation;
    # E-3 was written after the release and is a report.
    assert len(report["violations"]) == 1 and len(report["unscreened"]) == 1
    markers = [r for r in _chain() if r["record_kind"] == FLOOR_POLICY_RECORD_KIND]
    assert [(m["data"]["level"], m["authorized_by"]) for m in markers] == [
        (fp.LEVEL_ENFORCED, OFFICER), (fp.LEVEL_REPORT, "cco:d.okafor")]
    harness.shutdown()


@pytest.mark.parametrize("floor, level, who", [
    ("no_such_floor", "enforced", OFFICER), (fp.LENS_FLOOR, "strict", OFFICER),
    (fp.LENS_FLOOR, "enforced", ""), (fp.LENS_FLOOR, "enforced", "  "),
    (fp.LENS_FLOOR, "enforced", None),
])
def test_marker_needs_a_known_floor_a_known_level_and_a_name(marked_ledger, floor, level, who):
    with pytest.raises(ValueError):
        marked_ledger.record_floor_policy(floor, level, who)
    assert [r for r in _chain() if r["record_kind"] == FLOOR_POLICY_RECORD_KIND] == []


def test_marker_row_is_recomputed_by_the_witness_and_an_edit_is_caught(marked_ledger):
    harness, _ = _worker(with_lens=True)
    harness.process(_episode("E-1"), issue_count=1)
    harness.ledger.record_floor_policy(fp.LENS_FLOOR, fp.LEVEL_ENFORCED, OFFICER)
    harness.shutdown()
    rows = _chain()
    assert tc.verify_rows(rows) is None
    [row] = [r for r in rows if r["record_kind"] == FLOOR_POLICY_RECORD_KIND]
    assert tc.recompute_current_hash(row) == row["current_hash"]
    assert row["authorized_by"] == OFFICER

    for edit in (lambda r: r["data"].update(level=fp.LEVEL_REPORT),
                 lambda r: r["data"].update(floor="no_such_floor"),
                 lambda r: r["data"].update(set_at="2020-01-01T00:00:00+00:00"),
                 lambda r: r.update(authorized_by="nobody:in.particular")):
        forged = copy.deepcopy(rows)
        [target] = [r for r in forged if r["record_kind"] == FLOOR_POLICY_RECORD_KIND]
        edit(target)
        failing = tc.verify_rows(forged)
        assert failing is not None and failing[0] == target["id"]


# --- the command -------------------------------------------------------------

def _command():
    import importlib.util
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "scripts", "record_floor_policy.py")
    spec = importlib.util.spec_from_file_location("record_floor_policy", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _markers():
    return [(r["data"]["level"], r["authorized_by"]) for r in _chain()
            if r["record_kind"] == FLOOR_POLICY_RECORD_KIND]


def test_the_command_arms_shows_and_releases_the_floor(marked_ledger, monkeypatch, capsys):
    monkeypatch.setenv("POSTGRES_PASSWORD", RAW_PG_CONFIG["password"])
    run = _command().main

    assert run(["--floor", "lens", "--show"]) == 0
    assert "report (not enforced)" in capsys.readouterr().out
    assert _markers() == []                       # --show wrote nothing

    assert run(["--floor", "lens", "--level", "enforced", "--by", OFFICER]) == 0
    assert f"now at enforced, recorded by {OFFICER}" in capsys.readouterr().out
    assert _markers() == [(fp.LEVEL_ENFORCED, OFFICER)]

    assert run(["--floor", "lens", "--level", "enforced", "--by", "someone:else"]) == 0
    assert "already at enforced; nothing written" in capsys.readouterr().out
    assert run(["--floor", "lens", "--show"]) == 0
    assert "enforced since entry" in capsys.readouterr().out

    assert run(["--floor", "lens", "--level", "report", "--by", "cco:d.okafor"]) == 0
    assert _markers() == [(fp.LEVEL_ENFORCED, OFFICER), (fp.LEVEL_REPORT, "cco:d.okafor")]
    assert marked_ledger.floor_enforced_since(fp.LENS_FLOOR) is None
    assert marked_ledger.verify_chain()["ok"] is True


@pytest.mark.parametrize("argv", [
    ["--floor", "lens", "--level", "enforced"],                    # no name
    ["--floor", "lens", "--level", "enforced", "--by", "  "],      # blank name
    ["--floor", "lens"],                                           # neither level nor show
    ["--floor", "lens", "--show", "--level", "report", "--by", OFFICER],
    ["--floor", "evidence-of-nothing", "--show"],                  # unknown floor
    ["--floor", "lens", "--level", "strict", "--by", OFFICER],     # unknown level
])
def test_the_command_refuses_before_it_touches_the_ledger(marked_ledger, monkeypatch, argv):
    monkeypatch.setenv("POSTGRES_PASSWORD", RAW_PG_CONFIG["password"])
    with pytest.raises(SystemExit) as refused:
        _command().main(argv)
    assert refused.value.code == 2
    assert _markers() == []


def test_the_command_has_no_default_credentials(monkeypatch):
    monkeypatch.delenv("ICEBERG_LEDGER_RUNTIME_PASSWORD", raising=False)
    with pytest.raises(SystemExit):
        _command().main(["--floor", "lens", "--show"])


# --- one unreadable cell does not stop the audit ------------------------------

def _overwrite(column, value, where):
    """What someone holding the database could do: switch the immutability
    trigger off and put a bare JSON scalar where a mapping belongs."""
    conn = psycopg2.connect(connect_timeout=2, **RAW_PG_CONFIG)
    conn.autocommit = True
    cur = conn.cursor()
    cur.execute("ALTER TABLE ledger_entries DISABLE TRIGGER USER;")
    cur.execute(f"UPDATE ledger_entries SET {column} = %s::jsonb WHERE {where}", (value,))  # nosec B608 -- fixed test strings
    changed = cur.rowcount
    cur.execute("ALTER TABLE ledger_entries ENABLE TRIGGER USER;")
    conn.close()
    return changed


@pytest.mark.parametrize("scalar", ["5", "true", "1.5", '"text"'])
def test_a_scalar_in_a_decision_output_is_a_violation_not_a_crash(marked_ledger, scalar):
    """Found by the independent check: a bare number in one decision's
    output made verify_chain raise instead of report, so one altered cell
    hid every other finding. The row is reported and the rest still are."""
    worker, _ = _worker(with_lens=True)
    worker.process(_episode("E-1"), issue_count=1)
    worker.process(_episode("E-2"), issue_count=1)
    first = worker.ledger.get_decisions(limit=2)[-1]["id"]
    assert _overwrite("decision_output", scalar, f"id = {int(first)}") == 1

    report = worker.ledger.verify_chain(mode="audit")
    assert report["ok"] is False
    assert any(v.startswith(f"Entry {first}:") for v in report["violations"])
    worker.shutdown()


@pytest.mark.parametrize("scalar", ["5", "true", '"text"'])
def test_a_scalar_in_a_floor_marker_is_a_violation_not_a_crash(marked_ledger, scalar):
    worker, _ = _worker(with_lens=True)
    worker.process(_episode("E-1"), issue_count=1)
    worker.ledger.record_floor_policy(fp.LENS_FLOOR, fp.LEVEL_ENFORCED, OFFICER)
    assert _overwrite("data", scalar, f"record_kind = '{FLOOR_POLICY_RECORD_KIND}'") == 1

    report = worker.ledger.verify_chain(mode="audit")
    marker_id = [r["id"] for r in _chain() if r["record_kind"] == FLOOR_POLICY_RECORD_KIND][0]
    assert report["ok"] is False
    assert any(v.startswith(f"Entry {marker_id}:") for v in report["violations"])
    worker.shutdown()
