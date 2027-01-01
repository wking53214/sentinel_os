"""bar_proofs: the published bar and the person-side check, with no database.

Builds small signed chains by hand over a 3 x 3 grid and checks each verdict
the person can reach: CLEAN, BREAK, OMITTED, BAR_RAISED_WITHOUT_NOTICE, and
VOID for anything that does not verify. Also pins the module's import
boundary: standard library and `cryptography` only, so it can be copied out.
"""
import ast
import copy
import json
import math
import os
import secrets
import subprocess
import sys

import pytest

import bar_proofs as bpf

FACTORS = ["a", "b"]
CUTS = {"a": [10, 20], "b": [5, 50]}
SIZES = [3, 3]
GRID = {"factors": FACTORS, "sizes": SIZES, "cut_points": CUTS,
        "directions": {"a": "higher", "b": "higher"}, "on_cut": {"a": None, "b": None}}
CELLS = list(bpf.grid_cells(SIZES))
SIGNER_PRIV, SIGNER_PUB = bpf.generate_keypair()
R1 = bpf.generate_keypair()
R2 = bpf.generate_keypair()
ROSTER = {"r1": R1[1], "r2": R2[1]}
WITNESS_PRIV, WITNESS_PUB = bpf.generate_keypair()


def _witness(entry, priv=None):
    """The twin's countersignature, as bar_witness gives it."""
    entry["witness_sig"] = bpf.sign(bpf.witness_payload(entry), priv or WITNESS_PRIV)
    return entry


LENS = "binding_precedent:acme/precedent:1.0"
LENS2 = "binding_precedent:acme/precedent:2.0"
ZENITH_LENS = "binding_precedent:zenith/precedent:1.0"
PINS = {"counterparty": "acme", "signer": SIGNER_PUB, "witness": WITNESS_PUB, "roster": ROSTER,
        "lens": LENS}


def _sign_slip(slip, priv=SIGNER_PRIV):
    slip["signer_sig"] = bpf.sign(bpf.slip_payload(slip), priv)
    return slip


class Chain:
    """A hand-built chain plus the openings a signer would keep."""

    def __init__(self, priv=SIGNER_PRIV):
        self.entries, self.openings, self.priv = [], [], priv

    def _seal(self, body, bits):
        opening = [(bool(b), secrets.token_hex(8)) for b in bits]
        root = bpf.tree_levels([bpf.leaf_hash(c, b, s) for c, (b, s) in zip(CELLS, opening)])[-1][0]
        body = dict(body, seq=len(self.entries), counterparty="acme", grid=GRID,
                    prev_digest=self.entries[-1]["digest"] if self.entries else bpf.GENESIS)
        if body["schema"] == bpf.COMMITMENT_SCHEMA:
            body["map_root"] = root
        else:
            body["retracted_root"] = root
            terms = bpf.notice_terms(body)
            body["reviewer_sigs"] = {name: bpf.sign(terms, key)
                                     for name, key in body.pop("_signers").items()}
        body["digest"] = bpf.entry_digest(body)
        body["signer_sig"] = bpf.sign(bpf.entry_body(body), self.priv)
        self.entries.append(_witness(body))
        self.openings.append(opening)

    def commit(self, covered, identity=LENS, roster=None):
        bits = [tuple(c) in covered for c in CELLS]
        # Each commitment is sealed from ten more decision rows than the last.
        self._seal({"schema": bpf.COMMITMENT_SCHEMA, "lens_identity": identity,
                    "roster": dict(roster or ROSTER), "last_row_id": 10 * len(self.entries)}, bits)

    def notice(self, retracted, signers):
        bits = [tuple(c) in retracted for c in CELLS]
        self._seal({"schema": bpf.NOTICE_SCHEMA, "from_identity": LENS,
                    "to_identity": LENS2, "reason": "tightening",
                    "retracted_root": None, "_signers": signers}, bits)

    def slip(self, cell, outcome, before, after):
        i = bpf.cell_index(cell, SIZES)
        proofs = {}
        for seq in range(after + 1):
            opening = self.openings[seq]
            if not opening:
                continue                 # a roster change commits to no cells
            levels = bpf.tree_levels([bpf.leaf_hash(c, b, s)
                                      for c, (b, s) in zip(CELLS, opening)])
            bit, salt = opening[i]
            proofs[str(seq)] = {"bit": bit, "salt": salt, "path": bpf.path_for(levels, i)}
        # A decision recorded just after `before` was sealed, while the head
        # was the entry just before `after`, as the ledger would stamp it.
        head = self.entries[min(max(after - 1, 0), len(self.entries) - 1)]
        row_id = self.entries[before].get("last_row_id", 0) + 1
        lens = bpf.lens_in_force(self.entries, before, head["seq"])   # as the honest signer names it
        return _sign_slip({"counterparty": "acme", "lens_identity": lens, "binding": True,
                           "factors": FACTORS,
                           "cut_points": CUTS,
                           "bands": dict(zip(FACTORS, cell)), "outcome": outcome,
                           "bar_head": {"seq": head["seq"], "digest": head["digest"]},
                           "decision_row_id": row_id,
                           "before_seq": before, "after_seq": after, "proofs": proofs}, self.priv)


# Cells covered once an approval at (1, 1) is on record: everything at least as strong.
UP_FROM_11 = {(x, y) for x in (1, 2) for y in (1, 2)}


def _base():
    ch = Chain()
    ch.commit(set())
    ch.commit(UP_FROM_11)
    ch.commit(UP_FROM_11)
    return ch


def _tags(result):
    return sorted(f.split(":")[0] for f in result["findings"])


def test_module_imports_only_the_standard_library_and_cryptography():
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bar_proofs.py")
    tree = ast.parse(open(path).read())
    roots = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots |= {a.name.split(".")[0] for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            roots.add((node.module or "").split(".")[0])
    stdlib = set(sys.stdlib_module_names)
    assert {r for r in roots if r not in stdlib} == {"cryptography"}


def test_merkle_opening_round_trips_for_every_cell_and_fails_when_altered():
    leaves = [bpf.leaf_hash(c, i % 2 == 0, f"s{i}") for i, c in enumerate(CELLS)]
    levels = bpf.tree_levels(leaves)
    root = levels[-1][0]
    for i, cell in enumerate(CELLS):
        path = bpf.path_for(levels, i)
        assert bpf.root_from(leaves[i], i, path) == root
        assert bpf.root_from(bpf.leaf_hash(cell, i % 2 != 0, f"s{i}"), i, path) != root


@pytest.mark.parametrize("cell", [[3, 0], [-1, 0], [0], [True, 0], ["1", 0]])
def test_a_cell_outside_the_grid_is_refused(cell):
    with pytest.raises(ValueError):
        bpf.cell_index(cell, SIZES)


def test_honest_slips_are_clean():
    ch = _base()
    assert bpf.check_slip(ch.slip([2, 2], "favourable", 1, 2), ch.entries, PINS)["verdict"] == "CLEAN"
    assert bpf.check_slip(ch.slip([0, 2], "adverse", 1, 2), ch.entries, PINS)["verdict"] == "CLEAN"


def test_a_refusal_the_bar_covers_is_a_break():
    ch = _base()
    out = bpf.check_slip(ch.slip([2, 2], "adverse", 1, 2), ch.entries, PINS)
    assert out["verdict"] == "FINDINGS" and _tags(out) == ["BREAK"]


def test_an_approval_the_bar_after_does_not_cover_is_omitted():
    ch = _base()
    out = bpf.check_slip(ch.slip([0, 0], "favourable", 1, 2), ch.entries, PINS)
    assert _tags(out) == ["OMITTED"]


def test_coverage_lost_without_a_notice_is_a_raised_bar():
    ch = _base()
    ch.commit(set())
    ch.commit(set())
    out = bpf.check_slip(ch.slip([1, 1], "adverse", 3, 4), ch.entries, PINS)
    assert _tags(out) == ["BAR_RAISED_WITHOUT_NOTICE"]


def test_a_quorum_notice_clears_the_raise_and_nothing_else():
    ch = _base()
    ch.notice(UP_FROM_11, {"r1": R1[0], "r2": R2[0]})
    ch.commit(set(), identity=LENS2)
    ch.commit(set(), identity=LENS2)
    assert bpf.check_slip(ch.slip([1, 1], "adverse", 4, 5), ch.entries, PINS)["verdict"] == "CLEAN"
    # a refusal the earlier bar covered, made before the notice, is still a break
    assert _tags(bpf.check_slip(ch.slip([2, 2], "adverse", 1, 2), ch.entries, PINS)) == ["BREAK"]


@pytest.mark.parametrize("signers", ["one_reviewer", "outsiders", "same_reviewer_twice"])
def test_a_notice_without_a_roster_quorum_does_not_clear_the_raise(signers):
    outsider = bpf.generate_keypair()
    keys = {"one_reviewer": {"r1": R1[0]},
            "outsiders": {"r1": outsider[0], "r2": bpf.generate_keypair()[0]},
            "same_reviewer_twice": {"r1": R1[0], "x": R1[0]}}[signers]
    ch = _base()
    ch.notice(UP_FROM_11, keys)
    ch.commit(set())
    ch.commit(set())
    out = bpf.check_slip(ch.slip([1, 1], "adverse", 4, 5), ch.entries, PINS)
    assert _tags(out) == ["BAR_RAISED_WITHOUT_NOTICE"]


def test_a_notice_that_does_not_name_my_cell_does_not_clear_my_raise():
    ch = _base()
    ch.notice({(2, 2)}, {"r1": R1[0], "r2": R2[0]})
    ch.commit(set(), identity=LENS2)
    ch.commit(set(), identity=LENS2)
    out = bpf.check_slip(ch.slip([1, 1], "adverse", 4, 5), ch.entries, PINS)
    assert _tags(out) == ["BAR_RAISED_WITHOUT_NOTICE"]


def test_an_edited_commitment_fails_its_signature():
    ch = _base()
    chain = copy.deepcopy(ch.entries)
    chain[1]["map_root"] = bpf.sha256_hex(b"other")
    assert bpf.check_chain(chain, PINS) == "BAD_DIGEST at seq 1"
    chain[1]["digest"] = bpf.entry_digest(chain[1])
    assert bpf.check_chain(chain, PINS) == "BAD_SIGNATURE at seq 1"
    out = bpf.check_slip(ch.slip([2, 2], "favourable", 1, 2), chain, PINS)
    assert out["verdict"] == "VOID"


def test_a_chain_signed_by_another_key_or_reordered_is_void():
    ch = _base()
    assert bpf.check_chain(ch.entries, dict(PINS, signer=bpf.generate_keypair()[1])) == "BAD_SIGNATURE at seq 0"
    swapped = [ch.entries[0], ch.entries[2], ch.entries[1]]
    assert bpf.check_chain(swapped, PINS).startswith("BROKEN_CHAIN")


def test_a_wrong_opening_or_a_different_grid_is_void():
    ch = _base()
    slip = ch.slip([2, 2], "adverse", 1, 2)
    slip["proofs"]["1"]["bit"] = False
    assert bpf.check_slip(slip, ch.entries, PINS)["verdict"] == "VOID"
    slip = ch.slip([2, 2], "favourable", 1, 2)
    slip["bands"] = {"a": 3, "b": 2}
    assert bpf.check_slip(slip, ch.entries, PINS)["verdict"] == "VOID"
    slip = ch.slip([2, 2], "favourable", 1, 2)
    del slip["proofs"]["0"]
    assert bpf.check_slip(slip, ch.entries, PINS)["verdict"] == "VOID"


def test_slip_positions_must_be_commitments_in_order():
    ch = _base()
    assert bpf.check_slip(ch.slip([2, 2], "favourable", 2, 2), ch.entries, PINS)["verdict"] == "VOID"
    ch.notice(set(), {"r1": R1[0], "r2": R2[0]})
    ch.commit(UP_FROM_11)
    assert bpf.check_slip(ch.slip([2, 2], "favourable", 3, 4), ch.entries, PINS)["verdict"] == "VOID"


def test_the_file_runs_on_its_own_with_no_environment(tmp_path):
    ch = _base()
    for name, obj in (("slip.json", ch.slip([2, 2], "adverse", 1, 2)), ("chain.json", ch.entries)):
        (tmp_path / name).write_text(json.dumps(obj))
    (tmp_path / "pins.json").write_text(json.dumps(PINS))
    script = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bar_proofs.py")
    run = subprocess.run([sys.executable, "-I", script, str(tmp_path / "slip.json"),  # nosec B603 -- fixed argv, test-built files
                          str(tmp_path / "chain.json"), str(tmp_path / "pins.json")],
                         capture_output=True, text=True, env={}, check=False)
    assert run.returncode == 1
    assert json.loads(run.stdout)["findings"][0].startswith("BREAK")


def test_a_chain_whose_grid_changes_is_refused():
    ch = _base()
    chain = copy.deepcopy(ch.entries)
    chain[2]["grid"] = {"factors": FACTORS, "sizes": [3, 4]}
    chain[2]["digest"] = bpf.entry_digest(chain[2])
    chain[2]["signer_sig"] = bpf.sign(bpf.entry_body(chain[2]), SIGNER_PRIV)
    assert bpf.check_chain(chain, PINS) == "GRID_CHANGED at seq 2"
    out = bpf.check_slip(ch.slip([2, 2], "favourable", 0, 1), chain, PINS)
    assert out == {"verdict": "VOID", "findings": ["GRID_CHANGED at seq 2"]}


def test_the_cut_points_are_signed_so_moving_one_is_a_grid_change():
    ch = _base()
    chain = copy.deepcopy(ch.entries)
    chain[2]["grid"] = dict(GRID, cut_points={"a": [30, 40], "b": [5, 50]})
    chain[2]["digest"] = bpf.entry_digest(chain[2])
    chain[2]["signer_sig"] = bpf.sign(bpf.entry_body(chain[2]), SIGNER_PRIV)
    assert bpf.check_chain(chain, PINS) == "GRID_CHANGED at seq 2"
    # the slip's own copy of the cut points is never read
    slip = ch.slip([2, 2], "favourable", 1, 2)
    slip["cut_points"] = {"a": [0], "b": [0]}
    assert bpf.check_slip(_sign_slip(slip), ch.entries, PINS)["verdict"] == "CLEAN"


@pytest.mark.parametrize("bad", [
    {"factors": ["b", "a"]}, {"cut_points": {"a": [20, 10], "b": [5, 50]}},
    {"directions": {"a": "up", "b": "higher"}}, {"sizes": [3, 4]}, {"on_cut": {"a": None}}])
def test_an_incomplete_or_disordered_grid_is_refused(bad):
    assert bpf.grid_problem(dict(GRID, **bad)) is not None
    assert bpf.grid_problem(GRID) is None


def test_the_counterparty_is_pinned_by_the_person_never_read_from_the_chain():
    ch = _base()
    slip = ch.slip([2, 2], "adverse", 1, 2)
    assert _tags(bpf.check_slip(slip, ch.entries, PINS)) == ["BREAK"]
    other = Chain()
    other.commit(set(), identity=ZENITH_LENS)
    other.commit(set(), identity=ZENITH_LENS)
    prev = bpf.GENESIS
    for e in other.entries:
        e.update(counterparty="zenith", prev_digest=prev)
        e["digest"] = prev = bpf.entry_digest(e)
        e["signer_sig"] = bpf.sign(bpf.entry_body(e), SIGNER_PRIV)
        _witness(e)
    # the same key's chain for another counterparty is refused, not read as mine
    assert bpf.check_chain(other.entries, PINS) == "WRONG_COUNTERPARTY at seq 0"
    assert bpf.check_slip(slip, other.entries, PINS)["verdict"] == "VOID"
    # and a slip for acme checked under zenith's pins is refused too
    out = bpf.check_slip(slip, other.entries, dict(PINS, counterparty="zenith", lens=ZENITH_LENS))
    assert out == {"verdict": "VOID", "findings": ["the slip is not for the pinned counterparty"]}
    assert bpf.check_chain(ch.entries, {"signer": SIGNER_PUB}).startswith("BAD_PINS")


def test_a_signed_notice_is_good_for_one_place_in_the_chain_only():
    ch = Chain()
    ch.commit(UP_FROM_11)
    ch.notice(UP_FROM_11, {"r1": R1[0], "r2": R2[0]})
    ch.commit(set(), identity=LENS2)
    ch.commit(UP_FROM_11, identity=LENS2)       # the cells are covered again
    # The operator records the reviewers' old signatures on a new notice.
    replay = {k: v for k, v in ch.entries[1].items() if k not in bpf.UNSIGNED_FIELDS}
    opening = ch.openings[1]
    replay.update(seq=4, prev_digest=ch.entries[3]["digest"])
    replay["digest"] = bpf.entry_digest(replay)
    replay["signer_sig"] = bpf.sign(bpf.entry_body(replay), SIGNER_PRIV)
    ch.entries.append(_witness(replay))
    ch.openings.append(opening)
    ch.commit(set(), identity=LENS2)
    ch.commit(set(), identity=LENS2)
    assert bpf.check_chain(ch.entries, PINS) is None
    assert not bpf.notice_valid(replay, ROSTER)
    # refused after the replay: the second retraction is not one the reviewers signed
    out = bpf.check_slip(ch.slip([1, 1], "adverse", 5, 6), ch.entries, PINS)
    assert _tags(out) == ["BAR_RAISED_WITHOUT_NOTICE"]


def test_one_key_under_two_names_is_not_a_quorum():
    ch = Chain()
    ch.commit(UP_FROM_11)
    ch.notice(UP_FROM_11, {"r1": R1[0], "r2": R2[0]})
    notice = ch.entries[1]
    assert bpf.notice_valid(notice, ROSTER)
    doubled = {"r1": R1[1], "r1-again": R1[1]}
    sigs = {"r1": notice["reviewer_sigs"]["r1"], "r1-again": notice["reviewer_sigs"]["r1"]}
    assert not bpf.notice_valid(dict(notice, reviewer_sigs=sigs), doubled)
    assert bpf.roster_problem(doubled) == "the roster lists one key under two names"
    assert bpf.roster_problem({"r1": R1[1]}) is not None
    assert bpf.roster_problem(["r1", "r2"]) is not None


@pytest.mark.parametrize("damage", ["int_in_path", "path_not_a_list", "proofs_a_list", "slip_a_list",
                                    "chain_entry_a_list", "pins_a_list"])
def test_malformed_input_is_void_and_never_raises(damage):
    ch = _base()
    slip, chain, pins = ch.slip([2, 2], "adverse", 1, 2), copy.deepcopy(ch.entries), dict(PINS)
    if damage == "int_in_path":
        slip["proofs"]["1"]["path"][0] = 7
    elif damage == "path_not_a_list":
        slip["proofs"]["1"]["path"] = "x"
    elif damage == "proofs_a_list":
        slip["proofs"] = [1, 2]
    elif damage == "slip_a_list":
        slip = [slip]
    elif damage == "chain_entry_a_list":
        chain[1] = [chain[1]]
    else:
        pins = ["acme", SIGNER_PUB]
    assert bpf.check_slip(slip, chain, pins)["verdict"] == "VOID"


def test_a_bar_that_covers_a_case_but_not_a_stronger_one_has_a_closure_gap():
    # Directions are both "higher": (2, 2) is stronger than (1, 1).
    only_11 = [tuple(c) == (1, 1) for c in CELLS]
    gaps = bpf.closure_gaps(only_11, GRID)
    assert sorted(tuple(g[0]) for g in gaps) == [(1, 2), (2, 1), (2, 2)]
    assert bpf.closure_gaps([tuple(c) in UP_FROM_11 for c in CELLS], GRID) == []
    assert bpf.closure_gaps([False] * len(CELLS), GRID) == []


R3, R4 = bpf.generate_keypair(), bpf.generate_keypair()
NEW_ROSTER = {"r3": R3[1], "r4": R4[1]}


def _roster_change(ch, roster, signers):
    """Append a roster change signed by `signers` (names to private keys)."""
    body = {"schema": bpf.ROSTER_SCHEMA, "seq": len(ch.entries), "counterparty": "acme",
            "grid": GRID, "roster": dict(roster), "prev_digest": ch.entries[-1]["digest"]}
    body["reviewer_sigs"] = {n: bpf.sign(bpf.roster_terms(body), k) for n, k in signers.items()}
    body["digest"] = bpf.entry_digest(body)
    body["signer_sig"] = bpf.sign(bpf.entry_body(body), ch.priv)
    ch.entries.append(_witness(body))
    ch.openings.append([])


@pytest.mark.parametrize("notice_by", ["new_roster", "old_roster"])
def test_the_roster_changes_only_by_a_quorum_of_the_roster_it_replaces(notice_by):
    ch = _base()
    _roster_change(ch, NEW_ROSTER, {"r1": R1[0], "r2": R2[0]})
    signers = {"r3": R3[0], "r4": R4[0]} if notice_by == "new_roster" else {"r1": R1[0], "r2": R2[0]}
    ch.notice(UP_FROM_11, signers)
    # Only the new roster's notice is valid, so only it moves the watch to LENS2.
    lens = LENS2 if notice_by == "new_roster" else LENS
    ch.commit(set(), identity=lens, roster=NEW_ROSTER)
    ch.commit(set(), identity=lens, roster=NEW_ROSTER)
    assert bpf.check_chain(ch.entries, PINS) is None
    out = bpf.check_slip(ch.slip([1, 1], "adverse", 5, 6), ch.entries, PINS)
    # after the change only the new roster's quorum clears a raise
    assert _tags(out) == ([] if notice_by == "new_roster" else ["BAR_RAISED_WITHOUT_NOTICE"])


@pytest.mark.parametrize("how", ["commitment_names_it", "one_old_reviewer", "new_reviewers_sign"])
def test_the_operator_cannot_install_its_own_roster(how):
    ch = _base()
    if how == "commitment_names_it":
        body = {"schema": bpf.COMMITMENT_SCHEMA, "lens_identity": LENS, "roster": NEW_ROSTER,
                "last_row_id": 10 * len(ch.entries)}
        ch._seal(body, [tuple(c) in UP_FROM_11 for c in CELLS])
    else:
        signers = {"r1": R1[0]} if how == "one_old_reviewer" else {"r3": R3[0], "r4": R4[0]}
        _roster_change(ch, NEW_ROSTER, signers)
    assert bpf.check_chain(ch.entries, PINS) == "ROSTER_CHANGED_WITHOUT_QUORUM at seq 3"
    assert bpf.check_slip(ch.slip([2, 2], "adverse", 1, 2), ch.entries, PINS)["verdict"] == "VOID"


def test_a_chain_the_twin_did_not_countersign_is_void():
    ch = _base()
    # The operator shows one person a fork, signed by the signer's key alone.
    fork = copy.deepcopy(ch.entries[:2])
    fork[1]["map_root"] = bpf.sha256_hex(b"a lower bar")
    fork[1]["digest"] = bpf.entry_digest(fork[1])
    fork[1]["signer_sig"] = bpf.sign(bpf.entry_body(fork[1]), SIGNER_PRIV)
    assert bpf.check_chain(fork, PINS) == "NOT_WITNESSED at seq 1"
    _witness(fork[1], bpf.generate_keypair()[0])          # countersigned by a key not pinned
    assert bpf.check_chain(fork, PINS) == "NOT_WITNESSED at seq 1"
    assert bpf.check_chain(ch.entries, {"counterparty": "acme", "signer": SIGNER_PUB}).startswith("BAD_PINS")


def test_a_slip_counts_only_when_signed_under_the_pinned_signer_key():
    """RT-9: the person can show anyone what the lender issued them, and no
    one else can issue a slip in the lender's name."""
    ch = _base()
    slip = ch.slip([2, 2], "adverse", 1, 2)
    assert _tags(bpf.check_slip(slip, ch.entries, PINS)) == ["BREAK"]
    edited = dict(slip, outcome="favourable")
    unsigned = {k: v for k, v in slip.items() if k != "signer_sig"}
    forged = _sign_slip(dict(unsigned), bpf.generate_keypair()[0])
    as_entry = dict(unsigned, signer_sig=bpf.sign(unsigned, SIGNER_PRIV))
    for bad in (edited, unsigned, forged, as_entry):
        assert bpf.check_slip(bad, ch.entries, PINS) == {
            "verdict": "VOID", "findings": ["the slip is not signed under the pinned signer key"]}


def test_a_path_shorter_or_longer_than_the_grid_gives_is_void(tmp_path):
    """Round 4, R4-14: one root held cell (1, 1) twice, at its place with bit
    True and one level deeper with bit False, and opened it both ways. A
    path's length is now fixed by the grid's size."""
    i = bpf.cell_index([1, 1], SIZES)
    salts = [bpf.sha256_hex(b"s%d" % k)[:32] for k in range(len(CELLS))]
    honest = [bpf.leaf_hash(c, False, s) for c, s in zip(CELLS, salts)]
    empty = bpf.EMPTY_LEAF
    yes = bpf.leaf_hash(CELLS[i], True, "yes-salt")
    no = bpf.leaf_hash(CELLS[i], False, "no-salt")
    deep = bpf.tree_levels(honest[0:4] + [no, empty, empty, empty])
    upper = bpf.tree_levels([yes] + honest[5:8])
    right = bpf.tree_levels([honest[8]] + [empty] * 7)
    root = bpf.node_hash(bpf.node_hash(deep[-1][0], upper[-1][0]), right[-1][0])
    path_yes = [upper[0][1], upper[1][1], deep[-1][0], right[-1][0]]
    path_no = bpf.path_for(deep, 4) + [upper[-1][0], right[-1][0]]
    assert bpf.root_from(yes, i, path_yes) == root == bpf.root_from(no, i, path_no)
    assert len(path_yes) == bpf.tree_depth(len(CELLS)) != len(path_no)
    entries = []
    for seq, (map_root, last) in enumerate([(bpf.tree_levels(honest)[-1][0], 0), (root, 10), (root, 20)]):
        body = {"schema": bpf.COMMITMENT_SCHEMA, "seq": seq, "counterparty": "acme", "grid": GRID,
                "prev_digest": entries[-1]["digest"] if entries else bpf.GENESIS,
                "map_root": map_root, "lens_identity": LENS, "roster": ROSTER,
                "last_row_id": last}
        body["digest"] = bpf.entry_digest(body)
        body["signer_sig"] = bpf.sign(bpf.entry_body(body), SIGNER_PRIV)
        entries.append(_witness(body))
    seq0 = {"bit": False, "salt": salts[i], "path": bpf.path_for(bpf.tree_levels(honest), i)}

    def slip(outcome, head, row_id, before, after, opening):
        proofs = {"0": seq0, **{str(s): opening for s in range(1, after + 1)}}
        return _sign_slip({"counterparty": "acme", "lens_identity": LENS, "binding": True,
                           "bands": {"a": 1, "b": 1}, "outcome": outcome,
                           "bar_head": {"seq": head, "digest": entries[head]["digest"]},
                           "decision_row_id": row_id, "before_seq": before, "after_seq": after,
                           "proofs": proofs})

    approved = slip("favourable", 0, 5, 0, 1, {"bit": True, "salt": "yes-salt", "path": path_yes})
    refused = slip("adverse", 1, 15, 1, 2, {"bit": False, "salt": "no-salt", "path": path_no})
    assert bpf.check_slip(approved, entries, PINS)["verdict"] == "CLEAN"
    assert bpf.check_slip(refused, entries, PINS) == {"verdict": "VOID",
                                                      "findings": ["malformed opening at seq 1"]}


@pytest.mark.parametrize("row", [None, "20", 1.5, True, -1, 5])
def test_a_commitment_must_name_a_row_no_earlier_than_the_one_before(row):
    """Round 4, R4-2: a commitment whose last_row_id was not a whole number
    was stepped over when a slip's positions were read, hiding a break."""
    ch = _base()
    chain = copy.deepcopy(ch.entries)
    chain[2]["last_row_id"] = row          # seq 1 names row 10
    prev = chain[1]["digest"]
    for entry in chain[2:]:
        entry["prev_digest"] = prev
        entry["digest"] = prev = bpf.entry_digest(entry)
        entry["signer_sig"] = bpf.sign(bpf.entry_body(entry), SIGNER_PRIV)
        _witness(entry)
    assert bpf.check_chain(chain, PINS) == "BAD_ROW_ID at seq 2"


def test_a_grid_with_more_cells_than_the_limit_is_refused(tmp_path):
    """Round 4, R4-13: the twin countersigned a grid of 2**64 cells, which
    every check that reads openings would walk cell by cell."""
    from bar_witness import BarWitness, WitnessRefusal
    names = [f"f{k:02d}" for k in range(17)]
    big = {"factors": names, "sizes": [2] * 17, "cut_points": {n: [1] for n in names},
           "directions": {n: "higher" for n in names}, "on_cut": {n: None for n in names}}
    assert bpf.grid_problem(big) == f"the grid has more than {bpf.MAX_CELLS} cells"
    assert bpf.grid_problem(dict(big, factors=names[:16], sizes=[2] * 16,
                                 cut_points={n: [1] for n in names[:16]},
                                 directions={n: "higher" for n in names[:16]},
                                 on_cut={n: None for n in names[:16]})) is None
    body = {"schema": bpf.COMMITMENT_SCHEMA, "seq": 0, "counterparty": "acme", "grid": big,
            "prev_digest": bpf.GENESIS, "map_root": "0" * 64, "lens_identity": LENS,
            "roster": ROSTER, "last_row_id": 0}
    body["digest"] = bpf.entry_digest(body)
    body["signer_sig"] = bpf.sign(bpf.entry_body(body), SIGNER_PRIV)
    twin = BarWitness("acme", SIGNER_PUB, WITNESS_PRIV, str(tmp_path / "twin"), ROSTER, LENS,
                        lambda: [], {})
    with pytest.raises(WitnessRefusal, match="BAD_GRID at seq 0"):
        twin.countersign(body)


def test_an_unreadable_file_is_void_never_a_traceback(tmp_path):
    """Round 4, R4-12."""
    ch = _base()
    (tmp_path / "slip.json").write_text("{\"truncated\": ")
    (tmp_path / "chain.json").write_text(json.dumps(ch.entries))
    (tmp_path / "pins.json").write_text(json.dumps(PINS))
    script = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bar_proofs.py")
    run = subprocess.run([sys.executable, "-I", script] + [str(tmp_path / n) for n in  # nosec B603 -- fixed argv, test-built files
                          ("slip.json", "chain.json", "pins.json", "missing.json")],
                         capture_output=True, text=True, env={}, check=False)
    assert run.returncode == 1 and "Traceback" not in run.stderr
    assert json.loads(run.stdout) == {"verdict": "VOID", "findings": [
        f"cannot read {tmp_path / 'slip.json'} (JSONDecodeError)"]}


def test_deep_nesting_is_void_never_a_traceback(tmp_path):
    """Round 5, R5-3: RecursionError escaped the person's command line and
    the recursive unstorable."""
    deep = []
    for _ in range(5000):
        deep = [deep]
    assert bpf.unstorable(deep) is False and bpf.unstorable([[["\x00"]]]) is True
    ch = _base()
    entry = dict(ch.entries[0], reason=deep)
    assert bpf.check_chain([entry], PINS) is not None          # an answer, not an exception
    (tmp_path / "slip.json").write_text("[" * 100_000 + "]" * 100_000)
    (tmp_path / "chain.json").write_text(json.dumps(ch.entries))
    (tmp_path / "pins.json").write_text(json.dumps(PINS))
    script = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bar_proofs.py")
    done = subprocess.run([sys.executable, "-I", script] + [str(tmp_path / n) for n in  # nosec B603 -- fixed argument list, no shell
                           ("slip.json", "chain.json", "pins.json")],
                          capture_output=True, text=True, timeout=60, env={}, cwd=str(tmp_path))
    assert "Traceback" not in done.stderr
    assert json.loads(done.stdout)["findings"] == [f"cannot read {tmp_path / 'slip.json'} (RecursionError)"]


def test_the_closure_check_is_the_quadratic_one_and_runs_in_linear_time():
    """Round 5, R5-4: closure_gaps compared every uncovered cell with every
    covered one, minutes per commitment at the cell cap. It now walks single
    stronger steps; it must find exactly what the full comparison finds."""
    import random
    import time

    def brute(bits, grid):
        cells = list(bpf.grid_cells(grid["sizes"]))
        sign = [1 if grid["directions"][n] == "higher" else -1 for n in grid["factors"]]
        stronger = lambda a, b: all(s * x >= s * y for s, x, y in zip(sign, a, b))  # noqa: E731
        return sorted(tuple(c) for c, b in zip(cells, bits)
                      if not b and any(stronger(c, d) for d, e in zip(cells, bits) if e))

    rng = random.Random(7)
    for sizes, dirs in (([3, 3], ["higher", "higher"]), ([4, 2, 3], ["lower", "higher", "lower"]),
                        ([2, 5], ["lower", "lower"])):
        names = [f"f{k}" for k in range(len(sizes))]
        grid = {"factors": names, "sizes": sizes, "directions": dict(zip(names, dirs))}
        n = math.prod(sizes)
        for _ in range(40):
            bits = [rng.random() < 0.2 for _ in range(n)]
            gaps = bpf.closure_gaps(bits, grid)
            assert sorted(tuple(g[0]) for g in gaps) == brute(bits, grid)
            cells = list(bpf.grid_cells(sizes))
            for uncovered, covered in gaps:      # each named covered cell is covered and weaker
                assert bits[cells.index(covered)] and not bits[cells.index(uncovered)]
    names = [f"f{k:02d}" for k in range(16)]
    cap = {"factors": names, "sizes": [2] * 16, "directions": {n: "higher" for n in names}}
    honest = [sum(c) >= 8 for c in bpf.grid_cells([2] * 16)]     # upward closed, half covered
    started = time.monotonic()
    assert bpf.closure_gaps(honest, cap) == []
    assert time.monotonic() - started < 30


def test_a_remembered_signature_answers_for_the_same_bytes_signature_and_key_only():
    payload = {"seq": 1, "bar": [1, 2]}
    sig = bpf.sign(payload, SIGNER_PRIV)
    good = bpf.public_key_of(SIGNER_PRIV)
    other_priv, other = bpf.generate_keypair()
    assert bpf.verify(payload, sig, good) and bpf.verify(payload, sig, good)
    assert not bpf.verify({"seq": 2, "bar": [1, 2]}, sig, good)
    assert not bpf.verify(payload, bpf.sign(payload, other_priv), good)
    assert not bpf.verify(payload, sig, other)
    payload["bar"].append(3)                     # the same object, altered after it was checked
    assert not bpf.verify(payload, sig, good)
    payload["bar"].pop()
    assert bpf.verify(payload, sig, good)        # a refusal is not remembered for other bytes
