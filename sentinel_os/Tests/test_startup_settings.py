"""test_startup_settings -- a safety setting that is misspelt stops the start, and is not read as "off"."""
import pytest

import api_key_auth
import startup_settings
from Tests.conftest import PG_CONFIG
from governance.ledger_postgres import PostgreSQLLedger


@pytest.mark.parametrize("name", ["Production", "production ", "produciton", "prod", "PRODUCTION", "live", "1"])
def test_a_misspelt_production_switch_starts_nothing(monkeypatch, name):
    monkeypatch.setenv("FORTRESS_ENV", name)
    with pytest.raises(RuntimeError, match="FORTRESS_ENV is"):
        PostgreSQLLedger(host=PG_CONFIG["host"], port=1, dbname="none", user="u", password="p")
    with pytest.raises(RuntimeError, match="FORTRESS_ENV is"):
        api_key_auth.APIKeyManager()


@pytest.mark.parametrize("name", [None, "", *startup_settings.PROFILES])
def test_a_known_name_or_none_passes(monkeypatch, name):
    monkeypatch.delenv("SENTINEL_EPISTEMIC_MODE", raising=False)
    monkeypatch.delenv("FORTRESS_ENV", raising=False) if name is None else monkeypatch.setenv("FORTRESS_ENV", name)
    startup_settings.check_settings()


@pytest.mark.parametrize("mode", ["STRCIT", "termnal", "on", " "])
def test_a_misspelt_strictness_stops_production_and_only_production(monkeypatch, mode):
    monkeypatch.setenv("SENTINEL_EPISTEMIC_MODE", mode)
    monkeypatch.delenv("FORTRESS_ENV", raising=False)
    startup_settings.check_settings()
    monkeypatch.setenv("FORTRESS_ENV", "production")
    with pytest.raises(RuntimeError, match="SENTINEL_EPISTEMIC_MODE is"):
        PostgreSQLLedger(host=PG_CONFIG["host"], port=1, dbname="none", user="u", password="p")


@pytest.mark.parametrize("mode", [None, "", "record", "terminal", " Strict "])
def test_a_strictness_that_is_read_as_written_passes_in_production(monkeypatch, mode):
    monkeypatch.setenv("FORTRESS_ENV", "production")
    monkeypatch.delenv("SENTINEL_EPISTEMIC_MODE", raising=False)
    if mode is not None:
        monkeypatch.setenv("SENTINEL_EPISTEMIC_MODE", mode)
    startup_settings.check_settings()
