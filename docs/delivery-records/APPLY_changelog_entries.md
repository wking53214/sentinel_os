# One file per changelog entry

The owner asked for this on January 1, 2027, as the same fix for `docs/CHANGELOG.md` that
`APPLY_compliance_revisions.md` made for `COMPLIANCE.md`.

| Step | What changed |
|---|---|
| 1 | New entries go in `docs/changelog/`, one file each. A note in `CHANGELOG.md`, where entries used to be added, says so. `SECURITY.md`, the docs index and the delivery-records index point there. |

- Existing entries were not moved or edited.
- No tool or test reads the changelog, so nothing else changed, and nothing enforces the new place.
- Two pull requests that add neighbouring rows to `docs/delivery-records/README.md` can still conflict.

Pre-existing tests edited (rule 6): none.
