"""test_startup_settings -- a safety setting that is misspelt stops the start, and is not read as "off"."""
import os
import subprocess
import sys

import pytest

import api_key_auth
import startup_settings
import twin_probe
from Tests.conftest import PG_CONFIG
from governance.ledger_postgres import PostgreSQLLedger
from governance.signet_attestation import ENV_REGISTRY, ENV_ROOT_KEY, verifier_from_env
from sage_k.gsa_adapter import GsaUniversalAdapter


@pytest.mark.parametrize("name", ["Production", "production ", "produciton", "prod", "PRODUCTION", "live", "1"])
def test_a_misspelt_production_switch_starts_nothing(monkeypatch, name):
    monkeypatch.setenv("FORTRESS_ENV", name)
    with pytest.raises(RuntimeError, match="FORTRESS_ENV is"):
        PostgreSQLLedger(host=PG_CONFIG["host"], port=1, dbname="none", user="u", password="p")
    for start in (
            api_key_auth.APIKeyManager, twin_probe.is_production, lambda: GsaUniversalAdapter(object()),
            lambda: PostgreSQLLedger.provision(host="", port=1, dbname="", user="", password="",
                                               runtime_user="", runtime_password="")):
        with pytest.raises(RuntimeError, match="FORTRESS_ENV is"):
            start()
    monkeypatch.setenv(ENV_REGISTRY, "r")
    monkeypatch.setenv(ENV_ROOT_KEY, "k")
    with pytest.raises(RuntimeError, match="FORTRESS_ENV is"):
        verifier_from_env()


def test_the_audit_log_does_not_load_under_a_misspelt_switch():
    done = subprocess.run([sys.executable, "-c", "import sage_k.kernel"], capture_output=True, text=True, timeout=60,
                          cwd=os.path.dirname(startup_settings.__file__), env={**os.environ, "FORTRESS_ENV": "Production"})
    assert done.returncode and "FORTRESS_ENV is 'Production'" in done.stderr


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
