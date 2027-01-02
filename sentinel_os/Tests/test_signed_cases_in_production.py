"""Production records only cases their source signed (owner decision 11).

The source floor was off until a person turned it on, so a deployment where nobody did looked healthy, and a worker that
was taken over could still record a case nobody submitted.
"""
import pytest

import sentinel_worker
from Tests.test_anchor_guard import world  # noqa: F401  (fixture)
from Tests.test_signed_decisions import _rows
from Tests.test_source_statements import _case, _require, place  # noqa: F401  (fixture)
from governance import signet_attestation as sa
from governance.ledger_postgres import PostgreSQLLedger


@pytest.fixture
def production(place, tmp_path, monkeypatch):  # noqa: F811
    """A production worker, as far as its settings go."""
    monkeypatch.setenv("FORTRESS_ENV", "production")
    monkeypatch.delenv("ICEBERG_LEDGER_CONSERVATION_DEV_OVERRIDE", raising=False)
    # SIGNET runs as this test's own account here; in production the two are apart, and that has its own tests.
    monkeypatch.setattr(sa, "_own_account", lambda: -1)
    return place


def _decisions(place):  # noqa: F811
    return [r for r in _rows(place.run) if r["record_kind"] == "governance_decision"]


def _main(place, monkeypatch):  # noqa: F811
    """sentinel_worker.main(), up to where it would take its first job. True when it got there."""
    began = []
    monkeypatch.setattr(sentinel_worker, "_harness_config_from_env", dict)
    monkeypatch.setattr(sentinel_worker, "GovernanceHarness", lambda *a, **k: place.harness)
    monkeypatch.setattr(sentinel_worker, "TransmissionQueue", lambda **k: began.append("queue") or _Stop())
    monkeypatch.setattr(sentinel_worker.SentinelWorker, "run_forever", lambda self: began.append("ran"))
    monkeypatch.setattr(sentinel_worker.signal, "signal", lambda *a: None)
    monkeypatch.setattr(place.harness, "shutdown", lambda: None)
    monkeypatch.setattr("sys.argv", ["sentinel_worker.py"])
    sentinel_worker.main()
    return began == ["queue", "ran"]


class _Stop:
    def close(self):
        pass


def test_the_worker_does_not_start_before_a_person_required_it(production, monkeypatch):
    with pytest.raises(RuntimeError, match="^Security Exception: .*record_floor_policy.py --floor source") as raised:
        _main(production, monkeypatch)
    assert "evidence_source.py" in str(raised.value)
    _require(production)
    assert _main(production, monkeypatch)


@pytest.mark.parametrize("profile", [None, "staging", "development"])
def test_outside_production_it_starts_as_before(place, monkeypatch, profile):  # noqa: F811
    if profile is None:
        monkeypatch.delenv("FORTRESS_ENV", raising=False)
    else:
        monkeypatch.setenv("FORTRESS_ENV", profile)
    assert _main(place, monkeypatch)
    assert place.process_call(_case("N-1"))["error"] is None


def test_a_floor_that_does_not_count_starts_nothing(production, monkeypatch):
    """A row with the right words, by somebody who holds the database login and no person's signature."""
    _require(production)
    row = next(r for r in _rows(production.run) if r["record_kind"] == "floor_policy")
    production.run("ALTER TABLE ledger_entries DISABLE TRIGGER ALL")
    production.run("UPDATE ledger_entries SET authorized_by_sig = NULL WHERE id = %s", row["id"])
    production.run("ALTER TABLE ledger_entries ENABLE TRIGGER ALL")
    with pytest.raises(RuntimeError, match="^Security Exception"):
        _main(production, monkeypatch)


@pytest.mark.parametrize("signed", [False, True])
def test_the_ledger_itself_records_no_decision_before_that(production, monkeypatch, signed):
    """Whatever program asks: this one skips the question the worker puts first."""
    monkeypatch.setattr(PostgreSQLLedger, "source_fault", lambda *a, **k: None)
    case = production.sources.signed(_case("P-1")) if signed else _case("P-1")
    done = production.process_call(case)
    assert done["error"] == sentinel_worker.SOURCE_REFUSED and "nobody has required" in done["detail"]
    assert not _decisions(production)


def test_with_it_a_signed_case_is_recorded_and_an_unsigned_one_is_not(production):
    _require(production)
    assert production.process_call(production.sources.signed(_case("P-1")))["error"] is None
    assert production.process_call(_case("P-2"))["error"] == sentinel_worker.SOURCE_REFUSED
    assert [d["input_data"]["episode_id"] for d in _decisions(production)] == ["P-1"]
    assert production.ledger.verify_chain(mode="full")["ok"]


def test_production_does_not_take_it_down(production, monkeypatch):
    _require(production)
    before = len(_rows(production.run))
    with pytest.raises(ValueError, match="not taken down"):
        production.ledger.record_floor_policy("source", "report", "Dana")
    assert len(_rows(production.run)) == before and production.ledger.source_required()
    # Taken down from somewhere that is not production, it stops production and opens nothing.
    monkeypatch.setenv("FORTRESS_ENV", "staging")
    production.ledger.record_floor_policy("source", "report", "Dana")
    monkeypatch.setenv("FORTRESS_ENV", "production")
    assert production.process_call(_case("P-3"))["error"] == sentinel_worker.SOURCE_REFUSED
    with pytest.raises(RuntimeError, match="^Security Exception"):
        _main(production, monkeypatch)
