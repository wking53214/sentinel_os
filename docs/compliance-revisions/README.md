# Compliance revisions

Each re-check of [`COMPLIANCE.md`](../../sentinel_os/COMPLIANCE.md) is one file here, so two pull requests never edit the
same line. CI reads this folder (`tools/doc_freshness.py`).

**When to add one:** your change touches a source file that `COMPLIANCE.md` or an entry here names. The gate lists the
files when one is missing.

1. Re-check the claims that name the files you changed. Correct `COMPLIANCE.md` where one no longer holds.
2. Add `YYYY-MM-DD-<topic>.md` here, in the same commit as the code or a later one:

   ```
   # <topic>

   <date>. Stamp: `main` @ `<sha you checked against>`. <delivery record>: the claims naming `<file>`
   re-checked, and what changed.
   ```

**Rules the gate holds**

- Every entry names a real commit that is already on your branch. Use one from `main`.
- The newest stamp is at most 28 days older than the latest commit.
- A file named in an entry stays watched. Do not delete or shorten old entries: that would drop files from the gate.
- Two branches that change the same file, each with its own entry, merge without a new one. If you resolve a conflict in
  a watched source file by hand, re-check it and add an entry in a commit after the merge.
