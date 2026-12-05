"""Precedent Transparency: the published bar, and the check a decided person runs on it.

A lender that runs the Binding Precedent lens holds every decision to the
decisions recorded before it. This module lets a person check that for their
own case without seeing anyone else's file and without the lender's word.

What is published. A commitment signer (a separate service, see bar_signer.py)
periodically seals the bar: for every cell of the lens's band grid, one bit
saying whether the binding approvals on record cover that cell. The bits are
salted leaves of a Merkle tree, so the public sees only the root. Every cell
has a fixed position, so no cell can be left out. Commitments form one signed,
numbered chain per counterparty that runs across lens versions. A bar notice
is the only legitimate way to lower coverage: a chain entry carrying a salted
map of the cells it retracts, signed by a quorum of the roster in force.

What a person holds. A slip: their bands, their outcome, the chain positions
before and after their decision, and, for every chain entry up to the one
after, the opening of their own cell with its Merkle path.

What the check says, from the slip, the public chain and the pins alone (the
counterparty and the signer's public key, held on the person's own authority):
  BREAK                      refused although the bar before covered the case
  OMITTED                    approved but the bar after does not cover the case
  BAR_RAISED_WITHOUT_NOTICE  refused after the case's cell lost coverage with
                             no valid notice retracting it
  VOID                       the chain or a proof does not verify

This file imports only the standard library and `cryptography`, so it can be
copied out and run on its own: `python bar_proofs.py SLIP CHAIN PINS`.
It does not show that the recorded facts were true, that every adverse
decision was recorded, or that the factor list is fair.
"""
import base64
import hashlib
import json
import sys
from typing import Any, Dict, Iterator, List, Mapping, Optional, Sequence

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (Ed25519PrivateKey,
                                                               Ed25519PublicKey)

COMMITMENT_SCHEMA = "bar_commitment/1"
NOTICE_SCHEMA = "bar_notice/1"
ROSTER_SCHEMA = "bar_roster/1"
SCHEMAS = (COMMITMENT_SCHEMA, NOTICE_SCHEMA, ROSTER_SCHEMA)
NOTICE_QUORUM = 2
GENESIS = "genesis"

VERDICT_CLEAN = "CLEAN"
VERDICT_FINDINGS = "FINDINGS"
VERDICT_VOID = "VOID"

FINDING_BREAK = "BREAK"
FINDING_OMITTED = "OMITTED"
FINDING_RAISED = "BAR_RAISED_WITHOUT_NOTICE"
FINDING_NOT_CLOSED = "BAR_NOT_UPWARD_CLOSED"

#: The fields of a notice that its reviewers sign. Its place in the chain
#: (seq and the digest it follows) is among them, so a signed notice is good
#: for that one position and cannot be replayed to retract coverage again.
NOTICE_TERMS = ("counterparty", "from_identity", "to_identity", "reason",
                "retracted_root", "grid", "seq", "prev_digest")
#: The fields of a roster change that the reviewers of the roster before it
#: sign: the new roster and the change's place in the chain.
ROSTER_TERMS = ("counterparty", "roster", "seq", "prev_digest")
#: Fields of a chain entry that are not part of its signed body.
UNSIGNED_FIELDS = ("digest", "signer_sig", "witness_sig")


def canonical_json(obj: Any) -> bytes:
    """The canonical rendering every digest and signature here covers. Same
    rendering as twin_custody.canonical_json."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode()


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------------------
# Keys and signatures (raw Ed25519, base64)
# ---------------------------------------------------------------------------
def generate_keypair() -> "tuple[str, str]":
    priv = Ed25519PrivateKey.generate()
    raw = priv.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
                             serialization.NoEncryption())
    pub = priv.public_key().public_bytes(serialization.Encoding.Raw,
                                         serialization.PublicFormat.Raw)
    return base64.b64encode(raw).decode("ascii"), base64.b64encode(pub).decode("ascii")


def public_key_of(priv_b64: str) -> str:
    priv = Ed25519PrivateKey.from_private_bytes(base64.b64decode(priv_b64))
    pub = priv.public_key().public_bytes(serialization.Encoding.Raw,
                                         serialization.PublicFormat.Raw)
    return base64.b64encode(pub).decode("ascii")


def sign(payload: Any, priv_b64: str) -> str:
    priv = Ed25519PrivateKey.from_private_bytes(base64.b64decode(priv_b64))
    return base64.b64encode(priv.sign(canonical_json(payload))).decode("ascii")


def verify(payload: Any, sig_b64: Any, pub_b64: Any) -> bool:
    if not isinstance(sig_b64, str) or not isinstance(pub_b64, str):
        return False
    try:
        Ed25519PublicKey.from_public_bytes(base64.b64decode(pub_b64)).verify(
            base64.b64decode(sig_b64), canonical_json(payload))
        return True
    except (InvalidSignature, ValueError):
        return False


# ---------------------------------------------------------------------------
# The grid and the salted Merkle map
# ---------------------------------------------------------------------------
def grid_cells(sizes: Sequence[int]) -> Iterator[List[int]]:
    """Every cell of the grid, in index order (the last factor varies fastest)."""
    if not sizes:
        yield []
        return
    for head in range(sizes[0]):
        for rest in grid_cells(sizes[1:]):
            yield [head] + rest


DIRECTIONS = ("higher", "lower")


def grid_problem(grid: Any) -> Optional[str]:
    """None when `grid` is a whole band grid: sorted, distinct factor names,
    and for each its ascending cut points, its direction and its on-cut rule,
    with sizes that follow from the cut points. Everything that decides which
    cell a case falls in is part of the grid, so it is signed with every entry
    and cannot change along a chain (check_chain)."""
    if not isinstance(grid, Mapping):
        return "the grid is not a mapping"
    names = grid.get("factors")
    if (not isinstance(names, list) or not names or not all(isinstance(n, str) for n in names)
            or names != sorted(set(names))):
        return "the grid's factors are not sorted, distinct names"
    cuts, directions, on_cut = grid.get("cut_points"), grid.get("directions"), grid.get("on_cut")
    if not all(isinstance(m, Mapping) and sorted(m) == names for m in (cuts, directions, on_cut)):
        return "the grid does not give cut points, a direction and an on-cut rule for every factor"
    for name in names:
        points = cuts[name]
        if (not isinstance(points, list) or not points
                or not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in points)
                or any(a >= b for a, b in zip(points, points[1:]))):
            return f"the cut points of {name!r} are not ascending numbers"
        if directions[name] not in DIRECTIONS:
            return f"the direction of {name!r} is not one of {DIRECTIONS}"
    if grid.get("sizes") != [len(cuts[n]) + 1 for n in names]:
        return "the grid's sizes do not follow from its cut points"
    return None


def _strength(cell: Sequence[int], grid: Mapping[str, Any]) -> List[int]:
    """A cell as a vector in which a larger number is always stronger."""
    return [v if grid["directions"][n] == "higher" else -v
            for n, v in zip(grid["factors"], cell)]


def closure_gaps(bits: Sequence[bool], grid: Mapping[str, Any]) -> List[List[List[int]]]:
    """Every [uncovered cell, covered cell it is at least as strong as]: a
    committed bar must cover every case at least as strong on every factor as
    one it covers, or a refusal of the stronger case would read as no break.
    Empty when the bar is upward closed. Needs every bit, so it is the
    witness's check (and the signer's), not the person's."""
    cells = list(grid_cells(grid["sizes"]))
    strengths = [_strength(c, grid) for c in cells]
    covered = [i for i, b in enumerate(bits) if b]
    gaps = []
    for j, bit in enumerate(bits):
        if bit:
            continue
        under = next((i for i in covered
                      if all(x >= y for x, y in zip(strengths[j], strengths[i]))), None)
        if under is not None:
            gaps.append([cells[j], cells[under]])
    return gaps


def cell_index(cell: Sequence[int], sizes: Sequence[int]) -> int:
    if len(cell) != len(sizes):
        raise ValueError("cell and grid have different dimensions")
    index = 0
    for value, size in zip(cell, sizes):
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < size:
            raise ValueError("cell outside the grid")
        index = index * size + value
    return index


def leaf_hash(cell: Sequence[int], bit: bool, salt: str) -> str:
    return sha256_hex(b"leaf\x00" + canonical_json(
        {"cell": list(cell), "bit": bool(bit), "salt": salt}))


def node_hash(left: str, right: str) -> str:
    return sha256_hex(b"node\x00" + left.encode("ascii") + right.encode("ascii"))


EMPTY_LEAF = sha256_hex(b"empty")


def tree_levels(leaves: Sequence[str]) -> List[List[str]]:
    """All levels of the tree, leaves first, padded to a power of two."""
    width = 1
    while width < len(leaves):
        width *= 2
    level = list(leaves) + [EMPTY_LEAF] * (width - len(leaves))
    levels = [level]
    while len(level) > 1:
        level = [node_hash(level[i], level[i + 1]) for i in range(0, len(level), 2)]
        levels.append(level)
    return levels


def path_for(levels: Sequence[Sequence[str]], index: int) -> List[str]:
    path = []
    for level in levels[:-1]:
        path.append(level[index ^ 1])
        index //= 2
    return path


def root_from(leaf: str, index: int, path: Sequence[str]) -> str:
    current = leaf
    for sibling in path:
        current = node_hash(current, sibling) if index % 2 == 0 else node_hash(sibling, current)
        index //= 2
    return current


# ---------------------------------------------------------------------------
# Chain entries
# ---------------------------------------------------------------------------
def entry_body(entry: Mapping[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in entry.items() if k not in UNSIGNED_FIELDS}


def entry_digest(entry: Mapping[str, Any]) -> str:
    return sha256_hex(canonical_json(entry_body(entry)))


def entry_root(entry: Mapping[str, Any]) -> Optional[str]:
    if entry.get("schema") == COMMITMENT_SCHEMA:
        return entry.get("map_root")
    if entry.get("schema") == NOTICE_SCHEMA:
        return entry.get("retracted_root")
    return None


def witness_payload(entry: Mapping[str, Any]) -> Dict[str, Any]:
    """What the customer's twin signs for an entry (bar_witness.py): that it
    countersigned this digest at this position of this counterparty's chain."""
    return {"witness_of": entry.get("digest"), "counterparty": entry.get("counterparty"),
            "seq": entry.get("seq")}


def notice_terms(notice: Mapping[str, Any]) -> Dict[str, Any]:
    return {k: notice.get(k) for k in NOTICE_TERMS}


def roster_problem(roster: Any) -> Optional[str]:
    """None when `roster` maps at least NOTICE_QUORUM reviewer names to
    public keys, each key under one name only."""
    if not isinstance(roster, Mapping):
        return "the roster is not a mapping"
    if not all(isinstance(n, str) and n.strip() and isinstance(k, str) and k
               for n, k in roster.items()):
        return "the roster has a nameless reviewer or a missing key"
    if len(set(roster.values())) != len(roster):
        return "the roster lists one key under two names"
    if len(roster) < NOTICE_QUORUM:
        return f"the roster has fewer than {NOTICE_QUORUM} reviewers"
    return None


def quorum_signed(terms: Any, sigs: Any, roster: Mapping[str, str]) -> bool:
    """True when NOTICE_QUORUM distinct reviewer keys of `roster` signed
    `terms`. Keys are counted, not names, and a roster that lists one key
    twice counts for nothing."""
    if roster_problem(roster) or not isinstance(sigs, dict):
        return False
    good = {roster[name] for name, sig in sigs.items()
            if isinstance(name, str) and name in roster and verify(terms, sig, roster[name])}
    return len(good) >= NOTICE_QUORUM


def notice_valid(notice: Mapping[str, Any], roster: Mapping[str, str]) -> bool:
    """A notice counts only with a quorum of the roster in force signing its
    terms (quorum_signed)."""
    return quorum_signed(notice_terms(notice), notice.get("reviewer_sigs"), roster)


def roster_terms(entry: Mapping[str, Any]) -> Dict[str, Any]:
    return {k: entry.get(k) for k in ROSTER_TERMS}


def pins_problem(pins: Any) -> Optional[str]:
    """None when `pins` names what a checker holds on its own authority: the
    counterparty whose bar it is checking, the signer's public key and the
    public key of the customer's twin that countersigns every entry. A key or
    a counterparty read from the chain or the slip proves nothing."""
    if not isinstance(pins, Mapping):
        return "the pins are not a mapping"
    counterparty = pins.get("counterparty")
    if not isinstance(counterparty, str) or not counterparty.strip():
        return "the pins name no counterparty"
    if not isinstance(pins.get("signer"), str) or not pins["signer"]:
        return "the pins name no signer key"
    if not isinstance(pins.get("witness"), str) or not pins["witness"]:
        return "the pins name no witness key"
    return None


def check_chain(chain: Sequence[Mapping[str, Any]], pins: Mapping[str, Any]) -> Optional[str]:
    """None when every entry is numbered in order, linked to the one before,
    carries an honest digest and verifies under the pinned signer key, and the
    roster never changes except by a roster entry its predecessor's quorum
    signed; otherwise the first problem.

    The first entry is a commitment naming the genesis roster. Every later
    commitment that names a roster names the one in force. A roster entry
    (ROSTER_SCHEMA) replaces it only when a quorum of the roster it replaces
    signed its terms, so the operator cannot install reviewers of its own."""
    problem = pins_problem(pins)
    if problem:
        return f"BAD_PINS: {problem}"
    signer_pub = pins["signer"]
    prev = GENESIS
    grid = None
    roster: Optional[Mapping[str, str]] = None
    for position, entry in enumerate(chain):
        if not isinstance(entry, Mapping):
            return f"BROKEN_CHAIN at position {position}"
        if entry.get("schema") not in SCHEMAS:
            return f"UNKNOWN_ENTRY at seq {position}"
        if entry.get("seq") != position or entry.get("prev_digest") != prev:
            return f"BROKEN_CHAIN at seq {position}"
        if entry.get("counterparty") != pins["counterparty"]:
            return f"WRONG_COUNTERPARTY at seq {position}"
        # A cell is compared across entries by its position, so the grid
        # (factors, cut points, directions, on-cut rules) may never change
        # along one chain. Moving to a new grid would need a signed mapping
        # between the two, which this check does not read.
        if grid is None:
            grid = entry.get("grid")
            problem = grid_problem(grid)
            if problem:
                return f"BAD_GRID at seq {position}: {problem}"
        elif entry.get("grid") != grid:
            return f"GRID_CHANGED at seq {position}"
        if entry_digest(entry) != entry.get("digest"):
            return f"BAD_DIGEST at seq {position}"
        if not verify(entry_body(entry), entry.get("signer_sig"), signer_pub):
            return f"BAD_SIGNATURE at seq {position}"
        # The twin countersigns each entry once per position, so a chain it
        # never saw (one shown to a single person) carries no countersignature.
        if not verify(witness_payload(entry), entry.get("witness_sig"), pins["witness"]):
            return f"NOT_WITNESSED at seq {position}"
        if position == 0 and entry.get("schema") != COMMITMENT_SCHEMA:
            return "CHAIN_DOES_NOT_START_WITH_A_COMMITMENT"
        named = entry.get("roster")
        if entry["schema"] == COMMITMENT_SCHEMA:
            if roster is None:
                problem = roster_problem(named)
                if problem:
                    return f"BAD_ROSTER at seq {position}: {problem}"
                roster = named
            elif named is not None and named != roster:
                return f"ROSTER_CHANGED_WITHOUT_QUORUM at seq {position}"
        elif entry["schema"] == ROSTER_SCHEMA:
            problem = roster_problem(named)
            if problem:
                return f"BAD_ROSTER at seq {position}: {problem}"
            if not quorum_signed(roster_terms(entry), entry.get("reviewer_sigs"), roster):
                return f"ROSTER_CHANGED_WITHOUT_QUORUM at seq {position}"
            roster = named
        prev = entry["digest"]
    if not chain:
        return "CHAIN_DOES_NOT_START_WITH_A_COMMITMENT"
    return None


def coverage_raised(bits: Mapping[int, bool], chain: Sequence[Mapping[str, Any]],
                    upto: int) -> Optional[str]:
    """For one cell, the first commitment at or before `upto` where coverage
    held earlier was lost with no valid notice retracting it, as a sentence;
    None when coverage never fell silently. `bits[seq]` is the cell's bit in
    each entry (coverage for a commitment, retracted for a notice)."""
    covered_at = None
    retracted = False
    roster: Mapping[str, str] = {}
    for seq in range(upto + 1):
        entry = chain[seq]
        if entry["schema"] == ROSTER_SCHEMA:
            roster = entry.get("roster") or {}
            continue
        if entry["schema"] == NOTICE_SCHEMA:
            if bits[seq] and notice_valid(entry, roster):
                retracted = True
            continue
        roster = entry.get("roster") or roster
        if bits[seq]:
            covered_at, retracted = seq, False
        elif covered_at is not None and not retracted:
            return (f"covered at seq {covered_at} and not at seq {seq}, "
                    f"with no valid notice retracting it")
    return None


# ---------------------------------------------------------------------------
# The person's check
# ---------------------------------------------------------------------------
def _void(why: str) -> Dict[str, Any]:
    return {"verdict": VERDICT_VOID, "findings": [why]}


def check_slip(slip: Mapping[str, Any], chain: Sequence[Mapping[str, Any]],
               pins: Mapping[str, Any]) -> Dict[str, Any]:
    """The verdict on one slip. Needs no database and no other person's data.
    `pins` is what the person holds on their own authority: the counterparty
    that decided their case and the signer's public key. Input that cannot
    be read, in any part, is VOID: the check never raises."""
    try:
        return _check_slip(slip, chain, pins)
    except Exception as exc:  # any malformed input is a VOID verdict, never a crash
        return _void(f"malformed input ({type(exc).__name__})")


def _check_slip(slip: Mapping[str, Any], chain: Sequence[Mapping[str, Any]],
                pins: Mapping[str, Any]) -> Dict[str, Any]:
    broken = check_chain(chain, pins)
    if broken:
        return _void(broken)
    if not isinstance(slip, Mapping) or slip.get("counterparty") != pins["counterparty"]:
        return _void("the slip is not for the pinned counterparty")
    grid = chain[0]["grid"]
    try:
        names, sizes = grid["factors"], grid["sizes"]
        cell = [slip["bands"][n] for n in names]
        index = cell_index(cell, sizes)
        before, after = int(slip["before_seq"]), int(slip["after_seq"])
        outcome = slip["outcome"]
        proofs = slip["proofs"]
    except (KeyError, TypeError, ValueError) as exc:
        return _void(f"slip is malformed: {exc}")
    if outcome not in ("favourable", "adverse"):
        return _void("slip names no outcome this check knows")
    if not (0 <= before < after < len(chain)):
        return _void("slip names chain positions the chain does not hold")
    if (chain[before]["schema"] != COMMITMENT_SCHEMA
            or chain[after]["schema"] != COMMITMENT_SCHEMA):
        return _void("slip names a notice where a commitment belongs")
    bits: Dict[int, bool] = {}
    for seq in range(after + 1):
        entry = chain[seq]
        if entry["schema"] == ROSTER_SCHEMA:
            continue                     # a roster change commits to no cells
        proof = proofs.get(str(seq)) if isinstance(proofs, Mapping) else None
        if not isinstance(proof, Mapping):
            return _void(f"no opening of my cell at seq {seq}")
        bit, salt, path = proof.get("bit"), proof.get("salt"), proof.get("path")
        if (not isinstance(bit, bool) or not isinstance(salt, str) or not isinstance(path, list)
                or not all(isinstance(h, str) and len(h) == 64 for h in path)):
            return _void(f"malformed opening at seq {seq}")
        if root_from(leaf_hash(cell, bit, salt), index, path) != entry_root(entry):
            return _void(f"opening of my cell fails at seq {seq}")
        bits[seq] = bit

    findings = []
    if outcome == "adverse" and bits[before]:
        findings.append(f"{FINDING_BREAK}: refused, but the bar committed at seq {before} "
                        f"covers my case")
    if outcome == "favourable" and not bits[after]:
        findings.append(f"{FINDING_OMITTED}: approved, but the bar committed at seq {after} "
                        f"does not cover my case")
    if outcome == "adverse":
        raised = coverage_raised(bits, chain, before)
        if raised:
            findings.append(f"{FINDING_RAISED}: my case was {raised}")
    return {"verdict": VERDICT_FINDINGS if findings else VERDICT_CLEAN, "findings": findings}


def main(argv: Sequence[str]) -> int:
    if len(argv) != 4:
        print("usage: bar_proofs.py SLIP.json CHAIN.json PINS.json", file=sys.stderr)
        return 2
    with open(argv[1]) as fh:
        slip = json.load(fh)
    with open(argv[2]) as fh:
        chain = json.load(fh)
    with open(argv[3]) as fh:
        pins = json.load(fh)
    result = check_slip(slip, chain, pins)
    print(json.dumps(result))
    return 0 if result["verdict"] == VERDICT_CLEAN else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
