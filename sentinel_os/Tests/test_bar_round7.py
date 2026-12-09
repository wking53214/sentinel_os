"""Round 7 fixes (Steps 55 to 59). Each test is the red team's attack, turned
round: the attack is refused. The attacks themselves are kept in the
Graveyard note for round 7.
"""
import pytest

import bar_proofs as bpf
from Tests.test_bar_proofs import PINS, SIGNER_PRIV, UP_FROM_11, Chain, _witness


def _resign(entry):
    entry["digest"] = bpf.entry_digest(entry)
    entry["signer_sig"] = bpf.sign(bpf.entry_body(entry), SIGNER_PRIV)
    _witness(entry)


# --------------------------------------------------------------------------
# Step 55: R7-5, an entry's number is an int
# --------------------------------------------------------------------------
@pytest.mark.parametrize("odd_seq", [1.0, True])
def test_an_entry_numbered_with_a_float_or_a_bool_is_refused(odd_seq):
    ch = Chain()
    ch.commit(set())
    ch.commit(UP_FROM_11)
    ch.entries[1]["seq"] = odd_seq
    _resign(ch.entries[1])
    assert bpf.check_chain(ch.entries, PINS) == "BROKEN_CHAIN at seq 1"


def test_an_honest_chain_still_passes():
    ch = Chain()
    ch.commit(set())
    ch.commit(UP_FROM_11)
    assert bpf.check_chain(ch.entries, PINS) is None
