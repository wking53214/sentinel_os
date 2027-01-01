"""Precedent Transparency: the commitment signer, a service apart from the writer.

Owner decision (2026-12-05): the signer is a separate service run by the
lender's compliance function, and the customer's twin monitors it. The worker
that writes decisions never holds this key. Report mode only: nothing here
blocks or delays a decision.

What it does, for one counterparty:
  commit(identity, roster)   read the bar from ledger rows (precedent_transparency
                             .bar_bits), seal it as a salted Merkle map, sign the
                             chain entry and record it (record_bar_entry).
  prepare_notice / record_notice
                             the only legitimate way to lower coverage: the
                             retracted cells are sealed, a quorum of the roster in
                             force signs the terms, the signer records the entry.
  slip(decision_row)         one decided person's slip, signed: their bands and
                             outcome, the bar head the ledger stamped into their
                             row, the commitments before and after their decision
                             that head and the row id fix (bar_proofs
                             .decision_positions), and the opening of their own
                             cell in every entry.
  witness_bundle()           every opening, for the customer's twin or an examiner
                             (precedent_transparency.raised_cells).

Keys and state. The private key comes from ICEBERG_BAR_SIGNER_KEY_FILE (a file
holding the base64 raw Ed25519 key) or ICEBERG_BAR_SIGNER_KEY; there is no
default, and the signer refuses to start without one. The state directory
(ICEBERG_BAR_SIGNER_STATE_DIR) holds the last entry the signer sealed for
each counterparty and the openings (salts) it must keep to issue slips. The
openings are what keep every other person's cell private: the directory is
created owner-only (mode 0700), tightened if it was left open, and refused if
it cannot be made so; files in it are written owner-only and never through a
link, and a key file that group or others can read is refused. It must be
backed up with the same care as the key.

Every entry is countersigned by the customer's twin (bar_witness) before it is
recorded, and the ledger records it only under the signer and twin keys
pinned in its own configuration (ICEBERG_BAR_PINNED_KEYS).

Continuity. Before it seals anything the signer checks that the chain on the
ledger is entirely its own (every entry verifies under its key) and ends
exactly at the last entry it remembers sealing. A fork, a truncation or an
entry written by anyone else stops it; it never signs past a chain it cannot
vouch for.
"""
import base64
import contextlib
import fcntl
import functools
import json
import os
import secrets
import stat
import threading
from typing import Any, Dict, Iterable, Iterator, List, Mapping, Optional, Sequence

import bar_proofs as bpf
import precedent_transparency as pt
from bar_witness import WitnessRefusal, private_dir, write_private
from governance.authorized_by_attestation import key_fingerprint
from regulatory_cassettes import binding_precedent as bp

KEY_ENV = "ICEBERG_BAR_SIGNER_KEY"
KEY_FILE_ENV = "ICEBERG_BAR_SIGNER_KEY_FILE"
STATE_DIR_ENV = "ICEBERG_BAR_SIGNER_STATE_DIR"
READ_LIMIT = 1_000_000
#: The most grid cells whose hash trees one signer keeps in memory (BarSigner._levels).
TREE_CACHE_CELLS = 1 << 18


class SignerContinuityError(RuntimeError):
    """The chain on the ledger is not the one this signer last sealed."""


def _key_from_env(env: Mapping[str, str]) -> str:
    path = env.get(KEY_FILE_ENV)
    if path:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd) as fh:
            if stat.S_IMODE(os.fstat(fh.fileno()).st_mode) & 0o077:
                raise RuntimeError(f"bar signer: {KEY_FILE_ENV} is readable by others; "
                                   f"make it owner-only (chmod 600)")
            return fh.read().strip()
    value = env.get(KEY_ENV)
    if value:
        return value.strip()
    raise RuntimeError(f"bar signer: no key configured; set {KEY_FILE_ENV} or {KEY_ENV}")


def _one_at_a_time(method):
    """Run a BarSigner method holding the signer's lock (Step 63)."""
    @functools.wraps(method)
    def locked(self, *args, **kwargs):
        with self._locked():
            return method(self, *args, **kwargs)
    return locked


class BarSigner:
    def __init__(self, ledger, profile: Mapping[str, Any], counterparty: str,
                 private_key_b64: str, state_dir: str, witness):
        """`witness` is the customer's twin (bar_witness.BarWitness, or a
        client with its countersign() and public_key): every entry is
        countersigned by it before it is recorded, and its genesis_roster is
        the roster the first commitment must name. There is no default."""
        problem = bpf.counterparty_problem(counterparty)
        if problem:
            raise ValueError(f"bar signer: {problem}")
        if not private_key_b64:
            raise RuntimeError("bar signer: no key")
        if not state_dir:
            raise RuntimeError(f"bar signer: no state directory; set {STATE_DIR_ENV}")
        if witness is None:
            raise RuntimeError("bar signer: no witness; every entry needs the twin's countersignature")
        self.witness = witness
        self.ledger = ledger
        self.profile = profile
        self.counterparty = counterparty
        self._priv = private_key_b64
        self.public_key = bpf.public_key_of(private_key_b64)
        self.name = "bar-signer:" + key_fingerprint(base64.b64decode(self.public_key))
        self.grid = pt.grid_of(profile)
        problem = bpf.grid_problem(self.grid)
        if problem:
            raise ValueError(f"bar signer: {problem}")
        self._dir = private_dir(os.path.join(state_dir, counterparty))
        self._pending_notice: Optional[Dict[str, Any]] = None
        self._pending_roster: Optional[Dict[str, Any]] = None
        self._mutex = threading.RLock()
        self._lock_depth = 0
        self._trees: Dict[int, Any] = {}     # seq -> (opening, tree levels); see _levels
        self._trees_cells = 0

    @property
    def pins(self) -> Dict[str, Any]:
        """What a checker pins for this counterparty (bar_proofs.check_chain).
        The genesis roster and the watched lens are the twin's, not this
        signer's choice (R4-6, R6-1)."""
        return {"counterparty": self.counterparty, "signer": self.public_key,
                "witness": self.witness.public_key, "roster": dict(self.witness.genesis_roster),
                "lens": self.witness.genesis_lens}

    def lens_in_force(self, chain: Optional[List[Dict[str, Any]]] = None) -> Optional[str]:
        """The lens whose bar this counterparty's chain holds now: the pinned
        lens, as valid notices from it have moved it (bar_proofs.lens_now)."""
        chain = self.chain() if chain is None else chain
        if not chain:
            return self.witness.genesis_lens
        return bpf.lens_now(chain, self.counterparty)

    @classmethod
    def from_env(cls, ledger, profile: Mapping[str, Any], counterparty: str, witness,
                 env: Optional[Mapping[str, str]] = None) -> "BarSigner":
        env = os.environ if env is None else env
        return cls(ledger, profile, counterparty, _key_from_env(env), env.get(STATE_DIR_ENV, ""),
                   witness)

    # ---- state on disk -------------------------------------------------
    def _path(self, name: str) -> str:
        return os.path.join(self._dir, name)

    def _write(self, name: str, obj: Any) -> None:
        write_private(self._path(name), obj)

    def _read(self, name: str, default: Any = None) -> Any:
        try:
            with open(self._path(name)) as fh:
                return json.load(fh)
        except FileNotFoundError:
            return default

    def _openings(self, seq: int) -> Dict[str, Any]:
        found = self._read(f"openings_{seq}.json")
        if found is None:
            raise SignerContinuityError(f"no openings kept for seq {seq}")
        return found

    def _levels(self, seq: int, opening: List[List[Any]],
                cells: Sequence[Sequence[int]]) -> List[List[str]]:
        """The hash tree over one entry's opening. Every slip opens its cell in
        every entry up to its own, so a tree is kept once built. It is reused
        only for an equal opening, which the caller reads from disk each time:
        what is on disk decides the slip, never what was kept. Past
        TREE_CACHE_CELLS a tree is built and not kept; the earliest entries,
        which every slip opens, are the ones held."""
        kept = self._trees.get(seq)
        if kept is not None and kept[0] == opening:
            return kept[1]
        levels = bpf.tree_levels([bpf.leaf_hash(c, b, s) for c, (b, s) in zip(cells, opening)])
        if kept is not None:
            self._trees[seq] = (opening, levels)
        elif self._trees_cells + len(opening) <= TREE_CACHE_CELLS:
            self._trees[seq] = (opening, levels)
            self._trees_cells += len(opening)
        return levels

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        """One read-seal-record at a time on this state directory, across
        threads and processes (Step 63). Reentrant: a locked method may call
        another."""
        with self._mutex:
            fd = None
            if not self._lock_depth:
                fd = os.open(self._path("signer.lock"),
                             os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
            try:
                if fd is not None:
                    fcntl.flock(fd, fcntl.LOCK_EX)
                self._lock_depth += 1
                try:
                    yield
                finally:
                    self._lock_depth -= 1
            finally:
                if fd is not None:
                    os.close(fd)     # closing the descriptor releases the lock

    # ---- continuity ----------------------------------------------------
    @_one_at_a_time
    def chain(self) -> List[Dict[str, Any]]:
        """The counterparty's chain as the ledger holds it, after checking it
        is wholly this signer's and ends where this signer last left it."""
        chain = self._resume_pending(self.ledger.bar_chain(self.counterparty))
        head = self._read("head.json")
        if chain:
            broken = bpf.check_chain(chain, self.pins)
            if broken:
                raise SignerContinuityError(f"chain on the ledger is not this signer's: {broken}")
        remembered = (head or {}).get("digest", bpf.GENESIS)
        actual = chain[-1]["digest"] if chain else bpf.GENESIS
        if remembered != actual:
            raise SignerContinuityError(
                f"ledger head {actual[:16]} is not the entry this signer last sealed "
                f"({remembered[:16]}); refusing to sign past it")
        return chain

    def _resume_pending(self, chain: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Finish an entry sealed but not yet recorded (a crash or a refused
        write after the twin countersigned it). The twin countersigns one
        entry per position, so the same entry is retried, never a new one."""
        pending = self._read("pending.json")
        if pending is None:
            return chain
        entry = pending["entry"]
        seq = entry["seq"]
        if len(chain) > seq and chain[seq]["digest"] == entry["digest"]:
            pass                         # it was recorded; only the bookkeeping was lost
        elif len(chain) == seq and entry["prev_digest"] == (chain[-1]["digest"] if chain
                                                            else bpf.GENESIS):
            entry["witness_sig"] = self._countersign(entry)
            self.ledger.record_bar_entry(entry, authorized_by=self.name)
            chain = chain + [entry]
        else:
            raise SignerContinuityError(
                f"an entry sealed for seq {seq} is neither on the ledger nor next on it")
        self._write("head.json", {"seq": seq, "digest": entry["digest"]})
        os.remove(self._path("pending.json"))
        return chain

    # ---- sealing -------------------------------------------------------
    def _seal(self, body: Dict[str, Any], bits: Sequence[bool],
              opening: Optional[List[List[Any]]] = None,
              private: Optional[Mapping[str, Any]] = None) -> Dict[str, Any]:
        """Sign and record one entry. `private` is kept with the openings in
        the state directory and never published."""
        chain = self.chain()
        if chain and chain[-1]["grid"] != self.grid:
            raise ValueError("bar signer: this profile's grid is not the grid the chain commits to; "
                             "a counterparty's chain keeps one grid")
        entry = dict(body, counterparty=self.counterparty, grid=self.grid,
                     seq=len(chain), prev_digest=chain[-1]["digest"] if chain else bpf.GENESIS)
        if body["schema"] == bpf.ROSTER_SCHEMA:
            opening = []                 # a roster change commits to no cells
        else:
            cells = list(bpf.grid_cells(self.grid["sizes"]))
            if opening is None:
                opening = [[bool(b), secrets.token_hex(16)] for b in bits]
            root = bpf.tree_levels([bpf.leaf_hash(c, b, s)
                                    for c, (b, s) in zip(cells, opening)])[-1][0]
            root_key = "map_root" if body["schema"] == bpf.COMMITMENT_SCHEMA else "retracted_root"
            if body.get(root_key) not in (None, root):
                raise ValueError("bar signer: the sealed root does not match the openings")
            entry[root_key] = root
        entry["digest"] = bpf.entry_digest(entry)
        entry["signer_sig"] = bpf.sign(bpf.entry_body(entry), self._priv)
        self._write(f"openings_{entry['seq']}.json",
                    dict(private or {}, opening=opening, last_row_id=body.get("last_row_id")))
        self._write("pending.json", {"entry": entry})
        entry["witness_sig"] = self._countersign(entry)
        self._write("pending.json", {"entry": entry})
        self.ledger.record_bar_entry(entry, authorized_by=self.name)
        self._write("head.json", {"seq": entry["seq"], "digest": entry["digest"]})
        os.remove(self._path("pending.json"))
        return entry

    def _countersign(self, entry: Mapping[str, Any]) -> str:
        """The twin's countersignature. A refusal means the twin signed
        nothing at this position, so the pending entry is dropped and the
        signer can seal another; any other failure keeps it pending, since
        the twin may have signed it."""
        opening = None
        if entry["schema"] == bpf.COMMITMENT_SCHEMA:
            opening = (self._read(f"openings_{entry['seq']}.json") or {}).get("opening")
        try:
            return self.witness.countersign(entry, opening)
        except WitnessRefusal:
            os.remove(self._path("pending.json"))
            raise

    def _rows(self) -> List[Mapping[str, Any]]:
        rows = list(reversed(self.ledger.get_decisions(limit=READ_LIMIT)))
        if len(rows) >= READ_LIMIT:
            raise RuntimeError("bar signer: the record is larger than one read; "
                               "refusing to commit to part of it")
        return rows

    def roster_in_force(self, chain: Optional[List[Dict[str, Any]]] = None
                        ) -> Optional[Dict[str, str]]:
        """The genesis roster, as replaced by every roster change since; None
        before the first commitment."""
        roster = None
        for entry in self.chain() if chain is None else chain:
            if entry["schema"] == bpf.ROSTER_SCHEMA or (
                    entry["schema"] == bpf.COMMITMENT_SCHEMA and roster is None):
                roster = dict(entry["roster"])
        return roster

    def _own_lens(self, identity: str) -> None:
        """The ledger stamps a decision's bar head for the counterparty its
        lens identity names, so this signer seals only that counterparty's
        lenses."""
        if bp.counterparty_of(identity) != self.counterparty:
            raise ValueError(f"bar signer: {identity!r} is not a lens of {self.counterparty!r}")

    @_one_at_a_time
    def commit(self, identity: str, roster: Optional[Mapping[str, str]] = None
               ) -> Dict[str, Any]:
        """Seal the bar the rows hold. The first commitment names the genesis
        roster; later ones carry the roster in force, which `roster`, if
        given, must equal: a roster changes only by prepare_roster_change and
        record_roster_change."""
        self._own_lens(identity)
        in_force = self.roster_in_force()
        if in_force is None:
            if roster is None:
                raise ValueError("bar signer: the first commitment names the genesis roster")
            problem = bpf.roster_problem(roster)
            if problem:
                raise ValueError(f"bar signer: {problem}")
            in_force = dict(roster)
        elif roster is not None and dict(roster) != in_force:
            raise ValueError("bar signer: that is not the roster in force; a roster changes only "
                             "by a roster change its quorum signs")
        # After a notice moves the bar off a lens, that lens commits no more:
        # its bar would cover again what the notice retracted (R4-5).
        # The watched lens is pinned by the twin; only a valid notice from it
        # moves the watch (round 6, R6-1). A notice that moved nothing (no
        # quorum) leaves the lens in force as it was, so commits under it stay open.
        lens = self.lens_in_force()
        notices = [e for e in self.chain() if e["schema"] == bpf.NOTICE_SCHEMA]
        if (notices and notices[-1]["from_identity"] == identity
                and notices[-1]["to_identity"] != identity and lens != identity):
            raise ValueError("bar signer: a notice moved the bar off that lens; "
                             "commit under the lens it moved to")
        if identity != lens:
            raise ValueError(f"bar signer: the bar is watched under {lens!r}; commit under that "
                             f"lens, or move the watch with a notice from it")
        rows = self._rows()
        try:
            bar = pt.bar_bits(rows, identity, self.profile)
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            # a malformed ledger row is a refusal to commit, never a crash (round 6, R6-7)
            raise ValueError(f"bar signer: the bar cannot be read from the ledger's rows "
                             f"({type(exc).__name__})") from exc
        if bpf.closure_gaps(bar["bits"], self.grid):
            raise ValueError("bar signer: the bar read from the rows is not upward closed; "
                             "refusing to commit it")
        # How many approvals set the bar is kept, never published: with one's
        # own slip it can give away other cells (a bar set by one approval is
        # the closure of that approval's cell).
        return self._seal({"schema": bpf.COMMITMENT_SCHEMA, "lens_identity": identity,
                           "roster": in_force,
                           "last_row_id": max((r["id"] for r in rows), default=0)},
                          bar["bits"], private={"frontier_size": bar["frontier_size"]})

    @_one_at_a_time
    def prepare_notice(self, from_identity: str, to_identity: str, reason: str,
                       retracted_cells: Optional[Iterable[Sequence[int]]] = None
                       ) -> Dict[str, Any]:
        """The terms reviewers sign. By default every cell the last
        commitment covers is retracted. Operating rule (R6-3, limit 21): no
        decision is in flight between this call and record_notice, or its
        person reads LENS_NOT_IN_FORCE."""
        self._own_lens(from_identity)
        self._own_lens(to_identity)
        chain = self.chain()
        if self.lens_in_force(chain) != from_identity:
            raise ValueError("bar signer: a notice moves the watch from the lens in force only")
        # Seal the decisions made since the last commitment under the lens
        # they were made under, before the bar moves off it (R4-5).
        sealed_to = max((e.get("last_row_id", 0) for e in chain
                         if e["schema"] == bpf.COMMITMENT_SCHEMA), default=0)
        if chain and max((r["id"] for r in self._rows()), default=0) > sealed_to:
            self.commit(from_identity)
            chain = self.chain()
        cells = list(bpf.grid_cells(self.grid["sizes"]))
        if retracted_cells is None:
            last = max(e["seq"] for e in chain if e["schema"] == bpf.COMMITMENT_SCHEMA)
            bits = [bool(b) for b, _ in self._openings(last)["opening"]]
        else:
            wanted = {tuple(c) for c in retracted_cells}
            bits = [tuple(c) in wanted for c in cells]
        opening = [[b, secrets.token_hex(16)] for b in bits]
        root = bpf.tree_levels([bpf.leaf_hash(c, b, s) for c, (b, s) in zip(cells, opening)])[-1][0]
        terms = {"counterparty": self.counterparty, "from_identity": from_identity,
                 "to_identity": to_identity, "reason": reason, "retracted_root": root,
                 "grid": self.grid, "seq": len(chain),
                 "prev_digest": chain[-1]["digest"] if chain else bpf.GENESIS}
        self._pending_notice = {"terms": terms, "opening": opening}
        return dict(terms)

    def notice_opening(self) -> List[List[Any]]:
        """The opening of the prepared notice's retracted root, for the
        reviewers: bar_proofs.retracted_cells(terms, opening) shows them
        every cell they would retract before they sign (R4-15)."""
        if self._pending_notice is None:
            raise ValueError("bar signer: no notice prepared")
        return [list(pair) for pair in self._pending_notice["opening"]]

    @_one_at_a_time
    def record_notice(self, reviewer_sigs: Mapping[str, str]) -> Dict[str, Any]:
        """Record the prepared notice. Refused unless a quorum of the roster in
        force signed exactly its terms."""
        if self._pending_notice is None:
            raise ValueError("bar signer: no notice prepared")
        chain = self.chain()
        terms = self._pending_notice["terms"]
        if terms["seq"] != len(chain):
            raise ValueError("bar signer: the chain has moved since the notice was prepared; "
                             "prepare it again and have it signed for its new place")
        roster = self.roster_in_force(chain) or {}
        notice = dict(terms, reviewer_sigs=dict(reviewer_sigs))
        if not bpf.notice_valid(notice, roster):
            raise ValueError("bar signer: the notice lacks a quorum of the roster in force")
        body = dict(notice, schema=bpf.NOTICE_SCHEMA)
        entry = self._seal(body, [], opening=self._pending_notice["opening"])
        self._pending_notice = None
        return entry

    @_one_at_a_time
    def prepare_roster_change(self, roster: Mapping[str, str]) -> Dict[str, Any]:
        """The terms a quorum of the roster in force signs to replace it."""
        problem = bpf.roster_problem(roster)
        if problem:
            raise ValueError(f"bar signer: {problem}")
        chain = self.chain()
        if self.roster_in_force(chain) is None:
            raise ValueError("bar signer: no genesis roster yet; the first commitment names it")
        terms = {"counterparty": self.counterparty, "roster": dict(roster), "seq": len(chain),
                 "prev_digest": chain[-1]["digest"]}
        self._pending_roster = terms
        return dict(terms)

    @_one_at_a_time
    def record_roster_change(self, reviewer_sigs: Mapping[str, str]) -> Dict[str, Any]:
        """Record the prepared roster change. Refused unless a quorum of the
        roster it replaces signed exactly its terms."""
        terms = self._pending_roster
        if terms is None:
            raise ValueError("bar signer: no roster change prepared")
        chain = self.chain()
        if terms["seq"] != len(chain):
            raise ValueError("bar signer: the chain has moved since the roster change was "
                             "prepared; prepare it again and have it signed for its new place")
        if not bpf.quorum_signed(terms, dict(reviewer_sigs), self.roster_in_force(chain)):
            raise ValueError("bar signer: the roster change lacks a quorum of the roster in force")
        entry = self._seal(dict(terms, reviewer_sigs=dict(reviewer_sigs),
                                schema=bpf.ROSTER_SCHEMA), [])
        self._pending_roster = None
        return entry

    # ---- slips and the witness ------------------------------------------
    @_one_at_a_time
    def slip(self, row: Mapping[str, Any], identity: str) -> Dict[str, Any]:
        """The slip for one recorded decision row (as get_decisions returns it)."""
        entry = bp.entry_of_row(row, identity)
        if entry is None or entry.get("status") == bp.STATUS_NOT_COMPARABLE:
            raise ValueError("bar signer: this row has no comparable entry for that lens")
        # The bar head the ledger stamped into the row when it was written
        # fixes which commitments the slip may use (RT-1).
        head = ((row.get("output") or {}).get("bar_heads") or {}).get(self.counterparty)
        if not isinstance(head, Mapping):
            raise ValueError("bar signer: this row carries no bar head; it was decided before "
                             "the counterparty's first commitment")
        chain = self.chain()
        if not (0 <= head["seq"] < len(chain)) or chain[head["seq"]]["digest"] != head["digest"]:
            raise SignerContinuityError("bar signer: the row's bar head is not an entry of the chain")
        positions = bpf.decision_positions(chain, head["seq"], row["id"])
        if positions is None:
            raise ValueError("bar signer: no commitment yet on both sides of this decision")
        return self._slip(entry["bands"], entry["outcome"], positions[0], positions[1],
                          row.get("current_hash"), dict(head), row["id"], identity,
                          bool(entry.get("binding")))

    def _slip(self, bands: Mapping[str, int], outcome: str, before: int, after: int,
              row_hash: Optional[str], bar_head: Mapping[str, Any],
              row_id: int, identity: str, binding: bool = True) -> Dict[str, Any]:
        cells = list(bpf.grid_cells(self.grid["sizes"]))
        cell = pt.cell_of(bands, self.profile)
        index = bpf.cell_index(cell, self.grid["sizes"])
        proofs = {}
        for seq in range(after + 1):
            opening = self._openings(seq)["opening"]
            if not opening:
                continue                 # a roster change commits to no cells
            levels = self._levels(seq, opening, cells)
            bit, salt = opening[index]
            proofs[str(seq)] = {"bit": bool(bit), "salt": salt,
                                "path": bpf.path_for(levels, index)}
        names = self.grid["factors"]
        slip = {"counterparty": self.counterparty, "lens_identity": identity, "binding": binding,
                "bands": {n: int(bands[n]) for n in names},
                "outcome": outcome, "decision_row_hash": row_hash, "decision_row_id": row_id,
                "bar_head": dict(bar_head), "before_seq": before, "after_seq": after,
                "proofs": proofs}
        slip["signer_sig"] = bpf.sign(bpf.slip_payload(slip), self._priv)
        return slip

    @_one_at_a_time
    def witness_bundle(self) -> Dict[str, Any]:
        chain = self.chain()
        return {"chain": chain, "signer_public_key": self.public_key,
                "witness_public_key": self.witness.public_key,
                "openings": [[{"bit": bool(b), "salt": s}
                              for b, s in self._openings(e["seq"])["opening"]] for e in chain]}
