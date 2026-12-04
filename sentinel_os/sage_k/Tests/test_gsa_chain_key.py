"""A keyed GSA chain cannot be forged by a sender who lacks the key (history sweep DR-G6-017).

Without a key the chain's history comes from the incoming envelope, so a sender can build a consistent forged chain;
these tests pin both that limit and the keyed mode that closes it."""
import asyncio
import os
import sys
from dataclasses import replace
from types import MappingProxyType

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from sage_k.gsa_adapter import GsaContextEnvelope, GsaUniversalAdapter, compute_state_signature  # noqa: E402


class _Echo:
    def execute_governance_logic(self, envelope):
        return replace(envelope, status_string="ECHO_OK")


def _envelope(history, iteration, interlock, payload=None, **extra):
    headers = {"gsa_chain_history": list(history), "gsa_loop_iteration": iteration,
               "gsa_interlock_hash": interlock, **extra}
    return GsaContextEnvelope(payload_data=payload or {"x": 1}, session_state_mapping={},
                              header_mapping=MappingProxyType(headers))


def _forged_two_link(key=None):
    """A sender-built chain: seed, then a link the sender signs itself over the payload it sends."""
    seed = "SENDER_SEED"
    probe = _envelope([seed, "ANY"], 1, "")
    return _envelope([seed, "ANY"], 1, compute_state_signature(seed, 1, probe, key=key))


def _run(adapter, envelope):
    return asyncio.run(adapter.process_payload(envelope))


def test_an_unkeyed_adapter_accepts_a_chain_the_sender_forged():
    out = _run(GsaUniversalAdapter(_Echo()), _forged_two_link())
    assert out.status_string == "ECHO_OK"   # the documented limit of the unkeyed mode


def test_a_keyed_adapter_refuses_a_chain_forged_without_the_key():
    out = _run(GsaUniversalAdapter(_Echo(), chain_key=os.urandom(32)), _forged_two_link())
    assert out.status_string.startswith("GSA_CHAIN_BREAK")


def test_a_keyed_chain_built_by_key_holders_verifies_and_a_tampered_payload_does_not():
    key = os.urandom(32)
    first = _run(GsaUniversalAdapter(_Echo(), chain_key=key), _envelope(["SEED"], 0, ""))
    assert first.status_string == "ECHO_OK"
    second = _run(GsaUniversalAdapter(_Echo(), chain_key=key), first)
    assert second.status_string == "ECHO_OK"
    tampered = replace(first, payload_data={"x": 2})
    assert _run(GsaUniversalAdapter(_Echo(), chain_key=key), tampered).status_string.startswith("GSA_CHAIN_BREAK")
    other_key = _run(GsaUniversalAdapter(_Echo(), chain_key=os.urandom(32)), first)
    assert other_key.status_string.startswith("GSA_CHAIN_BREAK")


def test_a_keyed_adapter_refuses_anchor_reentry_it_cannot_verify():
    env = _envelope(["SEED"], 0, "SAME", gsa_reentry_target_id="a1", gsa_static_anchors={"a1": "SAME"})
    out = _run(GsaUniversalAdapter(_Echo(), chain_key=os.urandom(32)), env)
    assert out.status_string.startswith("GSA_UNVERIFIABLE")


def test_an_empty_key_is_refused():
    with pytest.raises(ValueError):
        GsaUniversalAdapter(_Echo(), chain_key=b"")


def test_the_key_comes_from_gsa_chain_key_when_none_is_passed(monkeypatch):
    monkeypatch.delenv("FORTRESS_ENV", raising=False)
    monkeypatch.setenv("GSA_CHAIN_KEY", "env-test-key")
    assert GsaUniversalAdapter(_Echo())._chain_key == b"env-test-key"


def test_a_passed_key_wins_over_the_environment(monkeypatch):
    monkeypatch.setenv("GSA_CHAIN_KEY", "env-test-key")
    assert GsaUniversalAdapter(_Echo(), chain_key=b"passed")._chain_key == b"passed"


def test_production_refuses_an_unkeyed_adapter(monkeypatch):
    monkeypatch.setenv("FORTRESS_ENV", "production")
    monkeypatch.delenv("GSA_CHAIN_KEY", raising=False)
    with pytest.raises(RuntimeError, match="GSA_CHAIN_KEY"):
        GsaUniversalAdapter(_Echo())
    monkeypatch.setenv("GSA_CHAIN_KEY", "")
    with pytest.raises(RuntimeError, match="GSA_CHAIN_KEY"):
        GsaUniversalAdapter(_Echo())


def test_production_accepts_a_provisioned_key(monkeypatch):
    monkeypatch.setenv("FORTRESS_ENV", "production")
    monkeypatch.setenv("GSA_CHAIN_KEY", "env-test-key")
    assert GsaUniversalAdapter(_Echo())._chain_key == b"env-test-key"


def test_outside_production_an_unset_key_keeps_the_unkeyed_chain(monkeypatch):
    monkeypatch.delenv("FORTRESS_ENV", raising=False)
    monkeypatch.delenv("GSA_CHAIN_KEY", raising=False)
    assert GsaUniversalAdapter(_Echo())._chain_key is None
