"""Round 6, R6-1 (Step 46): the watched lens is pinned.

The chain may name only the lens the twin pinned, and only a valid notice
(a quorum of the roster in force) from the lens in force moves the watch to
another lens of the same counterparty. A commitment under a decoy lens is
therefore refused by every checker, the twin and the ledger alike.
"""
import pytest

import bar_proofs as bpf
from bar_witness import BarWitness, WitnessRefusal
from Tests.test_bar_ledger_rows import SIGNER, _entry, _seal, _three, ledger  # noqa: F401  (fixture)
from Tests.test_floor_policy import marked_ledger  # noqa: F401  (fixture)
from Tests.test_bar_proofs import (CELLS, LENS, LENS2, PINS, R1, R2, ROSTER, SIGNER_PUB, UP_FROM_11,
                                   WITNESS_PRIV, ZENITH_LENS, Chain, _base)


def test_the_genesis_commitment_must_name_the_pinned_lens():
    ch = Chain()
    ch.commit(set(), identity=LENS2)
    assert bpf.check_chain(ch.entries, PINS) == "BAD_LENS at seq 0: the genesis lens is not the pinned one"


def test_a_commitment_under_a_decoy_lens_is_refused_when_no_notice_moved_the_watch():
    ch = _base()
    ch.commit(set(), identity=LENS2)
    assert bpf.check_chain(ch.entries, PINS) == "LENS_NOT_IN_FORCE at seq 3"


def test_an_invalid_notice_moves_nothing():
    ch = _base()
    ch.notice(UP_FROM_11, {"r1": R1[0]})          # one signer of a two-reviewer roster
    ch.commit(set(), identity=LENS2)
    assert bpf.check_chain(ch.entries, PINS) == "LENS_NOT_IN_FORCE at seq 4"


def test_a_valid_notice_from_the_lens_in_force_moves_the_watch_and_only_that():
    ch = _base()
    ch.notice(UP_FROM_11, {"r1": R1[0], "r2": R2[0]})
    assert bpf.lens_now(ch.entries, "acme") == LENS2
    ch.commit(set(), identity=LENS2)
    assert bpf.check_chain(ch.entries, PINS) is None
    ch.commit(set(), identity=LENS)                # the old lens commits no more
    assert bpf.check_chain(ch.entries, PINS) == "LENS_NOT_IN_FORCE at seq 5"


def test_a_notice_must_move_the_watch_from_the_lens_in_force():
    ch = _base()
    ch.notice(UP_FROM_11, {"r1": R1[0], "r2": R2[0]})
    ch.notice(UP_FROM_11, {"r1": R1[0], "r2": R2[0]})   # from LENS again, which no longer holds the watch
    assert bpf.check_chain(ch.entries, PINS) == "NOTICE_NOT_FROM_LENS_IN_FORCE at seq 4"


def test_a_notice_may_not_move_the_watch_to_another_counterparty():
    ch = _base()
    bits = [tuple(c) in UP_FROM_11 for c in CELLS]
    ch._seal({"schema": bpf.NOTICE_SCHEMA, "from_identity": LENS, "to_identity": ZENITH_LENS,
              "reason": "tightening", "retracted_root": None,
              "_signers": {"r1": R1[0], "r2": R2[0]}}, bits)
    ch.commit(set(), identity=LENS)
    assert bpf.check_chain(ch.entries, PINS) == "BAD_LENS at seq 3"


def test_the_pins_must_name_a_lens_of_their_own_counterparty():
    assert bpf.pins_problem(dict(PINS, lens=None)) == "the pins name no lens of the counterparty"
    assert bpf.pins_problem(dict(PINS, lens=ZENITH_LENS)) == "the pins name no lens of the counterparty"
    without = {k: v for k, v in PINS.items() if k != "lens"}
    assert bpf.pins_problem(without) == "the pins name no lens of the counterparty"
    assert bpf.check_chain(_base().entries, without).startswith("BAD_PINS")


def test_lens_now_is_the_lens_the_chain_watches():
    assert bpf.lens_now([], "acme") is None
    ch = _base()
    assert bpf.lens_now(ch.entries, "acme") == LENS
    ch.notice(UP_FROM_11, {"r1": R1[0], "r2": R2[0]})
    ch.commit(set(), identity=LENS2)
    assert bpf.lens_now(ch.entries, "acme") == LENS2
    # a window that starts at a commitment folds to the same lens
    assert bpf.lens_now(ch.entries[4:], "acme") == LENS2


def test_the_twin_will_not_countersign_a_genesis_under_a_decoy_lens(tmp_path):
    ch = Chain()
    ch.commit(set(), identity=LENS2)
    twin = BarWitness("acme", SIGNER_PUB, WITNESS_PRIV, str(tmp_path / "twin"), ROSTER, LENS,
                      lambda: [], {})
    with pytest.raises(WitnessRefusal, match="BAD_LENS at seq 0"):
        twin.countersign(ch.entries[0], ch.openings[0])
    assert twin.chain() == []


def test_the_ledger_refuses_a_decoy_commitment(ledger):  # noqa: F811  (the imported fixture)
    written = _three(ledger)
    decoy = _seal(dict(_entry("acme", 3, written[-1]["digest"]),
                       lens_identity="binding_precedent:acme/decoy:1.0"))
    with pytest.raises(ValueError, match="LENS_NOT_IN_FORCE at seq 3"):
        ledger.record_bar_entry(decoy, authorized_by=SIGNER)
    assert len(ledger.bar_chain("acme")) == 3
