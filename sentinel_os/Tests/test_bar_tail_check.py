"""Round 6, lock step (Step 49): the ledger checks a new bar entry against the
tail of its chain, not the whole chain, under the append lock.

The per-entry checks are the same ones check_chain makes (bar_proofs.check_entry),
so a tail check accepts and refuses what a whole-chain check does. These tests
pin the two things the tail reader must get right: it never folds the whole
chain, and a commitment that names no roster is refused (Step 57; it took the
roster in force until then).
"""
import pytest

import bar_proofs as bpf
from Tests.test_bar_ledger_rows import SIGNER, _entry, _seal, _three, ledger  # noqa: F401  (fixture)
from Tests.test_floor_policy import marked_ledger  # noqa: F401  (fixture)


def test_the_write_check_reads_the_tail_not_the_whole_chain(ledger, monkeypatch):  # noqa: F811  (the imported fixture)
    written = _three(ledger)

    def whole_chain(*_args, **_kwargs):
        raise AssertionError("the write check folded the whole chain")

    monkeypatch.setattr(bpf, "check_chain", whole_chain)
    nxt = _entry("acme", 3, written[-1]["digest"])
    ledger.record_bar_entry(nxt, authorized_by=SIGNER)
    assert ledger.bar_chain("acme")[-1] == nxt


def test_a_commitment_that_names_no_roster_is_refused(ledger):  # noqa: F811  (the imported fixture)
    written = _three(ledger)
    body = {k: v for k, v in _entry("acme", 3, written[-1]["digest"]).items()
            if k not in ("digest", "signer_sig", "witness_sig")}
    body["roster"] = None
    nxt = _seal(body)
    with pytest.raises(ValueError, match="a commitment names the roster in force"):
        ledger.record_bar_entry(nxt, authorized_by=SIGNER)
    assert ledger.bar_chain("acme") == written
    assert ledger.verify_chain()["ok"] is True
