"""The twin ship token's environment name (ledger item S28-044).

The operations runbook tells operators to set SENTINEL_TWIN_SHIP_TOKEN,
beside SENTINEL_TWIN_REPLICA_ID and SENTINEL_TWIN_RECEIVER_URL. The code
read only SENTINEL_SHIP_TOKEN, so a twin configured from the runbook stayed
off without a word. Both names are now read: the documented one first, the
older one as a fallback so an existing deployment keeps working, and two
different values refuse to start because nothing can tell which one the
operator meant.
"""
import pytest

import obligation_supersession
import obligation_sweep
from obligation_sweep import ship_token_from_env
from sentinel_worker import _regulatory_deck_from_env

_ENV_VARS = ("SENTINEL_TWIN_REPLICA_ID", "SENTINEL_TWIN_RECEIVER_URL",
             "SENTINEL_TWIN_SHIP_TOKEN", "SENTINEL_SHIP_TOKEN")


@pytest.fixture(autouse=True)
def _clean_twin_env(monkeypatch):
    for var in _ENV_VARS:
        monkeypatch.delenv(var, raising=False)


# ---- the resolver ----

def test_the_documented_name_is_read(monkeypatch):
    monkeypatch.setenv("SENTINEL_TWIN_SHIP_TOKEN", "tok-documented")
    assert ship_token_from_env() == "tok-documented"


def test_the_older_name_is_still_read(monkeypatch):
    monkeypatch.setenv("SENTINEL_SHIP_TOKEN", "tok-older")
    assert ship_token_from_env() == "tok-older"


def test_both_names_with_one_value_is_that_value(monkeypatch):
    monkeypatch.setenv("SENTINEL_TWIN_SHIP_TOKEN", "tok-same")
    monkeypatch.setenv("SENTINEL_SHIP_TOKEN", "tok-same")
    assert ship_token_from_env() == "tok-same"


def test_both_names_with_different_values_is_refused(monkeypatch):
    monkeypatch.setenv("SENTINEL_TWIN_SHIP_TOKEN", "tok-a")
    monkeypatch.setenv("SENTINEL_SHIP_TOKEN", "tok-b")
    with pytest.raises(RuntimeError, match="SENTINEL_TWIN_SHIP_TOKEN") as refused:
        ship_token_from_env()
    # The refusal names both variables and neither value.
    assert "SENTINEL_SHIP_TOKEN" in str(refused.value)
    assert "tok-a" not in str(refused.value) and "tok-b" not in str(refused.value)


def test_an_empty_value_counts_as_unset(monkeypatch):
    monkeypatch.setenv("SENTINEL_TWIN_SHIP_TOKEN", "")
    monkeypatch.setenv("SENTINEL_SHIP_TOKEN", "tok-older")
    assert ship_token_from_env() == "tok-older"


def test_neither_name_is_none():
    assert ship_token_from_env() is None


# ---- the worker's regulatory deck ----

def _set_replica(monkeypatch):
    monkeypatch.setenv("SENTINEL_TWIN_REPLICA_ID", "replica-1")
    monkeypatch.setenv("SENTINEL_TWIN_RECEIVER_URL", "https://twin.example.test")


def test_worker_activates_the_twin_with_the_documented_name(test_ledger, monkeypatch):
    _set_replica(monkeypatch)
    monkeypatch.setenv("SENTINEL_TWIN_SHIP_TOKEN", "tok-documented")
    deck = _regulatory_deck_from_env(test_ledger)
    assert deck._twin_client is not None
    assert deck._twin_client.headers["authorization"] == "Bearer tok-documented"
    deck._twin_client.close()


def test_worker_still_activates_the_twin_with_the_older_name(test_ledger, monkeypatch):
    _set_replica(monkeypatch)
    monkeypatch.setenv("SENTINEL_SHIP_TOKEN", "tok-older")
    deck = _regulatory_deck_from_env(test_ledger)
    assert deck._twin_client.headers["authorization"] == "Bearer tok-older"
    deck._twin_client.close()


def test_worker_refuses_two_different_tokens(test_ledger, monkeypatch):
    _set_replica(monkeypatch)
    monkeypatch.setenv("SENTINEL_TWIN_SHIP_TOKEN", "tok-a")
    monkeypatch.setenv("SENTINEL_SHIP_TOKEN", "tok-b")
    with pytest.raises(RuntimeError, match="SENTINEL_TWIN_SHIP_TOKEN"):
        _regulatory_deck_from_env(test_ledger)


# ---- the two CLIs that talk to the same twin ----

def _fake_cli_infra(monkeypatch, module):
    import httpx as _httpx
    import psycopg2 as _psycopg2

    captured = {}

    class _FakeClient:
        def __init__(self, *, base_url, timeout, headers=None):
            captured["headers"] = headers

        def close(self):
            pass

    class _FakeConn:
        def close(self):
            pass

    monkeypatch.setattr(_httpx, "Client", _FakeClient)
    monkeypatch.setattr(_psycopg2, "connect", lambda dsn: _FakeConn())
    monkeypatch.setattr(module, "sweep", lambda *a, **k: [])
    if module is obligation_sweep:
        import sealed_demographic_channel
        monkeypatch.setattr(sealed_demographic_channel, "SealedDemographicChannel",
                            lambda **kwargs: object())
    return captured


def _argv(module, *extra):
    return [f"{module.__name__}.py", "--ledger-dsn", "x", "--receiver-url", "y",
            "--replica-id", "z", "--dry-run", *extra]


@pytest.mark.parametrize("module", [obligation_sweep, obligation_supersession])
def test_cli_reads_the_documented_name(monkeypatch, module):
    captured = _fake_cli_infra(monkeypatch, module)
    monkeypatch.setenv("SENTINEL_TWIN_SHIP_TOKEN", "tok-documented")
    monkeypatch.setattr("sys.argv", _argv(module))
    module.main()
    assert captured["headers"] == {"Authorization": "Bearer tok-documented"}


@pytest.mark.parametrize("module", [obligation_sweep, obligation_supersession])
def test_cli_still_reads_the_older_name(monkeypatch, module):
    captured = _fake_cli_infra(monkeypatch, module)
    monkeypatch.setenv("SENTINEL_SHIP_TOKEN", "tok-older")
    monkeypatch.setattr("sys.argv", _argv(module))
    module.main()
    assert captured["headers"] == {"Authorization": "Bearer tok-older"}


@pytest.mark.parametrize("module", [obligation_sweep, obligation_supersession])
def test_cli_refuses_two_different_tokens(monkeypatch, module, capsys):
    _fake_cli_infra(monkeypatch, module)
    monkeypatch.setenv("SENTINEL_TWIN_SHIP_TOKEN", "tok-a")
    monkeypatch.setenv("SENTINEL_SHIP_TOKEN", "tok-b")
    monkeypatch.setattr("sys.argv", _argv(module))
    with pytest.raises(SystemExit):
        module.main()
    assert "SENTINEL_TWIN_SHIP_TOKEN" in capsys.readouterr().err


@pytest.mark.parametrize("module", [obligation_sweep, obligation_supersession])
def test_cli_flag_wins_over_the_environment(monkeypatch, module):
    """An explicit --ship-token is used as given, as before; the environment
    is not consulted, so a conflict there does not block it."""
    captured = _fake_cli_infra(monkeypatch, module)
    monkeypatch.setenv("SENTINEL_TWIN_SHIP_TOKEN", "tok-a")
    monkeypatch.setenv("SENTINEL_SHIP_TOKEN", "tok-b")
    monkeypatch.setattr("sys.argv", _argv(module, "--ship-token", "tok-flag"))
    module.main()
    assert captured["headers"] == {"Authorization": "Bearer tok-flag"}
