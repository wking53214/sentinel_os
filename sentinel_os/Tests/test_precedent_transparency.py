"""precedent_transparency: the bar read from rows, and the witness's raise check."""
import copy
import secrets

import pytest

import bar_proofs as bpf
import precedent_transparency as pt

IDENTITY = "acme/precedent:1.0"
PROFILE = {"factors": {"x": {"direction": "higher", "bands": [10, 20]},
                       "y": {"direction": "lower", "bands": [5, 50]}}}
CELLS = list(bpf.grid_cells([3, 3]))
R1, R2 = bpf.generate_keypair(), bpf.generate_keypair()
SIGNER = bpf.generate_keypair()


def _row(n, bands, outcome, binding=True, identity=IDENTITY, status="consistent"):
    return {"record_kind": "governance_decision", "current_hash": f"h{n}",
            "decision_output": {"live_lenses": {identity: {
                "bands": bands, "outcome": outcome, "binding": binding, "status": status}}}}


def _covered(bits):
    return {tuple(c) for c, b in zip(CELLS, bits) if b}


def test_grid_follows_the_profile_in_sorted_factor_order():
    assert pt.grid_of(PROFILE) == {"factors": ["x", "y"], "sizes": [3, 3],
                                   "cut_points": {"x": [10, 20], "y": [5, 50]},
                                   "directions": {"x": "higher", "y": "lower"},
                                   "on_cut": {"x": None, "y": None}}
    assert pt.cell_of({"y": 2, "x": 1}, PROFILE) == [1, 2]


def test_no_rows_cover_nothing():
    assert not any(pt.bar_bits([], IDENTITY, PROFILE)["bits"])


def test_a_binding_approval_covers_every_cell_at_least_as_strong():
    out = pt.bar_bits([_row(1, {"x": 1, "y": 1}, "favourable")], IDENTITY, PROFILE)
    # x higher is stronger, y lower is stronger
    assert _covered(out["bits"]) == {(x, y) for x in (1, 2) for y in (0, 1)}
    assert out["frontier_size"] == 1


def test_refusals_unexplained_approvals_and_other_lenses_do_not_cover():
    rows = [_row(1, {"x": 2, "y": 0}, "adverse"),
            _row(2, {"x": 0, "y": 2}, "favourable", binding=False, status="exception_unexplained"),
            _row(3, {"x": 0, "y": 2}, "favourable", identity="acme/precedent:2.0")]
    assert not any(pt.bar_bits(rows, IDENTITY, PROFILE)["bits"])


def test_the_baseline_bar_counts_as_coverage():
    profile = dict(PROFILE, baseline_bar=[{"x": 2, "y": 0}])
    assert _covered(pt.bar_bits([], IDENTITY, profile)["bits"]) == {(2, 0)}


class _Chain:
    def __init__(self):
        self.entries, self.openings = [], []

    def add(self, schema, covered, extra=None, signers=None):
        opening = [{"bit": tuple(c) in covered, "salt": secrets.token_hex(8)} for c in CELLS]
        root = bpf.tree_levels([bpf.leaf_hash(c, o["bit"], o["salt"])
                                for c, o in zip(CELLS, opening)])[-1][0]
        body = {"schema": schema, "seq": len(self.entries), "counterparty": "acme",
                "grid": pt.grid_of(PROFILE),
                "prev_digest": self.entries[-1]["digest"] if self.entries else bpf.GENESIS}
        body.update(extra or {})
        if schema == bpf.COMMITMENT_SCHEMA:
            body.update(map_root=root, roster={"r1": R1[1], "r2": R2[1]})
        else:
            body.update(retracted_root=root, from_identity="1.0", to_identity="2.0", reason="r")
            body["reviewer_sigs"] = {n: bpf.sign(bpf.notice_terms(body), k) for n, k in signers.items()}
        body["digest"] = bpf.entry_digest(body)
        body["signer_sig"] = bpf.sign(bpf.entry_body(body), SIGNER[0])
        self.entries.append(body)
        self.openings.append(opening)


UP = {(x, y) for x in (1, 2) for y in (0, 1)}


def test_witness_finds_every_cell_raised_without_notice():
    ch = _Chain()
    ch.add(bpf.COMMITMENT_SCHEMA, set())
    ch.add(bpf.COMMITMENT_SCHEMA, UP)
    ch.add(bpf.COMMITMENT_SCHEMA, {(2, 0)})
    found = pt.raised_cells(ch.entries, ch.openings)
    assert sorted(tuple(f["cell"]) for f in found) == sorted(UP - {(2, 0)})
    assert all(f["finding"].startswith("BAR_RAISED_WITHOUT_NOTICE") for f in found)


def test_witness_accepts_a_raise_covered_by_a_quorum_notice():
    ch = _Chain()
    ch.add(bpf.COMMITMENT_SCHEMA, UP)
    ch.add(bpf.NOTICE_SCHEMA, UP, signers={"r1": R1[0], "r2": R2[0]})
    ch.add(bpf.COMMITMENT_SCHEMA, set())
    assert pt.raised_cells(ch.entries, ch.openings) == []


def test_witness_refuses_openings_the_chain_does_not_commit_to():
    ch = _Chain()
    ch.add(bpf.COMMITMENT_SCHEMA, UP)
    forged = copy.deepcopy(ch.openings)
    forged[0][0]["bit"] = not forged[0][0]["bit"]
    with pytest.raises(ValueError, match="do not match"):
        pt.raised_cells(ch.entries, forged)
    with pytest.raises(ValueError, match="one set"):
        pt.raised_cells(ch.entries, [])


def test_witness_reports_a_commitment_that_is_not_upward_closed():
    ch = _Chain()
    ch.add(bpf.COMMITMENT_SCHEMA, UP)
    ch.add(bpf.COMMITMENT_SCHEMA, {(1, 1)})          # covers (1, 1) but not the stronger (2, 0)
    assert pt.raised_cells(ch.entries, ch.openings) != []
    found = pt.closure_findings(ch.entries, ch.openings)
    assert [f["seq"] for f in found] == [1]
    assert found[0]["finding"].startswith("BAR_NOT_UPWARD_CLOSED: 3 cells")
    assert pt.closure_findings(ch.entries[:1], ch.openings[:1]) == []
