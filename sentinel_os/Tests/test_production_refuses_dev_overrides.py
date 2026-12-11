"""A production profile never accepts the developer-only overrides.

ICEBERG_LEDGER_CONSERVATION_DEV_OVERRIDE lets a decision be written with no
conservation check, and ICEBERG_LEDGER_ATTESTATION_DEV_OVERRIDE lets rows be
written unsigned. Both used to print a warning and carry on under
FORTRESS_ENV=production. Now the ledger refuses to start with either set
there, and the two checks that read them ignore them there. Outside
production both overrides behave as before.
"""
import pytest

from governance import authorized_by_attestation as att
from governance import ledger_postgres as lp
from governance.ledger_postgres import PostgreSQLLedger
from twin_custody import HEAD_ANCHOR_ENV

CONSERVATION = lp.ENV_CONSERVATION_DEV_OVERRIDE
ATTESTATION = att.ENV_DEV_OVERRIDE
# Nothing listens on port 1: a refusal here proves it comes before any
# database connection is opened.
_NO_DATABASE = dict(host="127.0.0.1", port=1, dbname="iceberg",
                    user="iceberg", password="iceberg")


@pytest.fixture
def production(tmp_path, monkeypatch):
    """A production profile with an anchor, and both overrides cleared (the
    suite's conftest sets the conservation one for every test)."""
    monkeypatch.setenv("FORTRESS_ENV", "production")
    monkeypatch.setenv(HEAD_ANCHOR_ENV, str(tmp_path / "ledger.anchor"))
    monkeypatch.delenv(CONSERVATION, raising=False)
    monkeypatch.delenv(ATTESTATION, raising=False)
    return monkeypatch


@pytest.mark.parametrize("name", [CONSERVATION, ATTESTATION])
@pytest.mark.parametrize("value", ["1", "true", "yes", "on", " TRUE "])
def test_ledger_refuses_to_start_with_an_override_in_production(production, name, value):
    production.setenv(name, value)
    with pytest.raises(RuntimeError, match=rf"^Security Exception: .*{name}"):
        PostgreSQLLedger(**_NO_DATABASE)


def test_refusal_names_both_when_both_are_set(production):
    production.setenv(CONSERVATION, "1")
    production.setenv(ATTESTATION, "1")
    with pytest.raises(RuntimeError) as raised:
        PostgreSQLLedger(**_NO_DATABASE)
    assert CONSERVATION in str(raised.value) and ATTESTATION in str(raised.value)


@pytest.mark.parametrize("value", ["", "0", "false", "no", "off"])
def test_a_falsy_override_is_not_a_refusal(production, value):
    """A falsy value leaves the override off, so it is not what stops the
    start: the ledger gets past this check and fails only on the missing
    database."""
    production.setenv(CONSERVATION, value)
    production.setenv(ATTESTATION, value)
    with pytest.raises(Exception) as raised:
        PostgreSQLLedger(**_NO_DATABASE)
    assert "developer-only override" not in str(raised.value)


def test_the_checks_ignore_the_overrides_in_production(production):
    production.setenv(CONSERVATION, "1")
    production.setenv(ATTESTATION, "1")
    assert lp.conservation_boundary_waived() is False
    assert att.enforcement_required() is True


@pytest.mark.parametrize("environment_name", [None, "staging", "Production", "production "])
def test_outside_production_the_overrides_still_work(monkeypatch, environment_name):
    if environment_name is None:
        monkeypatch.delenv("FORTRESS_ENV", raising=False)
    else:
        monkeypatch.setenv("FORTRESS_ENV", environment_name)
    monkeypatch.setenv(CONSERVATION, "1")
    monkeypatch.setenv(ATTESTATION, "1")
    assert lp.conservation_boundary_waived() is True
    assert att.enforcement_required() is False
