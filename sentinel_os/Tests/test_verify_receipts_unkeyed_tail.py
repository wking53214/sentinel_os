"""tools/verify_receipts.py names the rows its anchor does not vouch for.

An anchor seals the head hash at a row count. With an older anchor, the rows
after that count verify against the unkeyed chain alone, which anyone who
can write the export can recompute. Before this change the tool printed a
bare VERIFIED over them (reproduced on a ledger written to PostgreSQL by the
real writer). Expected output lines are written out by hand.
Delivery record: docs/delivery-records/APPLY_verify_receipts_unkeyed_tail.md.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_governance_harness_stress import requires_pg  # noqa: E402

KEY = os.environ["ICEBERG_LEDGER_ATTESTATION_KEY"].encode()     # the key test_ledger starts under


def _run(test_ledger, tmp_path, tail):
    """Three decisions (after the ledger's own attestation_policy marker),
    and an anchor sealing all but the last `tail` rows."""
    import twin_custody as tc
    import governance.authorized_by_attestation as att
    from test_verdict_receipts import _params, _record, _rows, _verdict
    for _ in range(3):
        assert test_ledger.append_decision(_record(), governance_params=_params())
    rows = _rows()
    sealed = len(rows) - tail
    anchor = tmp_path / "ledger.anchor"
    tc.write_head_anchor(str(anchor), rows[sealed - 1]["current_hash"], sealed, KEY)
    key_file = tmp_path / "keys.txt"
    key_file.write_text(KEY.decode() + "\n")
    verdict, run = _verdict(tmp_path, rows, anchor, key_file, [att.key_fingerprint(KEY)])
    return rows, verdict, run


@requires_pg
def test_rows_after_an_older_anchor_are_named_and_the_verdict_is_unchanged(test_ledger, tmp_path):
    rows, verdict, run = _run(test_ledger, tmp_path, tail=2)
    assert verdict == "VERIFIED" and run.returncode == 0, run.stdout + run.stderr
    assert run.stdout.splitlines() == [
        "VERIFIED",
        f"  rows_after_last_anchor_unkeyed: 2 row(s), ids {rows[-2]['id']}..{rows[-1]['id']}: "
        "written after the anchor was sealed; the rows verify against the unkeyed chain only, "
        "which anyone who can write the export can recompute",
    ]


@requires_pg
def test_an_anchor_over_every_row_adds_no_line(test_ledger, tmp_path):
    rows, verdict, run = _run(test_ledger, tmp_path, tail=0)
    assert verdict == "VERIFIED" and run.returncode == 0, run.stdout + run.stderr
    assert run.stdout.splitlines() == ["VERIFIED"]


@requires_pg
def test_a_finding_is_printed_as_before_with_no_tail_line(test_ledger, tmp_path):
    """The note is for VERIFIED only; a failing chain prints what it did."""
    import json
    import twin_custody as tc
    import governance.authorized_by_attestation as att
    from test_verdict_receipts import _params, _record, _rows, _verdict
    for _ in range(3):
        assert test_ledger.append_decision(_record(), governance_params=_params())
    rows = _rows()
    anchor = tmp_path / "ledger.anchor"
    tc.write_head_anchor(str(anchor), rows[0]["current_hash"], 1, KEY)
    rows[-1]["input_data"] = json.loads(json.dumps(dict(rows[-1]["input_data"], score=0.99)))
    key_file = tmp_path / "keys.txt"
    key_file.write_text(KEY.decode() + "\n")
    verdict, run = _verdict(tmp_path, rows, anchor, key_file, [att.key_fingerprint(KEY)])
    assert verdict == "TAMPERED" and run.returncode == 1, run.stdout + run.stderr
    assert not any("rows_after_last_anchor_unkeyed" in line for line in run.stdout.splitlines())
