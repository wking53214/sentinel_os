"""Reinforcement learning is not a kernel capability (ledger DR-G4-020).

The kernel is domain-blind; `rl` (a cassette's compute_reward) belongs to
GSA-815, the IVR application, which registers it as an opt-in capability of
its own. Nothing in either repo called compute_reward. These tests pin the
kernel side: no kernel cassette enables `rl`, and version labels moved to
strings neither repo has used for other code.
"""

import pytest

import cassette_capabilities as caps
from cassette_schema import CassetteValidationError, validate_cassette
from cassettes.banking_cassette import BankingCassette
from cassettes.ivr_cassette import IvrCassette

# Labels already used for "standard-ivr": the kernel's own up to 2.0.3, and
# GSA-815's copy of the IVR cassette at 2.0.4 and 2.0.5.
_USED_IVR_LABELS = {"1.0.0", "1.1.0", "2.0.0", "2.0.1", "2.0.2", "2.0.3", "2.0.4", "2.0.5"}
_USED_BANKING_LABELS = {"1.0.0", "1.1.0", "2.0.0", "2.0.1", "2.0.2", "2.0.3", "2.0.4"}


def test_ivr_cassette_does_not_enable_rl():
    assert "rl" not in IvrCassette.CAPABILITIES
    assert not hasattr(IvrCassette, "compute_reward")
    assert sorted(validate_cassette(IvrCassette()).snapshot()["capabilities"]) == [
        "routing_topology", "self_healing", "telephony_ingest"]


def test_ivr_version_label_is_new():
    config = IvrCassette().get_config()
    assert config.name == "standard-ivr"
    assert config.version == "2.0.16"
    assert config.version not in _USED_IVR_LABELS


def test_banking_cassette_does_not_enable_rl():
    assert "rl" not in BankingCassette.CAPABILITIES
    assert not hasattr(BankingCassette, "compute_reward")
    assert sorted(validate_cassette(BankingCassette()).snapshot()["capabilities"]) == [
        "routing_topology", "self_healing"]


def test_banking_version_label_is_new():
    config = BankingCassette().get_config()
    assert config.name == "banking-v1"
    assert config.version == "2.0.11"
    assert config.version not in _USED_BANKING_LABELS


def test_the_kernel_registry_has_no_rl_capability():
    assert "rl" not in caps.CAPABILITIES
    assert not hasattr(caps, "CAPABILITY_RL")
    assert not hasattr(caps, "ReinforcementLearning")
    assert not any("compute_reward" in cap.REQUIRED_METHODS for cap in caps.CAPABILITIES.values())


def _ivr_with_rl():
    class IvrWithRl(IvrCassette):
        CAPABILITIES = IvrCassette.CAPABILITIES + ("rl",)

        def compute_reward(self, outcome):
            return 0.0
    return IvrWithRl()


def test_a_cassette_declaring_rl_needs_an_application_to_register_it(monkeypatch):
    """On the kernel alone, "rl" is an unknown capability and validation
    refuses it. An application that owns the contract registers it with
    the validator (GSA-815's rl_capability.py does exactly this), and the
    same cassette then validates."""
    with pytest.raises(CassetteValidationError, match="unknown capability 'rl'"):
        validate_cassette(_ivr_with_rl())

    class ReinforcementLearning:
        NAME = "rl"
        REQUIRED_PARAMETERS = {}
        REQUIRED_METHODS = ("compute_reward",)

    monkeypatch.setitem(caps.CAPABILITIES, "rl", ReinforcementLearning)
    assert "rl" in validate_cassette(_ivr_with_rl()).snapshot()["capabilities"]
