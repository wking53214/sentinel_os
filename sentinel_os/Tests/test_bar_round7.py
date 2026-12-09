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


# --------------------------------------------------------------------------
# Step 58: R7-3, the twin countersigns one entry per position
# --------------------------------------------------------------------------
def _twin_and_two_commitments(tmp_path, replica_rows):
    import secrets

    import precedent_transparency as pt
    from bar_witness import BarWitness

    lens = "binding_precedent:acme/precedent:1.0"
    profile = {"factors": {"x": {"direction": "higher", "bands": [10, 20]},
                           "y": {"direction": "lower", "bands": [5, 50]}}}
    signer_priv, signer_pub = bpf.generate_keypair()
    twin_priv = bpf.generate_keypair()[0]
    roster = {"r1": bpf.generate_keypair()[1], "r2": bpf.generate_keypair()[1]}
    twin = BarWitness("acme", signer_pub, twin_priv, str(tmp_path / "twin"), roster, lens,
                      replica_rows, profile)
    grid = pt.grid_of(profile)

    def commitment():
        cells = list(bpf.grid_cells(grid["sizes"]))
        opening = [[False, secrets.token_hex(16)] for _ in cells]
        root = bpf.tree_levels([bpf.leaf_hash(c, b, s) for c, (b, s) in zip(cells, opening)])[-1][0]
        body = {"schema": bpf.COMMITMENT_SCHEMA, "counterparty": "acme", "grid": grid, "seq": 0,
                "prev_digest": bpf.GENESIS, "lens_identity": lens, "roster": dict(roster),
                "last_row_id": 0, "map_root": root}
        body["digest"] = bpf.entry_digest(body)
        body["signer_sig"] = bpf.sign(bpf.entry_body(body), signer_priv)
        return body, opening
    return twin, commitment(), commitment()


def test_two_concurrent_entries_for_one_position_get_one_countersignature(tmp_path):
    import threading
    import time

    from bar_witness import WitnessRefusal

    def slow_replica():
        time.sleep(0.3)               # the window a slow replica read gives
        return []

    twin, (first, opening_first), (second, opening_second) = _twin_and_two_commitments(
        tmp_path, slow_replica)
    assert first["digest"] != second["digest"]
    results = {}

    def ask(name, entry, opening):
        try:
            results[name] = twin.countersign(entry, opening)
        except WitnessRefusal as exc:
            results[name] = exc

    threads = [threading.Thread(target=ask, args=("a", first, opening_first)),
               threading.Thread(target=ask, args=("b", second, opening_second))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    signed = [r for r in results.values() if isinstance(r, str)]
    refused = [r for r in results.values() if isinstance(r, WitnessRefusal)]
    assert len(signed) == 1 and len(refused) == 1, results
    assert "BROKEN_CHAIN" in str(refused[0])
    assert len(twin.chain()) == 1


def test_the_same_entry_asked_twice_gets_the_same_countersignature(tmp_path):
    twin, (entry, opening), _ = _twin_and_two_commitments(tmp_path, lambda: [])
    assert twin.countersign(entry, opening) == twin.countersign(entry, opening)
    assert len(twin.chain()) == 1


# --------------------------------------------------------------------------
# Step 59: R7-4, a bar is not read from a row the rule could not have written
# --------------------------------------------------------------------------
def _approval_row(row_id, bands, lens="binding_precedent:acme/precedent:1.0"):
    return {"id": row_id, "record_kind": "governance_decision", "current_hash": f"h{row_id}",
            "decision_output": {"live_lenses": {lens: {
                "bands": bands, "outcome": "favourable", "binding": True,
                "status": "consistent", "pool_size": 0, "against": [], "against_count": 0}}}}


_PROFILE_59 = {
    "factors": {"x": {"direction": "higher", "bands": [10, 20]},
                "y": {"direction": "lower", "bands": [5, 50]}},
    "outcome_field": "approved", "favourable_values": [True], "adverse_values": [False],
    "on_break": "flag", "review_field": "review", "break_reasons": ["b"],
    "exception_reasons": ["e"], "bar_moving_reasons": [], "pool_limit": 1000,
    "cited_precedents": 3, "counterparty_id": "acme",
}


@pytest.mark.parametrize("bands", [{"x": 99, "y": -9}, {"x": -1, "y": 99}, {"x": 1.0, "y": 0},
                                   {"x": True, "y": 0}, {"x": 1}])
def test_a_bar_is_not_read_from_bands_the_rule_could_not_write(bands):
    import precedent_transparency as pt

    with pytest.raises(ValueError, match="not one the rule writes"):
        pt.bar_bits([_approval_row(1, bands)], "binding_precedent:acme/precedent:1.0",
                    _PROFILE_59)


def test_a_bar_is_still_read_from_honest_bands():
    import precedent_transparency as pt

    out = pt.bar_bits([_approval_row(1, {"x": 1, "y": 1})],
                      "binding_precedent:acme/precedent:1.0", _PROFILE_59)
    assert any(out["bits"])


def test_the_twin_will_not_countersign_a_bar_built_from_such_a_row(tmp_path):
    import secrets

    import precedent_transparency as pt
    from bar_witness import BarWitness, WitnessRefusal

    lens = "binding_precedent:acme/precedent:1.0"
    rows = [_approval_row(1, {"x": 99, "y": -9})]
    signer_priv, signer_pub = bpf.generate_keypair()
    roster = {"r1": bpf.generate_keypair()[1], "r2": bpf.generate_keypair()[1]}
    twin = BarWitness("acme", signer_pub, bpf.generate_keypair()[0], str(tmp_path / "twin"),
                      roster, lens, lambda: rows, _PROFILE_59)
    grid = pt.grid_of(_PROFILE_59)
    cells = list(bpf.grid_cells(grid["sizes"]))
    opening = [[False, secrets.token_hex(16)] for _ in cells]
    root = bpf.tree_levels([bpf.leaf_hash(c, b, s) for c, (b, s) in zip(cells, opening)])[-1][0]
    body = {"schema": bpf.COMMITMENT_SCHEMA, "counterparty": "acme", "grid": grid, "seq": 0,
            "prev_digest": bpf.GENESIS, "lens_identity": lens, "roster": dict(roster),
            "last_row_id": 1, "map_root": root}
    body["digest"] = bpf.entry_digest(body)
    body["signer_sig"] = bpf.sign(bpf.entry_body(body), signer_priv)
    with pytest.raises(WitnessRefusal, match="the bar cannot be read from my replica's rows"):
        twin.countersign(body, opening)
