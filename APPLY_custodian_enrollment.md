# Delivery record: authenticated enrollment, key change and revocation at the custodian

Branch `harden-custodian-enrollment`, from `main` @ `58c717d` (sentinel_os #176). Date: December 9, 2026.

Hardening item P0-2 from the December 9 rescore: customer registration authentication. The receiver was already
operator-pinned (`APPLY_registration_pinning.md`, `APPLY_register_operator_secret.md`). The custodian (custody model
D) was not. Its `/register-replica` accepted any key from anyone and silently replaced a replica's key, so anyone who
could reach it, Sentinel's operator included, could register a key of their own and then decrypt the customer's rows
or obtain statements in the customer's name. Its own docstring said so.

## Owner decisions (December 9, 2026)

1. The custodian's own operator vouches for keys, not Sentinel's operator (option B). The customer hands its key to
   whoever runs the custodian and confirms the fingerprint through a second channel. Every registration is signed
   with the key registered. Chosen after a red team and a customer walk-through.
2. A key change needs two proofs: the current key's signature over the change, and the custodian operator's listing
   of the new key. If the current key is lost or stolen, it is revoked first, and then the listing and the new key's
   own signature suffice.
3. A key can be revoked at once, by its own signature or by the custodian operator. A thief can use that only to
   lock the customer out, which the operator path recovers from.
4. From the customer walk-through: the customer's probe must check the custodian's log against what the customer
   knows (its own key, the custodian log key it recorded at setup, the requests it signed). Without that, the key
   swap and stolen-key cases would be logged and never noticed.

## Steps

| Step | What changed |
|---|---|
| 1 | `twin_custodian.py`: enrollment list (`TWIN_CUSTODIAN_ENROLLMENT_FILE`, default `enrolled_keys.json` in the custodian's home; refused unless a regular, owner-only file; reread on every registration; no list, no registration). Registration signed by the key registered. A key change needs the current key's signature unless it was revoked. `POST /revoke-key` by the key's signature or the custodian operator's secret (`TWIN_CUSTODIAN_OPERATOR_SECRET`). Replaced and revoked keys are retired (`retired_keys.json`) and refused forever, for registration, decryption and statements. Registrations and revocations are logged, granted or refused, with the full key. All decisions are made under the custodian's lock. |
| 2 | `twin_custodian.py` logs the nonce of every decrypt and statement request. `twin_detector.OptionDDecryptor` takes `sent_nonces_file` and records each nonce before sending. `twin_custody.signing_pub_of` derives a public key from a private one. `twin_probe.py`: `assess_custodian_log` with three checks, each run only when its input is given: the log must be served under the pinned custodian log key (`--custodian-log-key`); every registered key must be the customer's own (from `--sign-key-file`); every grant must carry a nonce from the customer's record (`--sent-nonces-file`). A finding makes the probe non-conformant. |
| 3 | `twin_attestation_spec_v1.md` section 7, `DEPLOYMENT.md` settings, `COMPLIANCE.md` note, this record. |

## Pre-existing tests edited (rule 6)

Setup only. No assertion changed.

- `Tests/test_custodian_statement.py` (step 1): the `desk` fixture enrolls the customer key (listed and signed)
  instead of posting an unsigned registration. One test docstring there still says registration is
  unauthenticated in the reference implementation; it was left as written because rule 6 allows only the setup
  change, and is now out of date.
- `test_twin_live.py` (step 1): the two custodian tests write the enrollment file as the custodian's OS user and
  register with a signature, through a new setup helper `enroll_with_custodian`.

## Tests

New: `Tests/test_custodian_enrollment.py` (12) and `Tests/test_custodian_probe.py` (6). They cover: no list, a list
others can read, and a symlinked list all refused; an unlisted key refused and logged in full; an unsigned or
wrongly signed registration refused; the listing alone and a stolen key alone both unable to change the key; a
proper change retiring the old key for good; self-revocation and operator revocation taking effect at once; a forged
revocation refused; recovery after a lost key; retirement surviving a restart; and, on the probe side, a stolen key
used by someone else, a key placed by the custodian's operator, and a log rewritten and re-signed (caught only with
the pin). On the code at `58c717d`, an unsigned, unlisted key replaced a registered customer key with status 200.

## Known limits

1. The custodian's own operator can still place a key: revoke the customer's key, list another, register it. Every
   step is logged with the full key, and the customer's probe flags it, but only after the fact. This adds no trust
   beyond what the custodian already has (it holds the decryption key), and it holds only while the custodian is run
   by a party separate from Sentinel: a deployment rule the code cannot check.
2. The fingerprint confirmation through a second channel is procedure, not code.
3. The probe's checks run only when given their inputs. Without them its verdict is what it was, and the report says
   `log_key_pinned: false` and `null` for the checks not run.
4. A thief holding the customer key can revoke it, locking the customer out until the operator path re-enrolls a new
   key. Nothing is exposed by that.
5. Registrations and grants logged before this change carry no key or nonce. The probe lists such registrations
   (`registrations_without_key`) and does not count them as foreign, and does not count such grants as unrequested.
6. The receiver's pinned-key file is still replaced by its operator alone; no old-key signature is required there.
   The custodian was the gap the rescore named.
7. Detection depends on someone running the probe. Nothing in the repository schedules it.
