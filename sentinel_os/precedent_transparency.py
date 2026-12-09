"""Precedent Transparency: the bar a Binding Precedent lens enforces, read from rows.

bar_proofs.py defines what is published and what a decided person checks.
This module supplies the two things that need Sentinel itself:

  bar_bits(rows, identity, profile)
      For every cell of the profile's band grid, whether the record covers
      it: a refusal there would be a break. Computed from ledger rows with
      the lens's own pool reader (binding_precedent.precedents_from_rows and
      PrecedentIndex), never from a running lens's memory, so the signer
      commits to what the record says. The profile's baseline_bar counts as
      coverage, exactly as PrecedentIndex.assess treats it.

  raised_cells(chain, openings)
      The witness side. Given every opening of every chain entry (held by
      the signer, and by whoever it ships them to: the customer's twin or an
      examiner), the cells whose coverage fell with no valid notice
      retracting them.

Report mode only: nothing here blocks a decision.
"""
from typing import Any, Dict, Iterable, List, Mapping, Sequence

import bar_proofs as bpf
from regulatory_cassettes import binding_precedent as bp


def grid_of(profile: Mapping[str, Any]) -> Dict[str, Any]:
    """The band grid a profile defines: factors in sorted order (the order
    binding_precedent bands them in), the number of bands of each, and
    everything that decides which band a value falls in (cut points,
    direction, on-cut rule). All of it is signed with every chain entry, so
    moving a cut point is a grid change the chain refuses. Round 6 (R6-4,
    Step 48): the bar-moving reasons are signed too, when the profile has
    some, so the not-current flag reads the same rule as the bar from the
    last commitment's grid. A profile without them has the same grid as before."""
    factors = profile["factors"]
    names = sorted(factors)
    grid = {"factors": names,
            "sizes": [len(factors[n]["bands"]) + 1 for n in names],
            "cut_points": {n: list(factors[n]["bands"]) for n in names},
            "directions": {n: factors[n]["direction"] for n in names},
            "on_cut": {n: factors[n].get(bp.ON_CUT_KEY) for n in names}}
    reasons = sorted(profile.get("bar_moving_reasons") or [])
    if reasons:
        grid["bar_moving_reasons"] = reasons
    return grid


def cell_of(bands: Mapping[str, int], profile: Mapping[str, Any]) -> List[int]:
    return [int(bands[n]) for n in grid_of(profile)["factors"]]


def implied_binding(entry: Mapping[str, Any], profile: Mapping[str, Any]) -> bool:
    """Whether the rule (binding_precedent.evaluate) makes an entry with this
    status binding: a consistent entry always, an acknowledged exception only
    for a bar-moving reason, anything else never. The row's own recorded
    binding is not read, so an approval sealed as consistent but not binding
    still joins the bar (round 5, R5-2). A status the operator faked needs
    the full replay (binding_precedent.recheck_rows)."""
    status = entry.get("status")
    if status == bp.STATUS_CONSISTENT:
        return True
    if status == bp.STATUS_EXCEPTION_ACKNOWLEDGED:
        return entry.get("reason") in (profile.get("bar_moving_reasons") or [])
    return False


def bar_bits(rows: Iterable[Mapping[str, Any]], identity: str,
             profile: Mapping[str, Any]) -> Dict[str, Any]:
    """The coverage bit of every grid cell under `identity`, from rows.

    Returns {"bits": [...] in bar_proofs.grid_cells order, "frontier_size":
    number of binding approvals on the favourable frontier, "grid": ...}.
    """
    index = bp.PrecedentIndex(identity, profile)
    for entry in bp.precedents_from_rows(rows, identity):
        # Bands the rule could not have written (outside 0..cuts, not whole
        # numbers) would move the bar in a way no lens does: a binding approval
        # that covers nothing, or everything. The bar is not read from such a
        # row; the signer and the twin refuse to seal or countersign it
        # (round 7, R7-4).
        unreadable = bp._unreadable_entry(entry, profile)
        if unreadable is not None:
            raise ValueError(f"a row's lens entry is not one the rule writes ({unreadable})")
        index.add(dict(entry, binding=implied_binding(entry, profile)))
    floor = list(index._favourable) + list(index._baseline)
    grid = grid_of(profile)
    bits = []
    for cell in bpf.grid_cells(grid["sizes"]):
        strength = bp._strength(dict(zip(grid["factors"], cell)), profile)
        bits.append(any(bp._at_least(strength, point) for point in floor))
    return {"bits": bits, "frontier_size": len(index._favourable), "grid": grid}


def closure_findings(chain: Sequence[Mapping[str, Any]],
                     openings: Sequence[Sequence[Mapping[str, Any]]]) -> List[Dict[str, Any]]:
    """For every commitment whose bar is not upward closed, one finding with
    the number of uncovered cells and the first of them. Call after
    raised_cells, which checks the openings against the roots."""
    found = []
    for seq, entry in enumerate(chain):
        if entry["schema"] != bpf.COMMITMENT_SCHEMA:
            continue
        gaps = bpf.closure_gaps([bool(o["bit"]) for o in openings[seq]], entry["grid"])
        if gaps:
            stronger, covered = gaps[0]
            found.append({"seq": seq, "finding": (
                f"{bpf.FINDING_NOT_CLOSED}: {len(gaps)} cells uncovered though at least as "
                f"strong as a covered one, first {stronger} (covered: {covered})")})
    return found


def raised_cells(chain: Sequence[Mapping[str, Any]],
                 openings: Sequence[Sequence[Mapping[str, Any]]]) -> List[Dict[str, Any]]:
    """Every cell whose coverage fell without a valid notice, with the first
    place it did. `openings[seq][i]` is {"bit", "salt"} for cell i of entry
    seq; each entry's openings are checked against its root first, and a
    mismatch raises ValueError (the witness was handed something the chain
    does not commit to)."""
    if len(openings) != len(chain):
        raise ValueError("one set of openings per chain entry is required")
    cells: List[List[int]] = []
    for seq, entry in enumerate(chain):
        sizes = entry["grid"]["sizes"]
        cells = list(bpf.grid_cells(sizes))
        if entry["schema"] == bpf.ROSTER_SCHEMA:
            if openings[seq]:
                raise ValueError(f"seq {seq}: a roster change commits to no cells")
            continue
        if len(openings[seq]) != len(cells):
            raise ValueError(f"seq {seq}: openings do not cover the grid")
        leaves = [bpf.leaf_hash(c, o["bit"], o["salt"]) for c, o in zip(cells, openings[seq])]
        if bpf.tree_levels(leaves)[-1][0] != bpf.entry_root(entry):
            raise ValueError(f"seq {seq}: openings do not match the committed root")
    found = []
    for i, cell in enumerate(cells):
        bits = {seq: bool(openings[seq][i]["bit"]) for seq in range(len(chain))
                if chain[seq]["schema"] != bpf.ROSTER_SCHEMA}
        raised = bpf.coverage_raised(bits, chain, len(chain) - 1)
        if raised:
            found.append({"cell": cell, "finding": f"{bpf.FINDING_RAISED}: {raised}"})
    return found
