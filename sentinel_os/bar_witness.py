"""Precedent Transparency: the customer's twin countersigns the bar chain.

Owner decision (2026-12-05, option 1(a)): the customer's twin is an active
witness of each counterparty's bar chain, not only an after-the-fact
checker. Before the signer records an entry, the twin countersigns it. A
person (bar_proofs.check_slip) and the witness tool (tools/verify_bar.py)
accept only entries carrying the twin's countersignature under the twin key
they pin, so an operator cannot show one person a chain the twin never saw.

What the twin checks before it countersigns. It keeps every entry it has
countersigned for the counterparty and countersigns a new one only when the
whole chain, ending with it, passes bar_proofs.check_chain under the pinned
signer key and its own key: numbered one past its last, linked to it, an
honest digest, the signer's signature, the grid unchanged, the roster changed
only by a quorum of the roster it replaces. It never countersigns two
different entries at one position. Asked again for the entry it countersigned
last, it returns the same countersignature, so a signer whose ledger write
failed can retry the same entry.

Before it countersigns a commitment the twin also recomputes it (round 4,
R4-3; owner decision 1(a)): from its own replica of the decision rows and the
lens profile, the bar of the commitment's lens over the rows up to its
last_row_id must be exactly the bits the signer's opening gives, and the
opening must be the committed root. The commitment must also be current:
last_row_id is at least every decision row the replica holds, so a bar read
"before" an approval it already saw is refused. A replica that has not yet
reached last_row_id refuses too; the signer drops the entry and commits again
later.

This runs on the twin's side, with the twin's key. How the signer reaches it
(the transport) is not part of this module.
"""
import contextlib
import fcntl
import json
import os
import stat
from typing import Any, Callable, Dict, Iterable, Iterator, List, Mapping, Optional, Sequence

import bar_proofs as bpf
import precedent_transparency as pt


def private_dir(path: str) -> str:
    """`path`, created if need be, owned by this user and open to no one else;
    refused if it cannot be made so."""
    os.makedirs(path, mode=0o700, exist_ok=True)
    os.chmod(path, 0o700)
    found = os.lstat(path)
    if (not stat.S_ISDIR(found.st_mode) or stat.S_IMODE(found.st_mode) != 0o700
            or found.st_uid != os.getuid()):
        raise RuntimeError(f"bar state: {path} is not a directory only this user can open")
    return path


def write_private(path: str, obj: Any) -> None:
    """Write JSON to `path` through a fresh owner-only temporary file: a stale
    or planted temporary file is removed first, and the new one is created
    exclusively, never through a link."""
    tmp = path + ".tmp"
    try:
        os.unlink(tmp)
    except FileNotFoundError:
        pass
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(obj, fh)
    os.replace(tmp, path)


class WitnessRefusal(RuntimeError):
    """The twin will not countersign this entry."""


class BarWitness:
    def __init__(self, counterparty: str, signer_public_key: str,
                 private_key_b64: str, state_dir: str, genesis_roster: Mapping[str, str],
                 genesis_lens: str,
                 replica_rows: Callable[[], Iterable[Mapping[str, Any]]],
                 profile: Mapping[str, Any]):
        """`genesis_roster` is the reviewers this twin's own configuration
        names for the counterparty; the first commitment must name exactly
        them (round 4, R4-6). `genesis_lens` is the lens whose bar this twin
        watches; the first commitment must name it, and only a valid notice
        from it moves the watch (round 6, R6-1). `replica_rows` reads the
        decision rows of the twin's own replica and `profile` is the lens
        profile; with them the twin recomputes every commitment (R4-3). There
        are no defaults."""
        problem = bpf.counterparty_problem(counterparty)
        if problem:
            raise ValueError(f"bar witness: {problem}")
        problem = bpf.roster_problem(genesis_roster)
        if problem:
            raise ValueError(f"bar witness: no genesis roster pinned ({problem})")
        if bpf.identity_counterparty(genesis_lens) != counterparty:
            raise ValueError("bar witness: no genesis lens of this counterparty pinned")
        if not private_key_b64:
            raise RuntimeError("bar witness: no key")
        if not state_dir:
            raise RuntimeError("bar witness: no state directory")
        self._priv = private_key_b64
        self.public_key = bpf.public_key_of(private_key_b64)
        if not callable(replica_rows) or not isinstance(profile, Mapping):
            raise RuntimeError("bar witness: no replica of the rows to recompute the bar from")
        self._replica_rows = replica_rows
        self.profile = profile
        self.genesis_roster = dict(genesis_roster)
        self.genesis_lens = genesis_lens
        self.pins = {"counterparty": counterparty, "signer": signer_public_key,
                     "witness": self.public_key, "roster": dict(genesis_roster),
                     "lens": genesis_lens}
        self._dir = private_dir(os.path.join(state_dir, counterparty))

    def _path(self) -> str:
        return os.path.join(self._dir, "chain.json")

    def chain(self) -> List[Dict[str, Any]]:
        """Every entry this twin has countersigned for the counterparty."""
        try:
            with open(self._path()) as fh:
                return json.load(fh)
        except FileNotFoundError:
            return []

    def _save(self, chain: List[Dict[str, Any]]) -> None:
        write_private(self._path(), chain)

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        """One countersignature at a time for this counterparty, across threads
        and processes that share the state directory: the read of the chain,
        the checks and the save are one step, or two entries at one position
        could both be signed (round 7, R7-3)."""
        lock = os.path.join(self._dir, "chain.lock")
        fd = os.open(lock, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)             # closing the descriptor releases the lock

    def countersign(self, entry: Mapping[str, Any],
                    opening: Optional[Sequence[Sequence[Any]]] = None) -> str:
        """The twin's countersignature for `entry`, or WitnessRefusal. A
        commitment comes with its opening ([[bit, salt], ...] per grid cell),
        which the twin holds to the root and to its own recomputation."""
        with self._locked():
            return self._countersign(entry, opening)

    def _countersign(self, entry: Mapping[str, Any],
                     opening: Optional[Sequence[Sequence[Any]]]) -> str:
        chain = self.chain()
        if (chain and entry.get("seq") == chain[-1]["seq"]
                and entry.get("digest") == chain[-1]["digest"]):
            return chain[-1]["witness_sig"]
        signed = dict(entry, witness_sig=bpf.sign(bpf.witness_payload(entry), self._priv))
        broken = bpf.check_chain(chain + [signed], self.pins)
        if broken:
            raise WitnessRefusal(f"bar witness: will not countersign: {broken}")
        if entry.get("schema") == bpf.COMMITMENT_SCHEMA:
            wrong = self._recompute(entry, opening)
            if wrong:
                raise WitnessRefusal(f"bar witness: will not countersign: {wrong}")
        self._save(chain + [signed])
        return signed["witness_sig"]

    def _recompute(self, entry: Mapping[str, Any], opening: Any) -> Optional[str]:
        """Why the commitment is not the bar the replica's rows give, or None."""
        if pt.grid_of(self.profile) != entry.get("grid"):
            return "the commitment's grid is not my profile's"
        if bpf.identity_counterparty(entry.get("lens_identity")) != self.pins["counterparty"]:
            return "the commitment names no lens of this counterparty"
        try:
            bpf.retracted_cells({"grid": entry["grid"], "retracted_root": entry.get("map_root")},
                                [list(pair) for pair in opening])
        except (TypeError, ValueError):
            return "the opening is not the committed root"
        last = entry["last_row_id"]
        try:
            rows = sorted(self._replica_rows(), key=lambda r: r["id"])
        except (KeyError, TypeError) as exc:
            return f"my replica's rows cannot be read ({type(exc).__name__}): a row carries no id"
        held = rows[-1]["id"] if rows else 0
        if held < last:
            return f"my replica has not reached row {last} (it holds up to {held}); try again"
        if held > last:
            return (f"the bar is not current: my replica holds decision rows up to {held}, "
                    f"past the commitment's last_row_id {last}")
        try:
            bits = pt.bar_bits(rows, entry["lens_identity"], self.profile)["bits"]
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            # a malformed replica row is a refusal to countersign, never a crash (round 6, R6-7)
            return f"the bar cannot be read from my replica's rows ({type(exc).__name__})"
        if [bool(b) for b, _ in opening] != [bool(b) for b in bits]:
            return "the committed bar is not the bar my replica's rows give"
        return None
