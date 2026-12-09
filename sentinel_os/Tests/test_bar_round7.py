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


# --------------------------------------------------------------------------
# Step 56: R7-1, one reviewer is one key however it is spelled
# --------------------------------------------------------------------------
_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"


def _respell(pub_b64):
    """The same 32 byte key, written with other unused bits in its last character."""
    index = _ALPHABET.index(pub_b64[42])
    other = (index & ~3) | ((index & 3) ^ 1)
    return pub_b64[:42] + _ALPHABET[other] + pub_b64[43:]


def test_a_key_listed_under_two_spellings_is_one_key():
    one, two = bpf.generate_keypair()[1], bpf.generate_keypair()[1]
    roster = {"r1": one, "r1_again": _respell(one), "r3": two}
    assert bpf.roster_problem(roster) is not None


def test_a_key_that_is_not_written_canonically_is_refused():
    one, two = bpf.generate_keypair()[1], bpf.generate_keypair()[1]
    assert bpf.roster_problem({"r1": one, "r2": two}) is None
    assert bpf.roster_problem({"r1": _respell(one), "r2": two}) is not None
    assert bpf.roster_problem({"r1": one + "\n", "r2": two}) is not None
    assert bpf.roster_problem({"r1": "AAAA", "r2": two}) is not None


def test_one_signature_under_two_names_is_no_quorum():
    keys = [bpf.generate_keypair() for _ in range(3)]
    roster = {"r1": keys[0][1], "r1_again": _respell(keys[0][1]), "r3": keys[2][1]}
    terms = {"anything": "the reviewers were meant to approve"}
    sig = bpf.sign(terms, keys[0][0])
    assert bpf.quorum_signed(terms, {"r1": sig, "r1_again": sig}, roster) is False


# --------------------------------------------------------------------------
# Step 57: R7-2, every commitment names the roster in force
# --------------------------------------------------------------------------
def test_a_commitment_that_names_no_roster_breaks_the_chain():
    from Tests.test_bar_proofs import LENS

    ch = Chain()
    ch.commit(set())
    ch.commit(UP_FROM_11)
    ch.commit(UP_FROM_11, identity=LENS)
    ch.entries[2].pop("roster")
    _resign(ch.entries[2])
    out = bpf.check_chain(ch.entries, PINS)
    assert out == "BAD_ROSTER at seq 2: a commitment names the roster in force"


def test_a_window_from_a_commitment_folds_the_same_lens_as_the_whole_chain():
    from Tests.test_bar_proofs import LENS2, R1, R2

    ch = Chain()
    ch.commit(set())
    ch.commit(UP_FROM_11)
    ch.commit(UP_FROM_11)
    ch.notice(UP_FROM_11, {"r1": R1[0], "r2": R2[0]})
    assert bpf.check_chain(ch.entries, PINS) is None
    assert bpf.lens_now(ch.entries, "acme") == LENS2
    assert bpf.lens_now(ch.entries[2:], "acme") == LENS2
