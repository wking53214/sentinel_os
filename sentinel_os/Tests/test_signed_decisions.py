"""
test_signed_decisions -- the worker signs its decision rows, and the checkers expect it.

A governance_decision row named no identity, and only a row that names one is signed, so the
rows that matter most were held by the unkeyed chain alone. The harness now puts its service
name on each, and a decision_attestation row says that from there on a decision without a name
or a signature is not one the service wrote.

Requires a live Postgres (PG_CONFIG in Tests/conftest.py) whose user may create databases.
"""

import importlib.util
import json
import os

import pytest

import sentinel_worker
import twin_custody as tc
from Tests.conftest import PG_CONFIG
from Tests.test_anchor_guard import _KEY, world  # noqa: F401  (fixture)
from canonical_fields import ATTESTATION_POLICY_CANONICAL_FIELDS, DECISION_ATTESTATION_RECORD_KIND
from cassettes.mortgage_cassette import MortgageCassette
from cns.gate import subject_digest
from governance import authorized_by_attestation as att
from governance_harness import GovernanceHarness

_TOOL = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                     "tools", "verify_receipts.py")
_spec = importlib.util.spec_from_file_location("verify_receipts", _TOOL)
verify_receipts = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(verify_receipts)

SERVICE = "sentinel_worker:mortgage"
_CONFIG = {"postgres_host": PG_CONFIG["host"], "postgres_port": PG_CONFIG["port"],
           "postgres_user": PG_CONFIG["user"], "postgres_password": PG_CONFIG["password"]}


class _Yes:
    def safety_check(self, *args, **kwargs):
        return {"safe": True, "reasoning": "fine", "model_identity": "m", "cost": None}


@pytest.fixture
def harness(world):  # noqa: F811
    open_ledger, _, _ = world
    opened = []

    def start(service=SERVICE):
        opened.append(GovernanceHarness({**_CONFIG, "postgres_db": open_ledger.dbname},
                                        MortgageCassette(), decider=_Yes(),
                                        service_identity=service))
        return opened[-1]
    yield start
    for each in opened:
        each.shutdown()


def _decide(harness, episode_id):  # noqa: F811
    episode, issues = sentinel_worker._payload_to_episode(harness.cassette, {
        "episode_id": episode_id, "requested": {"amount": 300000.0},
        "actual": {"amount": 250000.0},
        "outcome_reasons": ["reduced based on updated appraisal value on file"]})
    assert harness.process(episode, issues)["decision_recorded"]


def _rows(run):
    return [dict(zip(tc.SHIPPED_COLUMNS, r)) for r in run(
        f"SELECT {', '.join(tc.SHIPPED_COLUMNS)} FROM ledger_entries ORDER BY id")]


def _insert(run, row):
    columns = [c for c in tc.SHIPPED_COLUMNS if c not in ("id", "timestamp")]
    run(f"INSERT INTO ledger_entries ({', '.join(columns)}) "
        f"VALUES ({', '.join(['%s'] * len(columns))})",
        *[json.dumps(row[c]) if isinstance(row[c], (dict, list)) else row[c] for c in columns])


def _forge(run, **changes):
    """A decision row added by somebody who has the database and no key: a copy
    of a real one with a correct plain chain."""
    rows = _rows(run)
    row = dict(next(r for r in rows if r["record_kind"] == "governance_decision"))
    row.update(changes, reason="forged", previous_hash=rows[-1]["current_hash"],
               input_data={**row["input_data"], "episode_id": "FORGED"})
    row["subject_digest"] = subject_digest(row["input_data"])
    row["current_hash"] = tc.recompute_current_hash(row)
    _insert(run, row)
    return _rows(run)


def test_a_decision_row_names_the_service_and_its_signature_holds(world, harness):  # noqa: F811
    _, run, _ = world
    started = harness()
    _decide(started, "S-1")
    row = _rows(run)[-1]
    assert row["record_kind"] == "governance_decision"
    assert row["authorized_by"] == SERVICE
    assert row["authorized_by_sig"].startswith("abv3.")
    assert tc.verify_row_attestation(row, _KEY.encode())[0] == att.STATUS_OK
    assert started.ledger.verify_chain()["ok"]


@pytest.mark.parametrize("changes, missing", [
    ({"authorized_by": None, "authorized_by_sig": None}, "no service identity and no signature"),
    ({"authorized_by_sig": None}, "carries no signature"),
])
def test_an_unsigned_decision_after_the_marker_is_unattested_everywhere(
        world, harness, tmp_path, changes, missing):  # noqa: F811
    _, run, anchor = world
    started = harness()
    _decide(started, "S-1")
    rows = _forge(run, **changes)
    forged = rows[-1]["id"]

    violations = started.ledger.verify_chain(mode="audit")["violations"]
    assert len(violations) == 1, violations
    assert violations[0].startswith(f"Entry {forged}: UNATTESTED") and missing in violations[0]
    for keys in (None, _KEY.encode()):
        failing = tc.verify_rows(rows, keys)
        assert failing[:2] == (forged, tc.VIOLATION_UNATTESTED) and missing in failing[2]
    verdict = verify_receipts.verify(rows, tc.read_head_anchor(str(anchor)),
                                     att.KeySet(_KEY.encode()))
    assert verdict[:2] == (tc.VIOLATION_UNATTESTED, forged)


def test_a_signature_moved_from_another_decision_does_not_hold(world, harness):  # noqa: F811
    _, run, _ = world
    started = harness()
    _decide(started, "S-1")
    rows = _forge(run)
    violations = started.ledger.verify_chain(mode="audit")["violations"]
    assert any(v.startswith(f"Entry {rows[-1]['id']}: authorized_by") for v in violations)


def test_rows_before_the_marker_are_untouched_and_it_is_written_once(world, harness):  # noqa: F811
    _, run, _ = world
    before = harness(service=None)
    _decide(before, "OLD-1")
    assert _rows(run)[-1]["authorized_by"] is None
    started = harness()
    harness()
    _decide(started, "NEW-1")
    rows = _rows(run)
    markers = [r for r in rows if r["record_kind"] == DECISION_ATTESTATION_RECORD_KIND]
    assert len(markers) == 1 and markers[0]["authorized_by"] == SERVICE
    assert started.ledger.verify_chain()["ok"]
    assert tc.verify_rows(rows, _KEY.encode()) is None


def test_an_unsigned_ledger_gets_no_marker(world, harness, monkeypatch):  # noqa: F811
    _, run, _ = world
    monkeypatch.delenv(tc.HEAD_ANCHOR_ENV)
    monkeypatch.delenv(att.ENV_KEY)
    monkeypatch.setenv(att.ENV_DEV_OVERRIDE, "1")
    _decide(harness(), "S-1")
    assert {r["record_kind"] for r in _rows(run)} == {"cassette_binding", "governance_decision"}


def test_the_old_marker_still_hashes_as_it_did():
    """The two fields every existing chain's attestation_policy row was hashed over."""
    assert ATTESTATION_POLICY_CANONICAL_FIELDS == ("key_fingerprint", "enforced_at")


def test_the_worker_hands_its_service_name_to_the_harness(monkeypatch):
    seen = {}

    class _Stop(Exception):
        pass

    def fake(config, cassette, **kwargs):
        seen.update(kwargs)
        raise _Stop()

    monkeypatch.setattr(sentinel_worker, "GovernanceHarness", fake)
    monkeypatch.setattr(sentinel_worker, "_harness_config_from_env", dict)
    monkeypatch.setattr(sentinel_worker, "_cassette_from_env", MortgageCassette)
    monkeypatch.setattr("sys.argv", ["sentinel_worker.py"])
    with pytest.raises(_Stop):
        sentinel_worker.main()
    assert seen["service_identity"] == SERVICE
