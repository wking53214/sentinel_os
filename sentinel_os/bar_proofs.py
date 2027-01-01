"""Precedent Transparency: the published bar, and the check a decided person runs on it.

A lender that runs the Binding Precedent lens holds every decision to the
decisions recorded before it. This module lets a person check that for their
own case without seeing anyone else's file. It does not take the lender's
word alone: every chain entry must also carry the countersignature of the
customer's twin, and a slip is held to the bar head the ledger stamped into
the person's own decision row. It does still rest on the twin keeping watch,
on the ledger's record of that row, and on the keys the person pins.

What is published. A commitment signer (a separate service, see bar_signer.py)
periodically seals the bar: for every cell of the lens's band grid, one bit
saying whether the binding approvals on record cover that cell. The bits are
salted leaves of a Merkle tree, so a chain entry carries the root, never the
bits. An entry also carries the grid, the roster in force and the id of the
last decision row it was sealed from. Every cell
has a fixed position, so no cell can be left out. Commitments form one signed,
numbered chain per counterparty that runs across lens versions. A bar notice
is the only legitimate way to lower coverage: a chain entry carrying a salted
map of the cells it retracts, signed by a quorum of the roster in force.

What a person holds. A slip: their bands, their outcome, the bar head the
ledger stamped into their decision row when it was written (the last chain
entry then), the row's id and hash, the chain positions before and after their
decision, and, for every chain entry up to the one after, the opening of their
own cell with its Merkle path. The positions are not the signer's choice: the
one before is the last commitment at or below the bar head, the one after is
the first commitment sealed from rows including the decision
(decision_positions). Given the person's receipt (their own decision row, as
the ledger recorded it), the check also holds the slip's head, row id and row
hash to it. The signer signs the slip (slip_payload), so the person can show
anyone what the lender issued them, and no one else can issue one in its name.

What the check says, from the slip, the public chain and the pins alone (the
counterparty and the signer's public key, held on the person's own authority):
  BREAK                      refused although the bar before covered the case
  OMITTED                    approved but the bar after does not cover the case
  BAR_RAISED_WITHOUT_NOTICE  refused after the case's cell lost coverage with
                             no valid notice retracting it
  BAR_NOT_CURRENT            (with the receipt) refused while an approval made
                             since the bar in force was not yet committed
  LENS_NOT_IN_FORCE          the bar in force at my decision is another lens's
                             than the one that decided my case
  VOID                       the chain or a proof does not verify

This file imports only the standard library and `cryptography`, so it can be
copied out and run on its own: `python bar_proofs.py SLIP CHAIN PINS [RECEIPT]`.
It does not show that the recorded facts were true, that every adverse
decision was recorded, or that the factor list is fair.
"""
import base64
import functools
import hashlib
import json
import math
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
FINDING_NOT_CURRENT = "BAR_NOT_CURRENT"
FINDING_WRONG_LENS = "LENS_NOT_IN_FORCE"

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


@functools.lru_cache(maxsize=8192)
def _signature_holds(signed: bytes, sig_b64: str, pub_b64: str) -> bool:
    """Whether the signature holds over exactly these bytes. The answer depends
    on nothing else, so it is kept: a chain is checked again at every step, and
    a changed byte, signature or key is a different question, asked in full."""
    try:
        Ed25519PublicKey.from_public_bytes(base64.b64decode(pub_b64)).verify(
            base64.b64decode(sig_b64), signed)
        return True
    except (InvalidSignature, ValueError):
        return False


def verify(payload: Any, sig_b64: Any, pub_b64: Any) -> bool:
    if not isinstance(sig_b64, str) or not isinstance(pub_b64, str):
        return False
    try:
        signed = canonical_json(payload)
    except ValueError:
        return False
    return _signature_holds(signed, sig_b64, pub_b64)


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


#: The most cells a grid may have. Every check that reads openings walks
#: every cell, so a grid without a limit could stall the twin or the witness
#: (round 4, R4-13). A lens grid has a few hundred.
MAX_CELLS = 1 << 16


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
    if math.prod(grid["sizes"]) > MAX_CELLS:
        return f"the grid has more than {MAX_CELLS} cells"
    if "bar_moving_reasons" in grid:
        reasons = grid["bar_moving_reasons"]
        if (not isinstance(reasons, list) or not reasons
                or not all(isinstance(r, str) for r in reasons) or reasons != sorted(set(reasons))):
            return "the grid's bar-moving reasons are not a sorted, distinct list of names"
    return None


def closure_gaps(bits: Sequence[bool], grid: Mapping[str, Any]) -> List[List[List[int]]]:
    """Every [uncovered cell, covered cell it is at least as strong as]: a
    committed bar must cover every case at least as strong on every factor as
    one it covers, or a refusal of the stronger case would read as no break.
    Empty when the bar is upward closed. Needs every bit, so it is the
    witness's check (and the signer's), not the person's.

    The cells at least as strong as a covered one are those reached from it
    by single steps, each one band stronger on one factor, so a walk over
    those steps finds them all in cells x factors work, where comparing every
    uncovered cell with every covered one was quadratic (round 5, R5-4)."""
    sizes = list(grid["sizes"])
    cells = list(grid_cells(sizes))
    strides = [math.prod(sizes[k + 1:]) for k in range(len(sizes))]
    steps = [1 if grid["directions"][n] == "higher" else -1 for n in grid["factors"]]
    origin = {i: i for i, b in enumerate(bits) if b}
    todo = list(origin)
    while todo:
        i = todo.pop()
        cell = cells[i]
        for k, step in enumerate(steps):
            if 0 <= cell[k] + step < sizes[k]:
                j = i + step * strides[k]
                if j not in origin:
                    origin[j] = origin[i]
                    todo.append(j)
    return [[cells[j], cells[origin[j]]] for j in sorted(origin) if not bits[j]]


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


def tree_depth(n_leaves: int) -> int:
    """How many levels lie above the leaves of the tree over `n_leaves`
    leaves (tree_levels pads to a power of two): the length of every path."""
    depth = 0
    while (1 << depth) < n_leaves:
        depth += 1
    return depth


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


_COUNTERPARTY_CHARS = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-")


def counterparty_problem(name: Any) -> Optional[str]:
    """None when `name` can name a counterparty: 1 to 120 letters, digits,
    '_', '.' or '-', starting with a letter or digit. A name is also a
    directory name on the signer's and the twin's disks, so nothing that
    could step out of a directory (a separator, '..', a leading dot) passes."""
    if (not isinstance(name, str) or not 0 < len(name) <= 120
            or not name[0].isalnum() or not set(name) <= _COUNTERPARTY_CHARS):
        return f"{name!r} is not a counterparty name"
    return None


def canonical_key(pub_b64: Any) -> Optional[bytes]:
    """The 32 raw bytes of an Ed25519 public key written in its one canonical
    base64 form, or None for anything else (wrong length, stray characters,
    non-zero unused bits, whitespace)."""
    if not isinstance(pub_b64, str):
        return None
    try:
        raw = base64.b64decode(pub_b64, validate=True)
    except ValueError:
        return None
    if len(raw) != 32 or base64.b64encode(raw).decode("ascii") != pub_b64:
        return None
    return raw


def roster_problem(roster: Any) -> Optional[str]:
    """None when `roster` maps at least NOTICE_QUORUM reviewer names to
    public keys, each key under one name only."""
    if not isinstance(roster, Mapping):
        return "the roster is not a mapping"
    if not all(isinstance(n, str) and n.strip() and isinstance(k, str) and k
               for n, k in roster.items()):
        return "the roster has a nameless reviewer or a missing key"
    # One Ed25519 key has several base64 spellings (the last character's unused
    # bits and stray whitespace are ignored by the decoder), so a key must be
    # written one way only, and duplicates are judged on the decoded bytes
    # (round 7, R7-1).
    if not all(canonical_key(k) is not None for k in roster.values()):
        return "the roster has a key that is not written in its canonical form"
    if len({canonical_key(k) for k in roster.values()}) != len(roster):
        return "the roster lists one key under two names"
    if len(roster) < NOTICE_QUORUM:
        return f"the roster has fewer than {NOTICE_QUORUM} reviewers"
    return None


def quorum_size(roster: Mapping[str, str]) -> int:
    """A majority of the roster, and never fewer than NOTICE_QUORUM: two
    names on a larger roster cannot speak for it (round 4, R4-6)."""
    return max(NOTICE_QUORUM, len(roster) // 2 + 1)


def quorum_signed(terms: Any, sigs: Any, roster: Mapping[str, str]) -> bool:
    """True when a quorum (quorum_size) of distinct reviewer keys of `roster`
    signed `terms`. Keys are counted, not names, and a roster that lists one
    key twice counts for nothing."""
    if roster_problem(roster) or not isinstance(sigs, dict):
        return False
    good = {roster[name] for name, sig in sigs.items()
            if isinstance(name, str) and name in roster and verify(terms, sig, roster[name])}
    return len(good) >= quorum_size(roster)


def notice_valid(notice: Mapping[str, Any], roster: Mapping[str, str]) -> bool:
    """A notice counts only with a quorum of the roster in force, as distinct
    keys, signing its terms, which include its place in the chain
    (quorum_signed, NOTICE_TERMS). Whether a notice counts is judged here, by
    whoever reads the chain: check_chain, the twin and the ledger record a
    notice without a quorum, and it then clears nothing."""
    return quorum_signed(notice_terms(notice), notice.get("reviewer_sigs"), roster)


def roster_terms(entry: Mapping[str, Any]) -> Dict[str, Any]:
    return {k: entry.get(k) for k in ROSTER_TERMS}


def pins_problem(pins: Any) -> Optional[str]:
    """None when `pins` names what a checker holds on its own authority: the
    counterparty whose bar it is checking, the signer's public key and the
    public key of the customer's twin that countersigns every entry, and the
    genesis roster of reviewers, from the twin's configuration and not the
    lender's (round 4, R4-6), and the lens identity whose bar is watched,
    pinned the same way (round 6, R6-1). A key, a counterparty, a roster or a
    lens read from the chain or the slip proves nothing."""
    if not isinstance(pins, Mapping):
        return "the pins are not a mapping"
    counterparty = pins.get("counterparty")
    if not isinstance(counterparty, str) or not counterparty.strip():
        return "the pins name no counterparty"
    if not isinstance(pins.get("signer"), str) or not pins["signer"]:
        return "the pins name no signer key"
    if not isinstance(pins.get("witness"), str) or not pins["witness"]:
        return "the pins name no witness key"
    problem = roster_problem(pins.get("roster"))
    if problem:
        return f"the pins name no genesis roster ({problem})"
    if identity_counterparty(pins.get("lens")) != counterparty:
        return "the pins name no lens of the counterparty"
    return None


def unstorable(value: Any) -> bool:
    """True when `value` holds something a JSONB column would not give back
    exactly, so its digest would not match once stored, or would refuse: a
    NUL or an unpaired surrogate in a string or key, a float that is not
    finite, is negative zero or is written with an exponent, or a key that is
    not a string. Such an entry is refused before anyone signs or records it
    (round 4, R4-8 and R4-9). It walks the value with its own stack, so no
    depth of nesting makes it raise (round 5, R5-3)."""
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            if "\x00" in item:
                return True
            try:
                item.encode("utf-8")
            except UnicodeEncodeError:
                return True
        elif isinstance(item, float):
            text = json.dumps(item)
            if (not math.isfinite(item) or (item == 0 and math.copysign(1.0, item) < 0)
                    or "e" in text or "E" in text):
                return True
        elif isinstance(item, Mapping):
            for k, v in item.items():
                if not isinstance(k, str):
                    return True
                stack.extend((k, v))
        elif isinstance(item, (list, tuple)):
            stack.extend(item)
    return False


def initial_state() -> Dict[str, Any]:
    """What check_entry knows before a chain's first entry."""
    return {"prev": GENESIS, "grid": None, "roster": None, "lens": None, "last_row": 0}


def check_entry(state: Dict[str, Any], entry: Any, position: int,
                pins: Mapping[str, Any]) -> Optional[str]:
    """The problem with entry number `position` of a chain, or None. `state`
    is what the entries before it leave (initial_state() before the first);
    when the entry passes, `state` is updated in place to what it leaves. The
    pins must already be checked (pins_problem). This is the one per-entry
    step: check_chain folds it over a whole chain, and the ledger applies it
    to a new entry against the tail of its chain (round 6, lock step)."""
    if not isinstance(entry, Mapping):
        return f"BROKEN_CHAIN at position {position}"
    if entry.get("schema") not in SCHEMAS:
        return f"UNKNOWN_ENTRY at seq {position}"
    # type(...) is int: 1.0 and True equal 1 but are not an entry number, and
    # a slip's positions are read from it (round 7, R7-5).
    if (type(entry.get("seq")) is not int or entry["seq"] != position
            or entry.get("prev_digest") != state["prev"]):
        return f"BROKEN_CHAIN at seq {position}"
    if entry.get("counterparty") != pins["counterparty"]:
        return f"WRONG_COUNTERPARTY at seq {position}"
    if unstorable(entry):
        return f"BAD_VALUE at seq {position}"
    # A cell is compared across entries by its position, so the grid
    # (factors, cut points, directions, on-cut rules) may never change
    # along one chain. Moving to a new grid would need a signed mapping
    # between the two, which this check does not read.
    if state["grid"] is None:
        problem = grid_problem(entry.get("grid"))
        if problem:
            return f"BAD_GRID at seq {position}: {problem}"
        state["grid"] = entry.get("grid")
    elif entry.get("grid") != state["grid"]:
        return f"GRID_CHANGED at seq {position}"
    if entry_digest(entry) != entry.get("digest"):
        return f"BAD_DIGEST at seq {position}"
    if not verify(entry_body(entry), entry.get("signer_sig"), pins["signer"]):
        return f"BAD_SIGNATURE at seq {position}"
    # The twin countersigns each entry once per position, so a chain it
    # never saw (one shown to a single person) carries no countersignature.
    if not verify(witness_payload(entry), entry.get("witness_sig"), pins["witness"]):
        return f"NOT_WITNESSED at seq {position}"
    if position == 0 and entry.get("schema") != COMMITMENT_SCHEMA:
        return "CHAIN_DOES_NOT_START_WITH_A_COMMITMENT"
    named = entry.get("roster")
    if entry["schema"] == COMMITMENT_SCHEMA:
        # A slip's positions are read from these (decision_positions), so
        # a commitment that names no row, or an earlier row than the one
        # before it, could be stepped over (round 4, R4-2).
        row = entry.get("last_row_id")
        if not isinstance(row, int) or isinstance(row, bool) or row < state["last_row"]:
            return f"BAD_ROW_ID at seq {position}"
        state["last_row"] = row
        if state["roster"] is None:
            problem = roster_problem(named)
            if problem:
                return f"BAD_ROSTER at seq {position}: {problem}"
            if dict(named) != dict(pins["roster"]):
                return f"BAD_ROSTER at seq {position}: the genesis roster is not the pinned one"
            state["roster"] = named
        elif named is None:
            # Every commitment names the roster in force: a reader that starts
            # at a commitment (the ledger's flag, a window of the chain) takes
            # its roster from it (round 7, R7-2).
            return f"BAD_ROSTER at seq {position}: a commitment names the roster in force"
        elif named != state["roster"]:
            return f"ROSTER_CHANGED_WITHOUT_QUORUM at seq {position}"
    elif entry["schema"] == ROSTER_SCHEMA:
        problem = roster_problem(named)
        if problem:
            return f"BAD_ROSTER at seq {position}: {problem}"
        if not quorum_signed(roster_terms(entry), entry.get("reviewer_sigs"), state["roster"]):
            return f"ROSTER_CHANGED_WITHOUT_QUORUM at seq {position}"
        state["roster"] = named
    if (entry["schema"] == COMMITMENT_SCHEMA and state["lens"] is None
            and entry["lens_identity"] != pins["lens"]):
        return f"BAD_LENS at seq {position}: the genesis lens is not the pinned one"
    lens, problem = lens_step(state["lens"], entry, state["roster"], pins["counterparty"])
    if problem:
        return f"{problem} at seq {position}"
    state["lens"] = lens
    state["prev"] = entry["digest"]
    return None


def check_chain(chain: Sequence[Mapping[str, Any]], pins: Mapping[str, Any]) -> Optional[str]:
    """None when every entry is numbered in order, linked to the one before,
    carries an honest digest and verifies under the pinned signer key, and the
    roster never changes except by a roster entry its predecessor's quorum
    signed; otherwise the first problem.

    The first entry is a commitment naming the genesis roster. Every later
    commitment that names a roster names the one in force. A roster entry
    (ROSTER_SCHEMA) replaces it only when a quorum of the roster it replaces
    signed its terms, so the operator cannot install reviewers of its own.

    The lens is pinned too (round 6, R6-1). The first commitment names the
    pinned lens, and every later commitment names the lens in force: the
    pinned one, moved only by a valid notice from it (lens_step). So a
    commitment under any other identity, a decoy, is refused everywhere the
    chain is checked."""
    problem = pins_problem(pins)
    if problem:
        return f"BAD_PINS: {problem}"
    state = initial_state()
    for position, entry in enumerate(chain):
        problem = check_entry(state, entry, position, pins)
        if problem:
            return problem
    if not chain:
        return "CHAIN_DOES_NOT_START_WITH_A_COMMITMENT"
    return None


def lens_step(lens: Optional[str], entry: Mapping[str, Any], roster: Optional[Mapping[str, str]],
              counterparty: str) -> "tuple[Optional[str], Optional[str]]":
    """The lens in force after `entry`, and the problem with it or None.

    `lens` is the lens in force before the entry (None before the first
    commitment) and `roster` the roster in force before it. A commitment must
    name the lens in force. A notice moves the bar only when a quorum of the
    roster signed its terms, and then only from the lens in force, to a lens
    of the same counterparty. A notice without a quorum moves nothing and is
    no problem here: coverage_raised and retracted_between already decline
    it. Round 6, R6-1: nothing else moves the lens, so the lens cannot be
    chosen per commitment."""
    if entry.get("schema") == COMMITMENT_SCHEMA:
        if lens is not None and entry.get("lens_identity") != lens:
            return lens, "LENS_NOT_IN_FORCE"
        return entry.get("lens_identity"), None
    if entry.get("schema") == NOTICE_SCHEMA and notice_valid(entry, roster or {}):
        if identity_counterparty(entry.get("to_identity")) != counterparty:
            return lens, "BAD_LENS"
        if lens is None or entry.get("from_identity") != lens:
            return lens, "NOTICE_NOT_FROM_LENS_IN_FORCE"
        return entry["to_identity"], None
    return lens, None


def lens_now(chain: Sequence[Mapping[str, Any]], counterparty: str) -> Optional[str]:
    """The lens in force at the end of `chain`, as lens_step moves it, or None
    when the chain is empty or does not fold cleanly (check_chain says why).
    The chain is taken as checked; a window of entries that starts at a
    commitment folds the same way, since every commitment names its roster."""
    lens: Optional[str] = None
    roster: Optional[Mapping[str, str]] = None
    for entry in chain:
        if entry.get("schema") == ROSTER_SCHEMA:
            roster = entry.get("roster")
        elif entry.get("schema") == COMMITMENT_SCHEMA:
            roster = entry.get("roster") or roster
        lens, problem = lens_step(lens, entry, roster, counterparty)
        if problem:
            return None
    return lens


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


def retracted_between(bits: Mapping[int, bool], chain: Sequence[Mapping[str, Any]],
                      start: int, end: int) -> bool:
    """For one cell, whether a valid notice after `start` and at or before
    `end` retracted it. `bits` as for coverage_raised; the roster that judges
    each notice is the one in force at its place."""
    roster: Mapping[str, str] = {}
    for seq in range(end + 1):
        entry = chain[seq]
        if entry["schema"] == ROSTER_SCHEMA:
            roster = entry.get("roster") or {}
        elif entry["schema"] == NOTICE_SCHEMA:
            if seq > start and bits[seq] and notice_valid(entry, roster):
                return True
        else:
            roster = entry.get("roster") or roster
    return False


def lens_in_force(chain: Sequence[Mapping[str, Any]], before: int, end: int) -> Any:
    """The lens whose bar is in force at `end`: the lens of the commitment at
    `before`, as moved by every valid notice after it and at or before `end`
    whose from_identity is the lens it moves from (round 5, R5-1)."""
    roster: Mapping[str, str] = {}
    lens = None
    for seq in range(end + 1):
        entry = chain[seq]
        if entry["schema"] == ROSTER_SCHEMA:
            roster = entry.get("roster") or {}
        elif entry["schema"] == NOTICE_SCHEMA:
            if (seq > before and entry.get("from_identity") == lens
                    and notice_valid(entry, roster)):
                lens = entry.get("to_identity")
        else:
            roster = entry.get("roster") or roster
            if seq <= before:
                lens = entry.get("lens_identity")
    return lens


# ---------------------------------------------------------------------------
# The person's check
# ---------------------------------------------------------------------------
def retracted_cells(terms: Mapping[str, Any], opening: Any) -> List[List[int]]:
    """The reviewer's check before signing a notice: open its retracted root
    and return the cells it retracts. `opening` is [[bit, salt], ...], one
    pair per grid cell in grid order. Raises ValueError unless the opening is
    exactly the root the terms name, so a reviewer told "one cell" sees every
    cell the root actually retracts (R4-15)."""
    grid = terms.get("grid")
    problem = grid_problem(grid)
    if problem:
        raise ValueError(f"notice terms: {problem}")
    cells = list(grid_cells(grid["sizes"]))
    if (not isinstance(opening, (list, tuple)) or len(opening) != len(cells)
            or any(not isinstance(o, (list, tuple)) or len(o) != 2
                   or not isinstance(o[0], bool) or not isinstance(o[1], str) for o in opening)):
        raise ValueError("the opening does not cover the notice's grid")
    root = tree_levels([leaf_hash(c, b, s) for c, (b, s) in zip(cells, opening)])[-1][0]
    if root != terms.get("retracted_root"):
        raise ValueError("the opening is not the notice's retracted root")
    return [list(c) for c, (b, _) in zip(cells, opening) if b]


def identity_counterparty(identity: Any) -> Optional[str]:
    """The counterparty a lens identity names ("domain:counterparty/name:version"),
    or None. The same rule as binding_precedent.counterparty_of, repeated here
    so this file runs on its own; a test holds the two together."""
    parts = identity.split(":") if isinstance(identity, str) else []
    if len(parts) != 3 or "/" not in parts[1]:
        return None
    return parts[1].split("/", 1)[0]


def slip_payload(slip: Mapping[str, Any]) -> Dict[str, Any]:
    """What the signer signs for a slip: every field but its signature,
    under a name no chain entry or countersignature uses."""
    return {"bar_slip": {k: v for k, v in slip.items() if k != "signer_sig"}}


def _void(why: str) -> Dict[str, Any]:
    return {"verdict": VERDICT_VOID, "findings": [why]}


def decision_positions(chain: Sequence[Mapping[str, Any]], head_seq: int,
                       decision_row_id: int) -> Optional[List[int]]:
    """[before, after] for a decision whose row carries bar head `head_seq`
    and has id `decision_row_id`: the last commitment at or below the head,
    and the first commitment sealed from rows that include the decision
    (its last_row_id at least the decision's). None when either is missing,
    or when the one before was sealed from rows that include the decision."""
    commits = [e for e in chain if e.get("schema") == COMMITMENT_SCHEMA
               and isinstance(e.get("last_row_id"), int) and not isinstance(e["last_row_id"], bool)]
    befores = [e for e in commits if e["seq"] <= head_seq]
    afters = [e for e in commits if e["seq"] > head_seq and e["last_row_id"] >= decision_row_id]
    if not befores or not afters or befores[-1]["last_row_id"] >= decision_row_id:
        return None
    return [befores[-1]["seq"], afters[0]["seq"]]


def check_slip(slip: Mapping[str, Any], chain: Sequence[Mapping[str, Any]],
               pins: Mapping[str, Any],
               receipt: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    """The verdict on one slip. Needs no database and no other person's data.
    `pins` is what the person holds on their own authority: the counterparty
    that decided their case and the signer's and twin's public keys.
    `receipt`, when given, is the person's own decision row ({"id",
    "current_hash", "output"}); the slip must name that row and the bar head
    its output carries. This check takes the receipt as given: a receipt is
    evidence only once its row hash recomputes and the row is on the anchored
    chain (tools/verify_receipts.py, or tools/verify_bar.py with --export,
    which refuses a receipt row that does not recompute). Input that cannot
    be read, in any part, is VOID: the check never raises."""
    try:
        return _check_slip(slip, chain, pins, receipt)
    except Exception as exc:  # any malformed input is a VOID verdict, never a crash
        return _void(f"malformed input ({type(exc).__name__})")


def _check_slip(slip: Mapping[str, Any], chain: Sequence[Mapping[str, Any]],
                pins: Mapping[str, Any],
                receipt: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
    broken = check_chain(chain, pins)
    if broken:
        return _void(broken)
    if not isinstance(slip, Mapping) or slip.get("counterparty") != pins["counterparty"]:
        return _void("the slip is not for the pinned counterparty")
    if not verify(slip_payload(slip), slip.get("signer_sig"), pins["signer"]):
        return _void("the slip is not signed under the pinned signer key")
    if identity_counterparty(slip.get("lens_identity")) != pins["counterparty"]:
        return _void("the slip names no lens of the pinned counterparty")
    head, row_id = slip.get("bar_head"), slip.get("decision_row_id")
    if (not isinstance(head, Mapping) or not isinstance(head.get("seq"), int)
            or isinstance(head.get("seq"), bool) or not isinstance(row_id, int)
            or isinstance(row_id, bool)):
        return _void("the slip carries no bar head and decision row from the time of the decision")
    if not (0 <= head["seq"] < len(chain)) or chain[head["seq"]]["digest"] != head.get("digest"):
        return _void("the slip's bar head is not an entry of this chain")
    if receipt is not None:
        output = receipt.get("output") or {}
        heads = output.get("bar_heads") or {}
        # The case itself, as the lens sealed it in my row: a slip for my
        # row with another cell or outcome is not my slip (round 4, R4-1).
        mine = (output.get("live_lenses") or {}).get(slip["lens_identity"])
        if (receipt.get("id") != row_id
                or receipt.get("current_hash") != slip.get("decision_row_hash")
                or heads.get(pins["counterparty"]) != dict(head)
                or not isinstance(mine, Mapping) or mine.get("bands") != slip.get("bands")
                or mine.get("outcome") != slip.get("outcome")
                or bool(mine.get("binding")) != slip.get("binding")):
            return _void("the slip does not match my receipt")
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
    if not isinstance(slip.get("binding"), bool):
        return _void("slip does not say whether my decision binds the bar")
    if not (0 <= before < after < len(chain)):
        return _void("slip names chain positions the chain does not hold")
    if [before, after] != decision_positions(chain, head["seq"], row_id):
        return _void("slip names commitments other than the ones my decision falls between")
    if (chain[before]["schema"] != COMMITMENT_SCHEMA
            or chain[after]["schema"] != COMMITMENT_SCHEMA):
        return _void("slip names a notice where a commitment belongs")
    # Every path has the depth the grid's size gives, so a cell has one
    # place in the tree: a shorter or longer path could open it, under the
    # same root, from a second leaf with the other bit (RT round 4, R4-14).
    depth = tree_depth(math.prod(sizes))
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
                or len(path) != depth
                or not all(isinstance(h, str) and len(h) == 64 for h in path)):
            return _void(f"malformed opening at seq {seq}")
        if root_from(leaf_hash(cell, bit, salt), index, path) != entry_root(entry):
            return _void(f"opening of my cell fails at seq {seq}")
        bits[seq] = bit

    findings = []
    # A bar committed under another lens than the one that decided my case
    # judges nothing about it: a decoy lens of the same counterparty, with an
    # empty bar, would clear every refusal (round 5, R5-1).
    in_force = lens_in_force(chain, before, head["seq"])
    if in_force != slip["lens_identity"]:
        findings.append(f"{FINDING_WRONG_LENS}: my case was decided under {slip['lens_identity']}, "
                        f"but the bar in force at seq {head['seq']} is {in_force}'s")
    # The bar in force at my decision is the commitment before it less any
    # cell a valid notice retracted up to the bar head; an approval a valid
    # notice retracted before the bar after was sealed is no omission (R4-5).
    if outcome == "adverse" and bits[before] and not retracted_between(bits, chain, before, head["seq"]):
        findings.append(f"{FINDING_BREAK}: refused, but the bar committed at seq {before} "
                        f"covers my case")
    # An approval the lens recorded as not binding (an acknowledged
    # exception) never joins the bar, so its absence is no omission (R4-7).
    if (outcome == "favourable" and slip["binding"] and not bits[after]
            and not retracted_between(bits, chain, head["seq"], after)):
        findings.append(f"{FINDING_OMITTED}: approved, but the bar committed at seq {after} "
                        f"does not cover my case")
    # The ledger flags a decision stamped while an approval under one of the
    # counterparty's lenses was not yet committed: a refusal judged against
    # that bar is a finding, never a block (R4-4, owner decision 3(a)).
    if (outcome == "adverse" and receipt is not None
            and pins["counterparty"] in ((receipt.get("output") or {}).get("bar_not_current") or [])):
        findings.append(f"{FINDING_NOT_CURRENT}: refused against the bar at seq {head['seq']} while "
                        f"an approval made since it was not yet committed")
    if outcome == "adverse":
        raised = coverage_raised(bits, chain, before)
        if raised:
            findings.append(f"{FINDING_RAISED}: my case was {raised}")
    return {"verdict": VERDICT_FINDINGS if findings else VERDICT_CLEAN, "findings": findings}


def main(argv: Sequence[str]) -> int:
    if len(argv) not in (4, 5):
        print("usage: bar_proofs.py SLIP.json CHAIN.json PINS.json [RECEIPT.json]", file=sys.stderr)
        return 2
    loaded = []
    for path in argv[1:]:
        try:
            with open(path) as fh:
                loaded.append(json.load(fh))
        except (OSError, ValueError, RecursionError) as exc:   # an unreadable file is VOID, never a traceback
            loaded = None
            result = _void(f"cannot read {path} ({type(exc).__name__})")
            break
    if loaded is not None:
        result = check_slip(*loaded)
    print(json.dumps(result))
    return 0 if result["verdict"] == VERDICT_CLEAN else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
