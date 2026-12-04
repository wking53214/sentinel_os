"""Reinforcement learning is not a kernel capability (ledger DR-G4-020).

The kernel is domain-blind; `rl` (a cassette's compute_reward) belongs to
GSA-815, the IVR application, which registers it as an opt-in capability of
its own. Nothing in either repo called compute_reward. These tests pin the
kernel side: no kernel cassette enables `rl`, and version labels moved to
strings neither repo has used for other code.
"""

from cassette_schema import validate_cassette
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
    assert config.version == "2.0.6"
    assert config.version not in _USED_IVR_LABELS


def test_banking_cassette_does_not_enable_rl():
    assert "rl" not in BankingCassette.CAPABILITIES
    assert not hasattr(BankingCassette, "compute_reward")
    assert sorted(validate_cassette(BankingCassette()).snapshot()["capabilities"]) == [
        "routing_topology", "self_healing"]


def test_banking_version_label_is_new():
    config = BankingCassette().get_config()
    assert config.name == "banking-v1"
    assert config.version == "2.0.5"
    assert config.version not in _USED_BANKING_LABELS
