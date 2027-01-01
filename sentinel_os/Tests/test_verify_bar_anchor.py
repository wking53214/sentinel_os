"""Round 6, R6-5 (Step 50): the offline bar check holds an export to the ledger's head.

The export's hash chain has no key, so an operator who edits a row can re-link
and re-hash every row after it and the walk still passes. Held to the head
anchor and the attestation keys the auditor trusts, the same export does not.
"""
import copy
import json
import os
import subprocess  # nosec B404 -- runs this repository's own tool with a fixed argument list
import sys

import pytest

import twin_custody as tc
from Tests.test_bar_signer import IDENTITY, ROSTER
from Tests.test_floor_policy import marked_ledger  # noqa: F401  (fixture)
from Tests.test_verify_bar_tool import TOOL, _REPO, _write, sealed, vb  # noqa: F401  (fixture)

RECEIPTS = os.path.join(_REPO, "tools", "verify_receipts.py")
MALFORMED_ROWS = [["not a row"], [{"record_kind": "governance_decision"}], [{"id": "x"}]]


def _redone(rows, index, mutate):
    """The rows with row `index` changed by `mutate`, and every row after it
    re-linked and re-hashed: what someone holding no key can always do."""
    rows = copy.deepcopy(rows)
    prev = rows[index - 1]["current_hash"] if index else "genesis"
    for i in range(index, len(rows)):
        if i == index:
            mutate(rows[i])
        rows[i]["previous_hash"] = prev
        rows[i]["current_hash"] = tc.recompute_current_hash(rows[i])
        prev = rows[i]["current_hash"]
    return rows


def _flip_approval(row):
    output = row["decision_output"]
    if isinstance(output, str):
        output = json.loads(output)
        output["approved"] = not output["approved"]
        row["decision_output"] = json.dumps(output)
    else:
        output["approved"] = not output["approved"]


def test_an_export_re_hashed_after_an_edit_passes_the_walk_but_not_its_anchor(sealed):  # noqa: F811  (the imported fixture)
    rows = sealed["rows"]
    index = next(i for i, r in enumerate(rows)
                 if r["current_hash"] == sealed["break_slip"]["decision_row_hash"])
    forged = _redone(rows, index, _flip_approval)
    assert vb.export_chain_problem(forged) is None      # the keyless walk is satisfied
    out = vb.check(sealed["bundle"], sealed["signer"].pins, forged,
                   anchor=sealed["anchor"], keys=sealed["keys"])
    assert out["verdict"] == vb.INCONSISTENT
    assert any(r.startswith("ledger: not the ledger's own: ") for r in out["reasons"])


def test_the_honest_export_is_the_ledgers_own_to_its_anchored_head(sealed):  # noqa: F811  (the imported fixture)
    out = vb.check(sealed["bundle"], sealed["signer"].pins, sealed["rows"],
                   anchor=sealed["anchor"], keys=sealed["keys"])
    assert out["verdict"] == vb.CONSISTENT, out["reasons"]
    assert "ledger: ok, the export is the ledger's own, to its anchored head" in out["lines"]


def test_an_export_without_its_anchor_is_not_shown_to_be_the_ledgers_own(sealed):  # noqa: F811  (the imported fixture)
    out = vb.check(sealed["bundle"], sealed["signer"].pins, sealed["rows"])
    assert any(line.startswith("ledger: not anchored: ") for line in out["lines"])
    assert out["verdict"] == vb.INCONSISTENT
    assert out["reasons"] == ["ledger: not anchored: an export needs its head anchor and the trusted keys"]


def test_the_command_line_will_not_check_an_export_without_its_anchor(sealed, tmp_path):  # noqa: F811  (the imported fixture)
    done = subprocess.run(  # nosec B603 -- fixed argument list, no shell
        [sys.executable, TOOL, "--bundle", _write(tmp_path, "bundle.json", sealed["bundle"]),
         "--signer-pub", sealed["signer"].public_key,
         "--witness-pub", sealed["signer"].witness.public_key, "--counterparty", "acme",
         "--roster", _write(tmp_path, "roster.json", ROSTER), "--lens", IDENTITY,
         "--export", _write(tmp_path, "ledger.json", sealed["export"])],
        capture_output=True, text=True, timeout=120)
    assert done.returncode == 2
    assert "--anchor" in done.stderr


def _export_file(sealed, tmp_path, rows):  # noqa: F811  (the imported fixture)
    return _write(tmp_path, "ledger.json", dict(sealed["export"], rows=rows))


@pytest.mark.parametrize("rows", MALFORMED_ROWS)
def test_a_malformed_export_is_a_verdict_on_the_bar_command_line(sealed, tmp_path, rows):  # noqa: F811  (the imported fixture)
    done = subprocess.run(  # nosec B603 -- fixed argument list, no shell
        [sys.executable, TOOL, "--bundle", _write(tmp_path, "bundle.json", sealed["bundle"]),
         "--signer-pub", sealed["signer"].public_key,
         "--witness-pub", sealed["signer"].witness.public_key, "--counterparty", "acme",
         "--roster", _write(tmp_path, "roster.json", ROSTER), "--lens", IDENTITY,
         "--export", _export_file(sealed, tmp_path, rows),
         "--anchor", _write(tmp_path, "ledger.anchor", sealed["anchor"]),
         "--trusted-fingerprints", sealed["fingerprint"], "--key-file", sealed["key_file"]],
        capture_output=True, text=True, timeout=120)
    assert done.returncode == 1
    assert done.stdout.startswith("INCONSISTENT   ledger: the export cannot be read (")
    assert "Traceback" not in done.stderr


@pytest.mark.parametrize("rows", MALFORMED_ROWS)
def test_a_malformed_export_is_a_verdict_on_the_receipts_command_line(sealed, tmp_path, rows):  # noqa: F811  (the imported fixture)
    done = subprocess.run(  # nosec B603 -- fixed argument list, no shell
        [sys.executable, RECEIPTS, "--export", _export_file(sealed, tmp_path, rows),
         "--anchor", _write(tmp_path, "ledger.anchor", sealed["anchor"]),
         "--trusted-fingerprints", sealed["fingerprint"], "--key-file", sealed["key_file"]],
        capture_output=True, text=True, timeout=120)
    assert done.returncode == 1
    assert done.stdout.startswith("TAMPERED row=- ")
    assert "Traceback" not in done.stderr
