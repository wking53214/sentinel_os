# Changelog

> **Status: historical record.** Each entry describes the tree as it was on its date, and where a later change superseded an entry, that entry says so. On 2026-11-06 the file and folder additions and removals named in the 2026-07 to 2026-10 entries were spot-checked against the repository and matched (for example, `Engines/`, `Sim/` and `api_server_resilient.py` are gone). Run counts, test totals and claims about the GSA-815 and Conservation_Kernel repositories were not re-run. For the current layout, see `README.md` and `STACK.md` in the repository root.


Dated, human-readable summary of notable changes. Git history has the
full detail; this is the skim version.

**New entries do not go here.** Each is one file in [`changelog/`](changelog/README.md), so two pull
requests never edit the same lines. This file holds the entries written before that, up to 2027-01-01.

## 2027-01-01

- **Two pull requests no longer collide on `COMPLIANCE.md`.** Each re-check of it is now its own file in
  `docs/compliance-revisions/`. The freshness gate reads those files, watches the same source files as
  before, and holds each branch to its own entry. Delivery record: `APPLY_compliance_revisions.md`.
- **A denial the applicant can check (opt-in).** Three sibling repositories can be connected, each off until
  configured. HERALD: a figure in a denial reason that is nowhere in the applicant's file is flagged. UAI-2:
  an AI reviewer is shown the fields you list, and can only raise a concern. ZTS: a letter leaves only as
  written, for the decision in force, with a one-time grant for that text. No cassette's label moved. See
  `CONNECTIONS.md`. Delivery record: `APPLY_connections.md`.
- **A ledger can sign through SIGNET and hold no key (opt-in, one way).** SIGNET, a separate program, signs
  each row and each anchor seal and logs every signature. `tools/signed_digests.py` lists what the ledger
  says was signed, and SIGNET's `match-log` compares the two, which finds history that was rewritten and
  signed again. Unset, nothing signs or checks differently; the signature column is widened by the next
  bootstrap. Delivery record: `APPLY_signet_connection.md`.
- **CI runs the suite once, and the bar signer no longer repeats finished work.** The signer keeps each
  chain entry's hash tree, and a signature already checked over the same bytes and key is not checked
  again. No check, slip or verdict changes. The `Summarize results` step, which ran every test a second
  time, is gone. Delivery record: `APPLY_ci_speed.md`.
- **Actions decided by observe-perceive can be handed over for custody.** A new rule pack,
  `governed_action`, holds what was approved or refused against an effect log kept by the system that
  was acted on, and its lens records every case. `tools/compare_action_log.py` names a gate's log that
  was rewritten or shortened after the handoff. Compose passes `SENTINEL_CASSETTE` to the worker; unset,
  it stays `mortgage`. No other rule pack's label moved. Delivery record: `APPLY_action_custody.md`.
- **The writer no longer holds the database owner's login.** The worker, the twin shipper and the
  ledger commands open the ledger with the restricted account only. A person sets the database up
  once with `scripts/bootstrap_ledger.py`, and again after an upgrade. In production the ledger
  refuses to open in a process that holds the owner password. Read "Upgrading a deployment whose
  worker held the owner password" in `DEPLOYMENT.md` first: images built with a `.env` beside them
  contain that file. The signing key and the anchor are still in the writer.
  Delivery record: `APPLY_writer_without_owner_login.md`.
- **The compose worker starts.** Its anchor volume belonged to root, so it stopped at every start.
- **Two reviews, no code:** the separate signer design is revised, and
  `ATTESTATION_COVERAGE_REVIEW_v1.md` lists what a false unsigned row can do. A false deletion
  record can turn a retention finding from `overdue` to `deleted_on_time`.
- **That false deletion record no longer counts.** Contract, deletion and disclosure records are
  signed over their content from a new `evidence_attestation` row on, both checkers name one that
  is not, and the reports leave it out. The twin shipper has a login that can only read, the
  writer cannot choose a row's number or time, and an event no signed decision lists is reported. Upgrade
  the checkers first, then run the bootstrap, then start the worker. Whoever holds the signing key
  can still forge. Delivery record: `APPLY_signed_evidence.md`.
- **A refused cassette swap leaves the current cassette governing.** The harness used to keep the
  refused one. Nothing in this repository swaps while running; a program of its own that calls
  `swap_cassette` could have been affected. Every cassette and the Reg B lens have a new version
  label. Delivery record: `APPLY_refused_swap.md`.
- **A denial reason of "Other" with nothing after it is flagged.** The Regulation B reason screen
  used to pass it as specific, in the worker and in the fair lending test. Reports over the same
  file can now show more flags. The lens label is 1.0.3. Delivery record: `APPLY_other_reason.md`.
- **So is a bare number or mashed keys** ("9", "asdf"). The lens label is 1.0.4. **The cohort sweep no
  longer takes the owner login:** the bootstrap makes its table and its account. A deployment that
  runs `obligation_sweep.py` must change its settings first; see "Upgrading a cohort sweep that used the
  owner password" in `DEPLOYMENT.md`. Delivery record: `APPLY_sweep_login_and_reason_codes.md`.

## 2026-12-31

- **The customer's submission check fits the current worker.** Every job the worker had recorded
  read as `absent_everywhere`, because the detector looked for `call_sid` and the worker seals
  `episode_id`. A submitted correction is now `correction_not_identified`, still a finding.
  Customers upgrade `twin_detector.py` and `twin_custody.py` together.
- **One request cannot fill the custodian's log.** A logged value is cut at 1000 characters.
  Delivery record for both: `APPLY_submission_job_ids.md`.
- **Cassette bindings are signed.** The first binding decides which content may use a version
  label, and nothing signed it, so whoever could insert a row could claim a label first and keep
  the service from starting. The ledger now signs each one and passes over one it can show it did
  not write. Upgrade the checkers before the worker (new row kind `binding_attestation`), and stop
  older workers first. No label changes. Delivery record: `APPLY_signed_bindings.md`.
- **A correction says which submission it records.** The ledger seals the job id in the hashed
  output of every correction, so the customer's submission check matches it. Corrections recorded
  earlier stay `correction_not_identified`. Customers upgrade `twin_detector.py`, `twin_custody.py`
  and `canonical_fields.py` together. No label changes. Delivery record:
  `APPLY_correction_job_ids.md`.

## 2026-12-30

- **Customer-side checks closed against the operator and other customers.** Delivery record:
  `APPLY_customer_side_checks.md`. Customers upgrade `twin_detector.py` and `twin_custody.py`
  together; the request format is unchanged.
  - The custodian opens an envelope only as the replica and row the customer signed for. It used to
    open any envelope sent beside a valid signature, another customer's included.
  - No request can leave a replica's custodian log unreadable, and a log already in that state is
    served again.
  - `twin_detector.py` reports a withheld row whatever time the primary gives it, a row shipped
    under another job's id, and a break left by a row deleted before it shipped.
- **An approval that names no one is reported.** Contract approvals, supersessions, human
  selections, lens changes and the other rows whose writer always names someone are signed
  through that name. One added to the database with no name had no signature to miss, and
  verified. It is now `UNATTESTED` in `verify_chain`, the witness and `tools/verify_receipts.py`,
  from the first `attestation_policy` row on. Delivery record: `APPLY_always_named_kinds.md`.
- **Ledger, worker and twin hardening. System version 1.1.0 to 1.2.0.** Read "Before you upgrade"
  in the delivery record first: some start-ups that used to succeed now stop with an error.
  - Upgrade every copy of the checking tools (the customer's twin detector too) before the worker:
    older copies report the two new row kinds as altered.
  - The ledger checks its append-only triggers and its runtime account at every start.
  - The writer compares the head anchor with the chain at every start and before every seal, and
    stops when they disagree. `scripts/accept_and_reseal_anchor.py` is the recorded way on.
  - The worker signs every decision row under its own service name. After the `decision_attestation`
    row, a decision without a name or signature is `UNATTESTED`.
  - A regulatory finding is recorded once however often its job is delivered, and a decision a live
    lens blocks is recorded as a refusal.
  - The compose file keeps the Redis queue on disk.
  - `twin_detector.py` compares rows newer than the replica's newest (PENDING, then MISSING).
  - **Every cassette and lens label changes.** The code hash now covers the governor, its input
    fence, the harness, the issue count and the conservation boundary (fingerprint scope 2), and an
    unreadable covered file stops the binding. New labels: mortgage 1.0.4, ivr 2.0.11, banking
    2.0.8, Reg B lens 1.0.1. A cassette or lens of your own needs a new label too. GSA-815 has to
    check its cassette labels in the same release.
  - `COMPLIANCE.md` says what the governor is sent, and that it does not read the case.
  Delivery record: `APPLY_ledger_and_worker_hardening.md`.

- **Writing on after tampering no longer clears the alarm.** The head anchor was rewritten after
  every append without a look at the old one. After rows were removed or rewritten in the
  database, the next ordinary write sealed the damaged chain and `verify_chain` went from
  `TRUNCATED` back to ok. The writer now leaves an anchor alone when the chain no longer contains
  the head it sealed. This first came with a warning on stderr and let the writer go on; engine
  1.2.0, above, makes it stop instead. Delivery record:
  `docs/delivery-records/APPLY_head_anchor_not_replaced.md`.

## 2026-12-13

- **The repo front door is tidier.** The 36 `APPLY_*.md` delivery notes moved from the repo
  root to `docs/delivery-records/`, with an index there. They are pure renames: no note was
  edited, so history and blame follow each file. Earlier entries in this changelog and
  `COMPLIANCE.md` name notes by bare file name; every one of those notes is in the new
  folder. `README.md`, `docs/README.md` and `DEPLOYMENT.md` now point at the folder, and
  `CLAUDE.md` says new notes go there. Delivery record:
  `docs/delivery-records/APPLY_tidy_front_door.md`.
- **The customer's own key declaration, and probe checks production cannot skip (Gate 2, PR 2).**
  The customer can keep in its twin a declaration of every signing key it authorized for its
  replica and which it retired, signed with a declaration key it keeps offline
  (`scripts/record_key_declaration.py`). With `--declaration-key`, `twin_probe.py` holds every key
  the custodian registered to it: a key the customer never declared, or a retired key the
  custodian keeps active, is a finding. A probe run under `FORTRESS_ENV=production` or
  `--production` is not conformant unless the customer-side inputs were supplied, and every report
  names its profile and splits "cannot secretly change the record" (proven) from "cannot read"
  (trusted by design, detection only). Delivery record: `APPLY_customer_key_declaration.md`.

## 2026-12-12

- **A row deleted from the middle of the ledger is now pinned by a test.** Switching off the
  `prev_hash` link comparison in `verify_chain` left every test green, because each remaining
  row still hashes correctly on its own. `Tests/test_verify_chain_detects_missing_row.py`
  deletes a middle row and then the first row as the table owner and requires the report to
  name the row after the gap; with the comparison disabled, 3 of its 4 cases fail. No ledger
  code changed.
- **CI now builds the container.** A new `container` job in `.github/workflows/tests.yml`
  builds `sentinel_os/Dockerfile` and checks the baked production switch, the non-root user,
  that a bare run refuses to start without API keys, and that the ingress imports with a key
  set. `Tests/test_container_ci_job_present.py` fails if the job is removed. Delivery record:
  `APPLY_chain_link_test_and_container_build.md`.

## 2026-12-11

- **The container is connected to the production switch.** The Dockerfile set
  `ICEBERG_ENV=production`, which no code reads, so a bare `docker run` started the
  ingress with no API-key guard and printed a generated development key. It now sets
  `FORTRESS_ENV=production`, and `docker-compose.yml` states it for the ingress and the
  worker. Under that switch `PostgreSQLLedger` also refuses to start with
  `ICEBERG_LEDGER_CONSERVATION_DEV_OVERRIDE` or `ICEBERG_LEDGER_ATTESTATION_DEV_OVERRIDE`
  set, and the two checks ignore them. Outside production nothing changes. Delivery
  record: `APPLY_connect_production_switch.md`.
- **The README now starts with something a stranger can run.** A status line, a "Try
  it in five minutes" section (the fair lending demo on 10,000 synthetic mortgage rows,
  no database) and a "How this was built (AI assistance)" section sit above the
  Contents line. A test runs the section's commands and checks the printed results match
  the prose. `start_production.sh`, `smoke_test.sh` and `load_test_live.py`, which drive
  the IVR lane's service and compose file now in GSA-815, were moved to the Graveyard
  repository. Delivery record: `APPLY_outsider_ready_front_page.md`.

## 2026-10-29

- **A source root can now be vouched for by the observed events.** New
  `conservation/episode_guard.py`: `EpisodeRootGuard` is the kernel's `root_guard`. It is
  closed until `attest(episode, events)` rebuilds the Episode from the events with
  `assemble_episode` and finds it equal; then it says yes once, to the one root that
  Episode produces. `verify_governed_decision(episode, record, observed_events=None)`
  uses it when events are given, with no `allow_unguarded_roots`, and refuses an Episode
  its events do not support as `ROOT_NOT_ATTESTED`. `PostgreSQLLedger.append_decision`
  passes its `observed_events` through. Without events nothing independent can vouch for
  the Episode, so that path is unchanged and still uses the gateway's explicit
  `allow_unguarded_roots=True` default: that gap is named, not closed. The events come
  from the same caller as the Episode and their stamps are claims, so this catches an
  Episode that says more than its events support, not events that lie. No existing test
  was edited.
- **Conservation-kernel pin moved to the commit on the kernel's main.** `c4a121a`, the
  head of kernel PR #20, is off main now that the PR was squash-merged; `7b08c79` is the
  merged commit. The two trees are identical (empty diff), so no behaviour changes.
- **Conservation-kernel pin bumped** `25145aa` to the head of kernel PR #20,
  which makes an unguarded kernel an error. `ConservationGateway`'s default
  kernel (`conservation/transport/transport.py`) is built with
  `allow_unguarded_roots=True`: this repository registers source roots through
  `ingest_source` and has not yet decided what authorizes a root, so the flag
  records that rather than hiding it. The real fix is a root guard backed by a
  CNS decision. The bump also brings the kernel's rule that a root stated as
  FACT must cite evidence, not just a source; this repository registers only
  observation, assumption and inference roots, so that rule does not touch it.

- **The conservation boundary is now enforced at the ledger.** The check
  (`verify_governed_decision`) used to run only inside
  `governance_harness._write_decision`, so a caller that went straight to
  `PostgreSQLLedger.append_decision` got durable state with no verification.
  `append_decision` now takes `episode=`, verifies it before any row is
  written, and refuses a decision that arrives without one. A rejection, or a
  failure of the check itself, writes nothing. The harness passes its episode
  through. The only exception is the dev-only
  `ICEBERG_LEDGER_CONSERVATION_DEV_OVERRIDE` (permits a missing episode, never
  waives a supplied one, warns once on stderr). External callers that pass no
  episode now fail closed. Delivery record:
  `APPLY_ledger_conservation_boundary.md`.

## 2026-09-30

- **Verdict receipts (TACK Layer 5, Blueprint B).** Every governance
  decision the ledger writes is now a receipt an outside auditor can verify
  offline: bound to the CNS canonical digest of what it judged
  (`subject_digest`, via `cns.gate.subject_digest` from cns 1.4.0), signed
  over its content (`abv3`, beside the unchanged `abv2`), hash-chained as
  before, and anchored outside the database after every append
  (`ICEBERG_LEDGER_ANCHOR_PATH`). The gate identity rides inside the hashed
  output. A chain-native `attestation_policy` marker records when
  enforcement began; from it forward an unsigned accountable claim is
  `UNATTESTED`. Attestation is enforced by default; the ledger refuses to
  start without `ICEBERG_LEDGER_ATTESTATION_KEY`, and the one opt-out,
  `ICEBERG_LEDGER_ATTESTATION_DEV_OVERRIDE`, warns loudly. `shuffle_seed` is
  reserved for TACK Layer 1 with its derivation rule in place, so the ledger
  is not migrated twice. `tools/verify_receipts.py` prints exactly one of
  `VERIFIED`, `TAMPERED`, `TRANSPLANTED`, `SEED_FORGED`, `TRUNCATED`,
  `UNATTESTED` for an export; `scripts/export_ledger.py` writes the export.
  No migration required: every new field is present-when-truthy and a
  pre-change ledger export is checked in as a fixture that still verifies.
  System version 1.0.0 to 1.1.0. Delivery record: `APPLY_verdict_receipts.md`.

## 2026-09-24

- **Conservation-kernel pin bumped** `e377093` (0.1.0) → `25145aa` (0.3.0),
  the commit observe-perceive already pins, so the library's two consumers
  now share one kernel. Between them the kernel adds root admission (a root's
  references must exist, an authoritative or canonical claim needs an
  authorization for that proposition, a fact or observation must name a
  source), snapshot restore and signed snapshots, with three new error
  types (`RootAdmissionError`, `SnapshotIntegrityError`,
  `SnapshotAuthenticityError`). Why nothing here needs to change with it:
  the episode source root (`conservation/episode_source.py`) is an
  `OBSERVATION` that names its sources and claims no authority, so it is
  admissible; and `_write_decision` already refuses to persist on any
  exception from the boundary, so a refused root fails closed. 0.1.0 also
  lacked the registry check on authorization references; on 0.1.0,
  observe-perceive's boundary tests see two such cases approved and
  executed. Verified with CI's own setup (Redis, native Postgres with the
  iceberg role, `twin_ensure_services`) and the full suite: 967 passed,
  22 skipped on both SHAs, 0 of 989 outcomes different, all 9
  conservation boundary tests passing.

## 2026-09-03

- **`docs/pass3/` investor docs: post-snapshot corrections addendum.** The nine
  `SENTINEL_OS_0*_v3.md` documents are a frozen audit anchored at `68cadfb`
  (July 29, 2026) and are not being rewritten (~324 commit-anchored `FACT`
  lines). New `docs/pass3/POST_SNAPSHOT_CORRECTIONS_2026-09-03.md` reconciles
  only the forward-looking claims a present-day reader would take as current:
  the "~670 tests / 6 skipped" and "384–673 depending on branch" figures (now
  937 passed / 22 skipped, 959 collected, no branch-dependent subset); the
  security-scan framing ("17 medium + 1 high, `-ll`, Tests/ excluded" → whole
  tree, every severity, `bandit.yaml`); the CI gate set ("test/lint/security" →
  4 hard gates across 3 jobs); and the mortgage-cassette-"not in CI yet"
  contradiction the audit itself flagged (resolved: it runs, 37 tests). The
  shared banner on all 9 docs now points at the addendum. The ~324 baseline
  `FACT` lines are explicitly *not* re-verified. The addendum says so.

- **Conservation boundary: `authorized_by` deferral reframed as a deliberate
  boundary.** `conservation/CONFORMANCE.md` no longer lists "thread the keyed
  `authorized_by` attestation through as `authorization_refs`" as deferred
  work. It is not planned work: the kernel's `HUMAN_AUTHORIZED` asserts an
  authorization *event* (needs an `AuthorityReference`); the `authorized_by`
  attestation proves writer *integrity* (a key-holder wrote a string,
  unchanged since), a weaker, different claim, and mapping one onto the other
  would let key-holder integrity masquerade as a human sign-off. There is also
  no path that could exercise it: `verify_governed_decision` is reached only
  from `_write_decision`, which sets `authorized_by=None`. `judgment.py`'s
  docstring and `test_authorized_by_string_cannot_raise_kernel_authority`
  updated to state the invariant (judgment stays `MACHINE_ORIGINATED` /
  `PROPOSED` for every spoofed value; the test now asserts origin too).
- **Conservation-kernel pin bumped** `feaf6609` → `e377093` (current
  `Conservation_Kernel` main). The one commit between them adds a
  `.ghost_baseline.json` and touches no Python or packaging; verified by
  diff; the conservation boundary tests pass unchanged on the new SHA.
- **Cruft sweep.** Removed `sentinel_os/Deploy/` (5 k8s/argocd files DEPLOYMENT.md
  itself flagged as dead: wrong image/port, deployed `Engines/` workers that no
  longer exist); `DEPLOYMENT.md`'s Kubernetes section rewritten to match.
  `tools/wiring_verify/` (the static "code exists but nothing calls it"
  detector) had rotted since the IVR extraction. Its entry-point list and
  acceptance tests still expected `production_harness.py` /
  `api_server_resilient.py` / an `iceberg` compose service, all in GSA-815 now,
  and hardcoded a `~/sentinel_os` path; fixed to current reality (6 passed, was
  1 failed / 3 errors) and the src root is now derived from the tool's own
  location. Corrected stale `Deploy/grafana/` references in `MODEL_CARD.md` and
  `COMPLIANCE.md` (that export is GSA-815's).
- **Ledger operations runbook.** `DEPLOYMENT.md`'s thin "Database" section now
  covers backups (encrypt at rest, key custody separate from the DBA), a
  restore-and-verify drill, a ledger-integrity incident procedure, and a note
  on append-only growth. New `scripts/verify_ledger.py` (a CLI over
  `PostgreSQLLedger.verify_chain()`, the check an auditor runs) and
  `scripts/ledger_backup_verify.sh` (`pg_dump` → restore into a throwaway DB →
  `verify_ledger.py` → drop it); both tested against the live ledger. Also
  fixed two phantom references DEPLOYMENT.md already carried: a `verify_ledger`
  tool and a `/verify` endpoint, neither of which existed; `verify_ledger.py`
  now makes the first one real and the endpoint reference is dropped.
- **Real `SECURITY.md` + a secret-scanning gate.** `SECURITY.md` was still the
  GitHub template (placeholder version table, "tell people how to report..."
  boilerplate); it now carries a real disclosure path, states that `main` is
  the only supported line, and (the substantive part) points at
  `AUDIT_PLAYBOOK.md` and states the operator-trust boundary and the
  twin-not-yet-accepted caveat up front, so a security reviewer sees the honest
  claim without having to go looking. The root README got a matching Security section (the 2026-09-28 architectural rewrite later removed it). New `secrets` CI job runs `gitleaks` (pinned 8.30.1) over the
  working tree as a hard gate; `.gitleaks.toml` carries one justified allowlist
  entry (a fixed fake key in `api_server_v2`'s auth tests). This closes the gap
  #38 opened when it skipped bandit's B105/B106 name heuristic.
- **Dependency CVE audit in CI.** New `deps` job in `tests.yml` runs
  `pip-audit -r requirements.txt` (pinned `2.10.1`) as a hard gate, parallel to
  the suite. Clean today with one justified ignore: `PYSEC-2026-1845` (pytest
  7.4.0's predictable `/tmp/pytest-of-{user}` path: a local-user attack not
  reachable on ephemeral single-user CI; the fix is a pytest 7→9 major bump
  tracked separately). `conservation-kernel` auto-skips (git URL, not PyPI).
- **The GSA-815 boundary is now checked in CI.** `Tests/test_gsa815_contract.py`
  imports every kernel module GSA-815 consumes (the list in
  `GSA-815/DEPENDENCIES.md`, cross-checked against its actual import lines) and
  pins the signatures of the load-bearing call sites (`judge_episode`,
  `GovernanceDecider.safety_check`, `build_governance_call`,
  `PostgreSQLLedger.__init__`). GSA-815 has no CI of its own and is consumed
  purely off PYTHONPATH; before this, a kernel rename broke it silently. Also
  removed two unused pins from `requirements.txt` -- `httpx2==2.7.0` (all HTTP
  code uses `httpx`) and `python-dotenv==1.0.0` (nothing imports `dotenv`; also
  clears PYSEC-2026-2270) -- and corrected the stale `conservation-kernel`
  comment there (it still described the deleted `conservation/gateway.py`).
- **Loader for the 10k synthetic mortgage dataset.** `sentinel_os/run_mortgage_population.py`
  drives `sample_data/mortgage_cassette_synthetic_customers_v2.csv` (committed
  `212d666`, no loader until now) through the full governed path: per row,
  `judge` → governor consult → conservation boundary → hash-chained ledger,
  then `ledger.verify_chain()` over the whole run, then `classify_outcome()`
  over the matured resolutions. On the full 10k: 4,285 governed / 4,286 ledger
  entries / `verify_chain` ok, 0 violations. `sample_data/README.md` documents
  the dataset.
- **Widened the bandit security gate to the whole tree.** Was
  `bandit -r . -x ./Tests -ll` (Medium+ only, `Tests/` unscanned); now
  `bandit -r . -c bandit.yaml`: every file, every severity. The new
  `sentinel_os/bandit.yaml` holds the skip list: each entry was checked to have
  zero findings outside test code (B101 stays live for non-test code via
  `assert_used.skips`), with a one-line rationale. The four checks that still
  fire (B107 ×3, B406 ×1) are false positives / documented local-dev defaults,
  each with an inline `# nosec`. Also corrected two stale claims in
  `.github/workflows/tests.yml`'s own comments (the ruff "zero findings" note
  had been false across several PRs that merged through a red gate; the "17
  Medium bandit findings" count was 4).
- **Removed the pre-transport conservation gateway and cleared the ruff gate.**
  Now that the transport boundary is the governed path (see the entry below),
  the six pre-transport modules (`conservation/{gateway,artifact_factory,
  transformation_factory,artifact_store,types,receipt}.py`) and their two
  isolated test files are deleted; nothing imported them off the hot path.
  Their coverage map is in `conservation/CONFORMANCE.md`; the two DB tests in
  `test_conservation_gateway_security.py` were broken (queried
  `information_schema.triggers`, which omits `TRUNCATE` triggers, and swallowed
  the `AssertionError` as a skip). With them gone plus a sweep of `sage_k/` and
  two stray test imports, `ruff check .` (the CI gate) is at **zero** for the
  first time since it became a hard gate.
- **The conservation boundary is now kernel-conformant.** A governance decision
  is modelled as the transformation it is: `episode (observed record) ->
  judgment`, and verified as such. New `conservation/transport/` (an enforced
  `ConservationGateway`, vendored from `GEMS/transport/`), `episode_source.py`
  (`Episode` -> root source `Artifact`), `judgment.py` (the judgment as one
  rooted `DECISION`/`PROPOSED` proposition), and `boundary.py` (the fail-closed
  entry point). Replaces the pre-transport gateway, which submitted decisions
  as input-less transformations and so rejected every one; ~18 `@requires_pg`
  tests that fail-closed on that now pass. The pre-transport modules stay off
  the hot path pending a cleanup PR. See `conservation/CONFORMANCE.md`.
- **Removed the orphaned IVR/Iceberg simulator support island.** PR #30
  (2026-08-28) extracted the IVR application to GSA-815 but left the
  standalone simulator's `Domain/` `Sim/` `Engines/` `Latent/` `Model/`
  `Training/` `observe/` support tree behind, orphaned once
  `iceberg_complete_simulator.py` itself was gone. All of it (verified
  identical to, or older than, GSA-815's copies) and its three tests
  (`test_rl_learning`, `test_rl_governance_integration`, `test_graph_integrity`, the RL ones already in GSA-815), a dead manual runner
  (`test_all_suites.py`), a stale `structure.txt`, and the `Domain.*` import
  shim in `Tests/conftest.py` are removed. `cassettes/ivr_cassette.py` stays; it is the kernel's full-capability example and the negative fixture for
  the capability gate. Test collection 706 → 698.
- Docs: reframed `sentinel_os/README.md` (was "Iceberg: Self-Healing IVR
  Platform") to point at the root README as canonical; added
  point-in-time-snapshot banners to the five July-2026 architecture/status
  docs under `docs/`.
- **Pruned three orphans** (follow-up to the island removal):
  `governance/perceive_integration.py` (a Sentinel→PERCEIVE bridge that did
  not import (`governance_orchestrator` is in a sibling repo) and had zero
  importers); `otlp/sentinel-os-pipeline-core.py` + `otlp/telemetry-processor-complete.py`
  (single-line flattened pastes, not valid Python, non-importable filenames,
  ~106 of the repo's ruff findings); and `telemetry_pipeline.py` +
  `Tests/test_telemetry_pipeline.py` (an in-memory call-telemetry collector,
  Iceberg/telephony-shaped, orphaned here, moved to GSA-815, PR #5).
  Collection 698 → 694; ghost_buster baseline 401 → 395.
- **Conservation boundary: three prerequisites, still not conformant.**
  `conservation_kernel` added to `requirements.txt` (git-pin; not on PyPI);
  it was undeclared, so the two `test_conservation_*` files could not be
  collected and CI never ran the suite. `governance_harness` now passes
  `epistemic_status` as `.value`, not `str(enum)` (the Kernel rejected
  `"EpistemicStatus.ESTIMATED"`). `_map_authority_status` maps recognised
  channels to `PROPOSED`, not an unbacked `HUMAN_AUTHORIZED`/`CANONICAL` (the
  Kernel requires `authorization_refs` for those, which Sentinel does not
  carry down). The gateway is still not Kernel-conformant: it submits
  governed decisions as input-less transformations; `~6 @requires_pg` tests
  fail-close on the verifier. See `sentinel_os/conservation/CONFORMANCE.md`.

## 2026-08-28

- **Extracted the IVR/Iceberg application layer to GSA-815** (PR #30). The
  kernel is domain-blind: `episode`/`event_v1`, the Postgres hash-chained
  ledger + twin + `authorized_by` attestation, the cassette framework,
  `GovernanceHarness`, and the transmission-queue workers stay. The
  telephony harness, Twilio ingestion, Claude governor client,
  queue/staffing/Bayes layer, standalone simulator, and resilient API
  server (12 modules, 22 tests, the `k8s/` Deployment and
  `docker-compose-prod.yml`) moved out. `api_server_v2.py` stays as the
  governed ingress.
- **Persisted observed-event layer** (PR #29): the `EventV1` stream is
  durable and `reconstruct_decision` replays from it.

## 2026-08-27

- **Keyed HMAC attestation for the ledger `authorized_by` claim** (PR #28),
  with key rotation: previous/retired key sets, per-signature key
  fingerprint, `ICEBERG_LEDGER_ATTESTATION_KEY[_FILE]` and
  `..._KEYS_PREVIOUS`/`..._RETIRED` env vars, `ICEBERG_LEDGER_REQUIRE_ATTESTATION`
  enforcement mode.

## 2026-07-24

- **C2 dimension 4: statistical outcome-equity**: the fourth C2
  bias-identification dimension, unbuilt until now, is real: a
  COHORT-level four-fifths-rule disparate-impact checker
  (`regulatory_checks.check_statistical_outcome_equity`), a sealed
  channel for protected-characteristic data completely walled off from
  the live judgment path (`sealed_demographic_channel.py`: new table,
  new role, no grant to `ledger_reader`, ever), and a real BISG
  estimator (`bisg_estimator.py`) reproducing CFPB's own published
  methodology over live Census geocoding/ACS data plus the actual 2010
  Census surname list, never a fabricated estimate; any unreachable
  data source makes the whole estimate INDETERMINATE. `RegulationCheckProfile`
  gains `consent_model` (`opt_in_required` default, or
  `opt_out_permitted`). `CFPBRegBLens.c2_rollup()` can now genuinely
  reach `PASS`, not just `FLAG`/`INDETERMINATE`, when a caller supplies
  an already-computed dimension-4 result for a cohort. Automatic
  cohort assembly is not built this session.

## 2026-07-23

- **Cassette kernel/capability split**: the cassette contract is no
  longer IVR-shaped. A minimal domain-blind KERNEL (identity, typed
  parameter declarations, `judge(episode)` / `explain(episode)`) plus
  four opt-in CAPABILITY modules (`telephony_ingest`,
  `routing_topology`, `rl`, `self_healing`), each owning its own
  parameters and methods. A cassette declares a `CAPABILITIES`
  manifest; load-time validation checks kernel + the union of enabled
  capabilities, and **rejects any parameter owned by a disabled
  capability**: the anti-placeholder rule. Schema `2.0.0`; snapshots
  now record the manifest.
- **Episode ground-truth record** (`episode.py`): kernel-level record
  of requested vs. actual outcome with two enforced invariants: a
  reason is owed on ANY outcome mismatch (paid-but-reduced counts,
  not just formal denials), and the actor's self-report is always
  cross-checked against the observed record (twin posture), with
  divergences surfaced ahead of the cassette's own factors in every
  explanation. No judgment path admits an unvalidated episode.
- **Banking cassette is honest now**: declares
  routing + rl + self_healing only; the three flagged placeholder
  `twilio_*` thresholds are gone (validation would now refuse them),
  and its judgment moved to the kernel surface with arithmetic
  unchanged. Consequence: banking is refused by the telephony
  pipelines at the door (legible capability error at construction)
  instead of pretending Twilio-readiness it never had.
- **IVR is the reference implementation**: enables all four
  capabilities; kernel `judge` proven arithmetically identical to the
  legacy `score_outcome_quality` by an equivalence sweep. Version
  `2.0.0` (identity, not behavior: the code hash changed, and binding
  enforcement correctly refuses a changed hash under an old version).
- **Engines guard their doors**: `SentinelCore`, `CassetteHarness`,
  `IcebergProductionHarness` (construction and swap), and Twilio
  ingest each refuse a cassette missing the capabilities they read,
  at construction rather than mid-call.
- **Pre-existing defect fixed**: `serialize_cassette_for_ledger`
  duplicated the snapshot serialization and had silently drifted from
  `GovernanceParameters.snapshot()`; it now delegates to the single
  source of truth.
- Full suite: 307 passed (279 baseline + 28 new proof tests, including
  a kernel-only cassette with zero telephony surface that loads,
  validates, and judges: the shape a hiring cassette starts from).

## 2026-07-22

- **Phase 2 merged**; closed 6 of 7 Known Limitations: cassette
  version binding, code-hash coverage, structural injection defense,
  model identity per decision, decision supersession, authorizing
  identity. See `COMPLIANCE.md` and `PHASE2_MIGRATION_NOTES.md`.
- **ICEBERG_LEDGER_RUNTIME_USER made fail-closed**: the app no longer
  boots with a privileged database credential, even by accident. See
  `governance/README.md`.
- **docker-compose fixed end-to-end**: the runtime-user fix above
  would have broken `docker-compose up` (no fallback credential to
  silently use); fixed via self-provisioning instead of just patching
  the compose file. Also fixed a separate, pre-existing startup race
  (`iceberg-main` could start before Postgres was actually ready to
  accept connections).
- **CI corrected**: `tests.yml` previously only ran the `Tests/`
  subdirectory (27 of 37 test files) and had no Redis service at all.
  Now runs the full suite; `test_twin_live.py` is explicitly excluded
  (needs infrastructure: 3 OS identities, real TLS PKI between them,
  not yet reconstructed in CI) rather than silently skipped. Superseded: CI now runs the full repo with no exclusions, including the twin live suite (see `.github/workflows/tests.yml`).
- **Full stack verified live**: real Postgres ledger, real fail-closed
  credential behavior, a governed call correctly blocked with no
  governor configured, and an independently-verified 25-entry hash
  chain, all confirmed running end-to-end.
