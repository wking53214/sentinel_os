# Delivery record: signed cassette bindings

On `main` @ `c32f3bc`. Date: December 31, 2026.

A `cassette_binding` row decides which parameters and code may use a cassette version label, and the first one for a
label wins. The harness bound without a name, and only a row that names someone is signed. Whoever could insert a row,
the runtime account included, could claim a label first. The real service then refused to start.

## Before you upgrade

1. **Everyone who checks the ledger upgrades first.** There is one new row kind, `binding_attestation`, written once at
   the first binding. Older checkers report it as altered. A customer replaces `twin_custody.py`,
   `canonical_fields.py` and `twin_detector.py` together.
2. **Stop every older worker before starting a new one.** A binding an older one writes after that row is `UNATTESTED`
   and is not counted.
3. **No version label changes.** Bindings already on the ledger still hold and still verify.
4. **GSA-815 was not read or run.** It shares this ledger code, so its ledger gets the new row as well.

Rollback: nothing stored is re-hashed and no column was added. An older build's own check reports the new row as altered.

## Steps

| Step | What changed |
|---|---|
| 1 | The ledger signs every binding, over the version and both hashes (`abv3`, the format decisions use). `binding_attestation` marks where that begins. From it on, a binding with no name or no signature is `UNATTESTED` in `verify_chain`, in the witness and in `tools/verify_receipts.py`. |
| 2 | A binding after the marker with no name, no signature, or a signature a held key contradicts no longer claims its label. The ledger logs it as `SECURITY`, writes its own, and `verify_chain` goes on reporting the forged one. |
| 3 | Documents and this record. |

## Two choices

- **The ledger signs, not the harness.** The binding names `sentinel_os:bind_cassette_version` unless its caller names
  someone (a lens insertion does). Passing the worker's own service name would have meant editing
  `governance_harness.py`, which is in every cassette's code hash: every cassette and lens, customers' own included,
  would need a new label, and each Binding Precedent lens would start an empty pool.
- **An unknown key stops the service.** The key may be a real one that was rotated out and not listed. Passing over a
  real binding would let changed content take its label, which is what the binding exists to prevent.

## Pre-existing tests edited (rule 6)

| Test | Step | Edit |
|---|---|---|
| `Tests/test_always_named_kinds.py` | 1 | the new kind in the list of kinds that always name someone |
| `Tests/test_governance_harness.py` | 1 | `test_harness_binds_cassette_on_construction` reads the name and signature columns too; it rebuilds the hash from the columns it reads |

## Tested

- `Tests/test_signed_bindings.py` against the code of `main`: 14 fail, 6 pass (those hold behaviour that did not change).
  Against the new code: all 20 pass. Each step also passed on its own commit.
- The rest of the suite, on the code of step 2, in parts with a database each: 2579 passed, 0 failed, 6 skipped
  (Census key). `Tests/test_precedent_transparency_first_light.py` was still running when this was written; the pull
  request's CI runs everything as one.
- ruff and bandit are clean. The code hashes of the shipped cassettes and lens have not moved.

## Limits that remain

- **Someone who may insert rows can still stop a start,** by signing a forged binding with a made-up key, or by copying
  an older signature (`abv2`, which covers no content) from a lens binding made before this change. It is loud, the
  error or `verify_chain` names it, and a new version label gets past it. Closing it needs a database account that
  cannot insert such a row, not another check here.
- A label claimed before the marker was written still counts.
- One key signs everything, so whoever holds it can sign a binding.
- The marker itself is signed in the older format. It carries only a date.
- These rows still carry no signature: `observed_event` rows, notes of a refused duplicate, rows whose writer names no
  one, and rows written through the older `append` path.
