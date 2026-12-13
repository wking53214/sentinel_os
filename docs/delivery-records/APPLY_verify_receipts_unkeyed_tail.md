# APPLY: offline tool names rows after the anchor

Branch `claude/verify-receipts-unkeyed-tail`, on `main` @ `280a29f`. One step.

## What was reproduced

A ledger was written to PostgreSQL 16 by the real writer, exported, and
handed to `tools/verify_receipts.py` with an anchor that sealed fewer rows
than the export held. The tool printed a bare `VERIFIED`. The rows after the
anchor's count verify only against the unkeyed hash chain, which anyone who
can write the export can recompute: a consistent forged decision appended
there verified clean. The Rust verifier in STACK-Kernel reports the same
rows under its `rows_after_last_anchor_unkeyed` limitation code; the Python
tool said nothing. The live ledger re-seals its anchor after every write, so
this shows only when an auditor is handed an older anchor.

## Step 1

`tools/verify_receipts.py`: on `VERIFIED`, when the anchor seals fewer rows
than the export holds, print one more line:

    rows_after_last_anchor_unkeyed: N row(s), ids A..B: written after the anchor was sealed; ...

The verdict, the exit code and every failing output are unchanged. The
STACK-Kernel `crosscheck` reads only the first line, its `row=` token and an
`  also: ` line, so it reads this output unchanged.

Docs: the tool's docstring, one sentence in `AUDIT_PLAYBOOK.md` (the pass
line that already explains the unbound-decisions line), and a new
`COMPLIANCE.md` stamp.

## Tests

New: `Tests/test_verify_receipts_unkeyed_tail.py` (real PostgreSQL). The
first test fails against the tool before this step and passes after it; the
other two hold that a full anchor adds no line and that a failing chain
prints no tail line. No pre-existing test was edited.

## Not changed

No ledger column, hash, anchor, signature or record was touched. The CNS pin
is unchanged. `README.md` still says STACK-Kernel's `crosscheck` pins this
repo at `413a194`; a separate STACK-Kernel change moves that pin to
`280a29f`, and the line should be updated once that change merges.
