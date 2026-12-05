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
from typing import Any, Dict, List, Mapping

import bar_proofs as bpf


class WitnessRefusal(RuntimeError):
    """The twin will not countersign this entry."""


class BarWitness:
    def __init__(self, counterparty: str, signer_public_key: str,
                 private_key_b64: str, state_dir: str):
        if not isinstance(counterparty, str) or not counterparty.strip():
            raise ValueError("bar witness: a counterparty is required")
        if not private_key_b64:
            raise RuntimeError("bar witness: no key")
        if not state_dir:
            raise RuntimeError("bar witness: no state directory")
        self._priv = private_key_b64
        self.public_key = bpf.public_key_of(private_key_b64)
        self.pins = {"counterparty": counterparty, "signer": signer_public_key,
                     "witness": self.public_key}
        self._dir = os.path.join(state_dir, counterparty)
        os.makedirs(self._dir, mode=0o700, exist_ok=True)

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
        tmp = self._path() + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(chain, fh)
        os.replace(tmp, self._path())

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
