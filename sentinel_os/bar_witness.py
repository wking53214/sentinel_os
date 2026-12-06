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

This runs on the twin's side, with the twin's key. How the signer reaches it
(the transport) is not part of this module.
"""
import json
import os
import stat
from typing import Any, Dict, List, Mapping

import bar_proofs as bpf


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
                 private_key_b64: str, state_dir: str, genesis_roster: Mapping[str, str]):
        """`genesis_roster` is the reviewers this twin's own configuration
        names for the counterparty; the first commitment must name exactly
        them (round 4, R4-6). There is no default."""
        problem = bpf.counterparty_problem(counterparty)
        if problem:
            raise ValueError(f"bar witness: {problem}")
        problem = bpf.roster_problem(genesis_roster)
        if problem:
            raise ValueError(f"bar witness: no genesis roster pinned ({problem})")
        if not private_key_b64:
            raise RuntimeError("bar witness: no key")
        if not state_dir:
            raise RuntimeError("bar witness: no state directory")
        self._priv = private_key_b64
        self.public_key = bpf.public_key_of(private_key_b64)
        self.genesis_roster = dict(genesis_roster)
        self.pins = {"counterparty": counterparty, "signer": signer_public_key,
                     "witness": self.public_key, "roster": dict(genesis_roster)}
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

    def countersign(self, entry: Mapping[str, Any]) -> str:
        """The twin's countersignature for `entry`, or WitnessRefusal."""
        chain = self.chain()
        if (chain and entry.get("seq") == chain[-1]["seq"]
                and entry.get("digest") == chain[-1]["digest"]):
            return chain[-1]["witness_sig"]
        signed = dict(entry, witness_sig=bpf.sign(bpf.witness_payload(entry), self._priv))
        broken = bpf.check_chain(chain + [signed], self.pins)
        if broken:
            raise WitnessRefusal(f"bar witness: will not countersign: {broken}")
        self._save(chain + [signed])
        return signed["witness_sig"]
