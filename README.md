# sentinel_os

Domain-blind **custody runtime** with pluggable cassettes, Episode observation and provenance tracking, independent twin replication, and a Postgres-backed hash-chained ledger. Second product candidate after the governed action gate in [`observe-perceive`](https://github.com/wking53214/observe-perceive). **Needs Postgres, Redis and operator-supplied configuration to run; see `sentinel_os/DEPLOYMENT.md`.**

**Status, read this first:** a product candidate, not a shipped product. There is no production customer and no outside review yet: as of 2026-12-11 every commit is by William N. King or Claude. Section 4 lists what is proven and what is not.

## Try it in five minutes (no database needed)

This runs the standalone fair lending test on 10,000 synthetic mortgage decisions. It needs `git` and Python 3.12 or newer. After the install it needs no Postgres, Redis or network.

```bash
git clone https://github.com/wking53214/sentinel_os.git && cd sentinel_os
python3 -m venv .venv && . .venv/bin/activate
pip install -r sentinel_os/requirements.txt
cd sentinel_os
python3 fair_lending_test.py ../sample_data/mortgage_cassette_synthetic_customers_v2.csv --out-prefix demo_report
python3 fair_lending_test.py --verify demo_report.json
```

What you should see: the test finishes in under a second and prints `overall: flag`, with `approval_rate_by_group: not_evaluated`, `approval_rate_by_geography: flag` and `denial_reason_specificity: pass`. It writes `demo_report.json` and `demo_report.md` in the folder you are in. The second command prints `unsigned_intact: digest matches; the report was never signed` and exits with code 2, which means "intact but never signed" (0 means signed and verified). Running the first command a second time refuses to overwrite the files; pick another `--out-prefix`. (EXECUTED 2026-12-11 at `f007632`, from a fresh clone on Python 3.13: the install took 21 seconds and the run under 1 second. The install fetches three pinned sibling repos from GitHub, listed in section 7.)

What this does and does not show:

- The data is synthetic, so the flags describe made-up loans, not real lending.
- `not_evaluated` means the file has no applicant race or ethnicity column. The report says so and says what would close it, instead of passing silently.
- The report is unsigned unless you set `SENTINEL_REPORT_SIGNING_KEY`. An unsigned digest only catches accidental change.
- This demo does not touch the ledger, the twin or the HTTP service. Those need the services in section 8.

Found something wrong or confusing? Open an issue or start a discussion on this repository. Criticism is the point of publishing this.

## How this was built (AI assistance)

This repository is built with heavy AI assistance, and you should weigh it that way. As of 2026-12-11, 531 of 829 commits (64%) carry a Claude (Anthropic) author, co-author or session line, and Claude Code carried out many of the numbered work steps recorded in the delivery notes in [`docs/delivery-records/`](docs/delivery-records/). William N. King sets the direction and decides what merges. Because of that, nothing here counts as true because a document says so: status claims carry an EXECUTED or INSPECTED stamp with a date and a commit, `CLAUDE.md` holds the standing rules every agent run must follow, and CI runs the tests, ruff and bandit as hard gates. Read the stamps, and run the tests yourself where you can.

**Contents:** [Try it](#try-it-in-five-minutes-no-database-needed) | [How this was built](#how-this-was-built-ai-assistance) | [1. Where this fits](#1-where-this-fits-in-tack) | [Role, authority and trust](#role-authority-and-trust-summary) | [2. Scope](#2-full-system-scope--architectural-depth) | [3. Non-goals](#3-what-it-does-not-do--non-goals) | [4. Status and gaps](#4-brutally-honest-current-status--gaps) | [5. Invariants](#5-core-invariants--guarantees) | [6. Inputs and outputs](#6-inputs-outputs--type-contracts) | [7. Dependencies](#7-dependencies-and-pins) | [8. Quick start](#8-quick-start-and-required-services) | [9. Hashed, signed, neither](#9-what-is-hashed-signed-and-neither) | [10. Keys and rotation](#10-key-handling-and-rotation) | [11. Interfaces](#11-interfaces-http-routes-command-lines-environment-variables) | [12. Document map](#12-document-map)

New to the vocabulary (cassette, twin, ζ, δ, TACK and so on)? See [`docs/GLOSSARY_v1.md`](docs/GLOSSARY_v1.md).

## 1. Where this fits in ≡TACK

≡TACK (written equivTACK where the symbol cannot be used) is the whole family of separate repositories (the company's entire library), each doing one governance job. This one does **custody**: it observes what a decision system did, judges the outcome afterward against rules fixed beforehand, and keeps a tamper-evident record that a party outside the system can check. It does not make or carry out the business decision. In ≡TACK's layer vocabulary it supplies Layer 5, verdict receipts (see [`STACK.md`](STACK.md), this repo's one-page role statement).

**What it receives and hands on.** It receives an episode and its events from the caller (GSA-815 for IVR), plus a verdict from Conservation_Kernel. It hands on ledger rows, encrypted twin copies and receipts that an outside party can check offline.

The orchestrator path, in the order the sibling repos describe it:

```text
Admission → Observe/Keys → Locks → PERCEIVE → Decision → Conservation
    → Execution (a caller-supplied callable; GSA-815 for IVR)
    → CUSTODY (this repo): Episode + EventV1 + OutcomeV1 + Postgres ledger + twin
```

That is an order, not an import chain. The orchestrator path is [`observe-perceive`](https://github.com/wking53214/observe-perceive), which never imports this repo. This repo is also not one of the five repositories of the evidence spine (the chain HERALD → TIE → Conservation_Kernel → Governance_Gateway → CCC), and the CNS run over that chain does not cover it. It meets that chain at one point: it calls Conservation_Kernel on governed decisions (the exceptions are in the Conservation_Kernel row below).

| Repo | Its role in ≡TACK | Relationship to this repo |
|---|---|---|
| [`observe-perceive`](https://github.com/wking53214/observe-perceive) | Hub of the governed action stack; the orchestrator path and the first product | Never imports this repo. It can hand each settled decision to this repo's ingress, one way and over HTTP (`custody_handoff.py` there, the `governed_action` rule pack here; off unless someone runs it). See [`docs/action_custody_v1.md`](docs/action_custody_v1.md). |
| [`interconnected_alpha`](https://github.com/wking53214/interconnected_alpha) → [`zeta`](https://github.com/wking53214/interconnected_zeta) → [`beta`](https://github.com/wking53214/interconnected_beta) → [`delta`](https://github.com/wking53214/interconnected_delta) | Four small repos extracted from the orchestrator path (observe-perceive): Keys, Locks, Decision, Custody | δ is the in-process cousin of this repo. It reimplements outcome obligations and the four-fifths screen without Postgres or a twin, and consumes β's `Decision`. It does not import this repo. |
| [`Conservation_Kernel`](https://github.com/wking53214/Conservation_Kernel) `@cc42d3f` | Repo 3 of 5 in the evidence spine; checks that a transformation did not silently change protected distinctions | Hard dependency. A decision written by `PostgreSQLLedger.append_decision` with its episode goes through it, and is not written unless it returns ACCEPTED. Two exceptions (INSPECTED 2026-12-10 at `f7e81e9`, `sentinel_os/governance/ledger_postgres.py`): with `ICEBERG_LEDGER_CONSERVATION_DEV_OVERRIDE` set, a decision that arrives without its episode is written with no conservation check, and the older `PostgreSQLLedger.append` path never calls it. |
| [`CNS`](https://github.com/wking53214/CNS) `@v5.0.0` | Shared contracts that the repos plug into | Dependency: `cns.gate` (the types behind verdict receipts) and `cns.graph` (graph types used by `sage_k`). |
| [`DIT`](https://github.com/wking53214/DIT) `@d4761d4` | Output-integrity gate for generated text | Dependency: `epistemic/dit_gate.py` evaluates the governor's free-text reasoning. |
| [`HERALD`](https://github.com/wking53214/HERALD), [`UAI-2`](https://github.com/wking53214/UAI-2), [`ZTS`](https://github.com/wking53214/ZTS), [`Enforcer`](https://github.com/wking53214/Enforcer) | Evidence reader, AI connection, release gate, grant checker | Optional dependencies, pinned by commit in `sentinel_os/requirements-connections.txt` and off until configured. See [`docs/CONNECTIONS.md`](docs/CONNECTIONS.md). |
| [`GSA-815`](https://github.com/wking53214/GSA-815) | IVR execution and learning application | Consumes this kernel and vendors it as the submodule `vendor/sentinel_os`. The IVR code was extracted out so this kernel stays domain-blind. On 2026-12-10 the submodule pointed at `c9e75c3`, an ancestor of this repo's main `f7e81e9` and 205 commits (merges included) behind it; check the current pin with `gh api repos/wking53214/GSA-815/contents/vendor`. |
| [`STACK-Kernel`](https://github.com/wking53214/STACK-Kernel) | Reference implementation of the ≡TACK governance kernel (Rust and C++) | Its CI job `crosscheck` checks out this repo at `413a194` and runs `tools/verify_receipts.py` beside its Rust verifier on the same inputs (`.github/workflows/ci.yml`, read 2026-12-10 at `f61de4e`). A change to the verifier's output can fail that job once its pin moves. |

### CNS connection

- **This repo's side:** `sentinel_os/governance/ledger_postgres.py` and `sentinel_os/twin_custody.py` import `cns.gate`. This is required: the ledger does not load without it. `sentinel_os/sage_k/graph_extractor.py` imports `cns.graph`, which is not on the custody path.
- **CNS's side:** CNS's connection list (`contracts/cns-links.json`) carries this repo as **two-way**: `to_cns` is `sentinel_os/twin_custody.py` and `from_cns` is `cns_composition/consumers.py`, which pins the exact names this repo imports. The list names one of the six importing files.
- **Built, tested, used:** built (the imports exist); tested (`sentinel_os/Tests/test_verdict_receipts.py`, `sentinel_os/Tests/test_dependency_provenance.py` and the full suite); used on the decision path: `PostgreSQLLedger.append_decision` records the gate identity through `cns.gate`. The older `PostgreSQLLedger.append(action_type, node, ...)` path does not go through `cns.gate` (INSPECTED 2026-11-15), so not every ledger write does.
- **Checked** 2026-12-31 against the pinned CNS v5.0.0 (see `sentinel_os/requirements.txt`), at this repo's `6e8251d`: v5.0.0 provides every name this repo's non-test code imports (`cns_composition.consumers.missing`), and CNS's list of those names matches this source (`drift`). Between v4.5.1 and v5.0.0 the `cns` package changed only its version string. This is a check of names; behaviour is covered by the full suite, which CI runs with the pinned release. The full suite, including `sentinel_os/Tests/test_dependency_provenance.py`, passed in run 48559091753 at `f7e81e9` (2026-12-10) with the pin of that day, v4.4.0.

## Role, authority and trust (summary)

- **Owns:** custody. It records decisions and outcomes in a hash-chained Postgres ledger, keeps an independent twin copy (shipped to a receiver the customer runs; the twin services are not in `sentinel_os/docker-compose.yml`), and attests rows with an HMAC. It has no authority over the decision itself.
- **Does not own:** the orchestrator path, admission, authorization of any person, or enforcement. It does not verify who a human is.
- **Evidence only, not enforcement:** hashing and an HMAC show a row was not altered after writing. They are integrity checks, not authentication of a person and not authorization. Logging is not complete auditability. The worker signs every decision row under its own service name (`sentinel_worker:<domain>`: a program, not a person who signed off), and from the `decision_attestation` row on, a decision without one is reported `UNATTESTED`. These rows carry no HMAC, only the unkeyed hash chain: `observed_event` rows, cassette bindings made before the `binding_attestation` row (from it on each is signed, and one that is not is `UNATTESTED`), contract and disclosure rows that named no one before the `evidence_attestation` row (the same), the attestation marker, notes of a refused duplicate, any claim-optional row whose writer names no one, and rows written through the older `append` path. EXECUTED 2026-11-16 on a throwaway database with no anchor and no twin: the restricted role could not change a row, but the owner credential switched off the append-only trigger, rewrote such a row and recomputed the chain, and `verify_chain` reported no violation.
- **In production, no key in the writer.** With `FORTRESS_ENV=production`, which the Docker image sets, a ledger that writes starts only when it signs through SIGNET, a separate program that holds the key pair (section 10). `docker-compose.yml` runs it. Everything below about a shared key is about development, and about ledgers signed before. The worker there also waits until a person has required that every case is signed by the system it comes from.
- **Outside production, one symmetric key.** Row attestation uses one service-level HMAC key (`ICEBERG_LEDGER_ATTESTATION_KEY`). Anyone who holds it can forge any row's attestation. Verifying needs the same key that can forge. For rotation, verification also accepts keys listed in `ICEBERG_LEDGER_ATTESTATION_KEYS_PREVIOUS` and `ICEBERG_LEDGER_ATTESTATION_KEYS_RETIRED`, but new rows are signed under the one current key.
- **The writer holds the anchor and a way to ask for a signature, not a key and not the database owner's login.** In `sentinel_os/docker-compose.yml` the writer service is given the restricted runtime password, SIGNET's socket and registry, and the anchor path. The owner login goes only to the database and to `ledger-bootstrap`, a one-off setup command a person runs. From inside the running worker container, with everything it holds, attempts to change or delete a row, switch the triggers off, or raise its own rights all failed (EXECUTED 2026-12-31, `sentinel_os/scripts/check_compose_boundary.sh`, also run in CI). So a compromised writer cannot alter rows in the database. It can still add false ones, have them signed, and re-seal the anchor; each signature is in SIGNET's own log, which it cannot touch. Whoever holds the owner login, or runs the database's host, is not held back. The anchor and the twin detect; they do not prevent. The anchor catches a rewrite made by someone who has only the database: with the anchor configured, the same owner rewrite was reported as `TRUNCATED` (EXECUTED 2026-11-16). The writer makes the same comparison at every start and before every new seal, so its next ordinary row does not seal over the rewrite: it stops. Until 2026-12-30 that row replaced the anchor and cleared the report (`sentinel_os/Tests/test_anchor_guard.py`). Rows added by a program without the anchor path are not covered until the writer next seals. It does not catch an attacker who has both the owner login and the writer's secrets: after the anchor was re-sealed with that key, `verify_chain` reported no violation (EXECUTED 2026-11-16). For that case the customer-held twin is the only detection layer, and only for rows that reached it before the tampering. The design for what is still to move out of the writer is in [`docs/architecture/OUTSTANDING_SEPARATE_SIGNER_v1.md`](docs/architecture/OUTSTANDING_SEPARATE_SIGNER_v1.md); section 14 there says what SIGNET covers of it.
- **Failure behavior:** the ledger refuses to start without a non-owner runtime role. Cassette load and the conservation boundary fail closed, and row attestation is enforced by default, with two developer-only exceptions: `ICEBERG_LEDGER_CONSERVATION_DEV_OVERRIDE` lets a decision without its episode be written with no conservation check (`sentinel_os/conftest.py` sets it for the test suite), and `ICEBERG_LEDGER_ATTESTATION_DEV_OVERRIDE` lets rows be written unsigned. Each prints a warning on stderr outside production. Under `FORTRESS_ENV=production` the ledger refuses to start with either set and the two checks ignore them (EXECUTED 2026-12-11, `sentinel_os/Tests/test_production_refuses_dev_overrides.py`). The Docker image sets `FORTRESS_ENV=production` and `docker-compose.yml` states it for the ingress and the worker, so a bare `docker run` of the image refuses to start without `ICEBERG_API_KEYS` (EXECUTED 2026-12-11, `sentinel_os/Tests/test_production_switch_wired.py`). DIT in `record` mode (the default) does not change decisions, and an unavailable DIT evaluation does not block. The HTTP ingress (`api_server_v2.py`) attaches API-key auth and rate limiting only when `ICEBERG_API_KEYS` is set. With it unset and `ICEBERG_REQUIRE_API_KEYS` not true, the module starts with no guard on the submit, job and queue-stats routes (EXECUTED 2026-11-16), unless `FORTRESS_ENV` is `production`, in which case it refuses to start (EXECUTED 2026-12-04, `sentinel_os/Tests/test_api_key_production_refusal.py`). `docker-compose.yml` sets `ICEBERG_REQUIRE_API_KEYS` to true and refuses to start without keys (INSPECTED).

## 2. Full System Scope & Architectural Depth

Thesis: decouple governance from the systems being governed so both can evolve while remaining verifiably connected.

### Kernel surfaces (`sentinel_os/`)

| Surface | Job |
|---|---|
| `episode.py` | Episode as a structured observation and provenance record (not ground truth) |
| `event_v1.py` | Stamped events |
| `outcome_v1.py` | OPEN → RESOLVED/ABANDONED obligations (source of δ.obligation) |
| `canonical_fields.py` | Recomputable hash surface. **Do not encrypt this.** Crypto-shredding, if added, must wrap payload bytes *beside* the canonical digest, never mutate the field set mid-chain. |
| `cassette_loader.py` / `cassette_interface.py` / `cassette_schema.py` | Fail-closed load of domain packs |
| `cassettes/` | `ivr_cassette`, `banking_cassette`, `mortgage_cassette`, `governed_action_cassette` (actions handed over by an action gate; see [`docs/action_custody_v1.md`](docs/action_custody_v1.md)). The kernel's `GovernanceHarness` deliberately refuses a cassette that declares telephony, so IVR does not run through it |
| `regulatory_cassettes/cfpb_reg_b.py`, `regulatory_deck.py` | Regulatory overlay (CFPB Reg B) and the deck lenses are inserted into |
| `regulatory_cassettes/binding_precedent.py`, `equal_footing.py`, `tools/verify_precedent.py` | Binding Precedent: a lens that holds each decision to earlier decisions under a declared factor list, a signed per-person statement, and an offline replay that prints `CONSISTENT` or `INCONSISTENT`. Off by default. `sentinel_worker.py` wires it in only when `SENTINEL_PRECEDENT_RULEBOOK` and `SENTINEL_PRECEDENT_ROSTER` are both set |
| `regulatory_cassettes/stated_figures.py`, `regulatory_cassettes/case_facts_review.py`, `letter_release.py` | Opt-in connections to HERALD, UAI-2 and ZTS: figures in a denial reason held to the applicant's file, an AI reviewer shown only the fields you list, and a letter that leaves only as written with a grant for that text. All off by default. See [`docs/CONNECTIONS.md`](docs/CONNECTIONS.md) |
| `governance/lens_floor.py`, `governance/floor_policy.py` | Lens floor: a decision that lost its lens with no recorded removal is reported by `verify_chain`, and is a violation after a recorded `floor_policy` row |
| `contract_cassettes/`, `contract_attestation.py` | Contract compliance attestation: each counterparty can check that their own data-use contract is honored |
| `obligation_sweep.py`, `human_review_ledger.py` | Cohort assembly for the fairness screens (a deployer must schedule it); recording of a human's concur, override or escalate |
| `governance/authorized_by_attestation.py`, `tools/verify_receipts.py` | HMAC attestation on each ledger row that names who or what wrote it (every decision the worker writes does), and an offline verifier that prints one of `VERIFIED`, `TAMPERED`, `TRANSPLANTED`, `SEED_FORGED`, `TRUNCATED`, `UNATTESTED` |
| `governance/ledger_postgres.py` | Durable ledger |
| `governance_harness.py` | `_write_decision` → `conservation/boundary.py` → Conservation Kernel; fail-close on non-acceptance |
| `conservation/` | Boundary, episode source, judgment, and the transport gateway the boundary submits through |
| `epistemic/dit_gate.py` | Evaluates free-text governor reasoning for evidentiary quality (DIT git pin). Default mode `record` logs findings without changing the decision. `terminal` and `strict` modes can refuse qualifying reasoning. An unavailable evaluation does not block. Mode is set by `SENTINEL_EPISTEMIC_MODE`. |
| `regulatory_checks.py` | Four-fifths and related screens (source of δ.fairness) |
| `bisg_estimator.py` | Proxy race/ethnicity estimates: **proxy, not ground truth**. Research mode only: `obligation_sweep.py` builds the live Census geocoder only when `SENTINEL_BISG_RESEARCH_MODE=true` and refuses one otherwise, and the BISG test files say IP/privacy attorney review is pending. Its tests skip unless that variable is set, so CI runs them in their own step with it set: the 16 in `Tests/test_bisg_estimator.py` run; the 6 in `Tests/test_bisg_estimator_live.py` also need `CENSUS_API_KEY` and the live Census services, which CI does not have, so they still skip (before this, CI ran none of the 22) |
| `twin_*` / sealed demographic channel | Independent replica + crypto envelopes (`cryptography`: ECIES, Ed25519/X25519, AES-GCM, HKDF) |
| `queue_schema.py` + `lua/*.lua` | Redis claim/ack/reap (not ζ lock consensus) |
| `sage_k/` | Experiment, not on the custody path: a seeded simulation kernel (Fortress), a hash-chain adapter and a call-graph extractor. The drift and harness code was retired |
| `api_server_v2.py` | HTTP ingress: API-key auth, rate limiting, backpressure, and the human-selection endpoint |

Cassette contract: domain packs declare capabilities; unknown/unevaluated cassette state fail-closes the loader. Judgment (`Cassette.judge`) is **after-the-fact** quality, distinct from the α-ζ-β decision path.

### Conservation seam

A governed decision written with its episode is submitted to [`Conservation_Kernel`](https://github.com/wking53214/Conservation_Kernel) `@cc42d3f`. Ledger write does not proceed on any status other than ACCEPTED (REJECTED, REQUIRES_AUTHORIZATION, or REQUIRES_VERIFICATION). The exceptions (the conservation dev override and the older `append` path) are in section 1.

## 3. What It Does NOT Do / Non-Goals

- Not an AI model, agent framework, prompt manager, or guardrail library.
- Not a replacement for legal interpretation or a single regulation implementation.
- Not the observe-perceive orchestrator (never imported by it).
- Does not verify who a human is or issue authority to anyone. `authorized_by` is attested with a service-level key: it shows the string was written by a key holder and has not been altered, not that the named person authorized anything.
- Does not implement Raft for ζ locks.
- Does not crypto-shred GDPR-style while preserving canonical_fields (twin encryption ≠ shredding).

## 4. Brutally Honest Current Status & Gaps

**Test status (measured 2026-11-10 on `main` @ `8a8cd30`, run as root with PostgreSQL 16 and Redis running locally, using the CI command `python -m pytest . ../tools` from `sentinel_os/`):** 1181 passed, 0 failed, 22 skipped. **Latest CI result, as of 2026-12-10:** workflow `Tests`, job `test` (run 48559091753, `main` @ `f7e81e9`, step "Run test suite", `python -m pytest . ../tools`): 2137 passed, 22 skipped (all BISG research-mode tests), 0 failed, and all three jobs of the run (`deps`, `secrets`, `test`) green; that job ran against a native PostgreSQL 18 and a Redis 7 service container (read from the job log). The 2026-11-10 figures above were not re-run here. **CI was red on `main` until the fix in PR #124 (merged 2026-11-11):** three tests in `test_issue_read_tokens.py` assumed a table that a fresh database does not have (found 2026-11-10). An earlier run the same day had 12 failures in `test_twin_live.py` (a twin service never reported healthy). Two later full runs and the file alone passed, so that failure did not reproduce and its cause is unknown. Treat `test_twin_live.py` as environment-sensitive: it starts services under three OS accounts and needs `sudo scripts/twin_ensure_services.sh`. Without Postgres and Redis, many more tests fail or skip. CI (`.github/workflows/tests.yml`) is the executable spec; these numbers are a snapshot and will go stale.

| Gap | Detail |
|---|---|
| Root package metadata | Kernel `requirements.txt` exists under `sentinel_os/` (the package directory). Repo root does not install as a product. |
| Required services | Postgres, Redis. Twin and live paths need `cryptography`, keys. |
| `CNS` pin | `cns @ git+…/CNS.git@v5.0.0` (release tag). Public as of 2026-10-10: a clean install resolves it with no token. The ledger imports `cns.gate` and sage_k imports `cns.graph`. |
| DIT pin | `dit @ git+…/DIT.git@d4761d4` (DIT 13.2.1, on DIT main), which stops control, private-use, unassigned, variation-selector and blank characters and the line and paragraph separators from hiding words from the gates. DIT's README lists what still gets through. The earlier pin, `68f88a0`, covered five of the nine blanks and not the separators. DIT's own README names a different commit for this repo; trust `sentinel_os/requirements.txt`. |
| Anthropic | Governor path. The model is sent the cassette version, the domain, the issue count and the quality tier; it does not read the case. `httpx<0.28` pin required for anthropic 0.116.0. |
| Conservation root attestation | Event-based root attestation applies only when `observed_events` are supplied. Without them, the boundary accepts an explicitly unguarded source root (`allow_unguarded_roots=True` default). Supplied events are caller claims, not independent proof of external reality. |
| No Cassette SDK | Cassettes are in-tree modules, not a versioned SDK. |
| OTLP | Optional if `OTEL_EXPORTER_OTLP_ENDPOINT` set; not a product telemetry plane. |
| Open TODO markers | None in the code (checked 2026-11-10). |
| Commercial | Intended as a commercial product, as part of ≡TACK (owner statement, 2026-11-30), aimed at regulated industries. **Least evidenced**: this repo documents no production customer. |
| Vendored copy | GSA-815 vendors this kernel as a submodule at `vendor/sentinel_os`. Edit this repo, not the copy. |
| Service-level keys | Attestation keys belong to the service, not to a person. A leaked key forges every signature made under it, and nothing identifies which key holder wrote a row. In production a ledger signs through SIGNET instead, a separate program that holds the keys, and a leaked key there has an id that every row it signed carries (section 10). |
| Human review | A human's concur, override or escalate can be recorded through the API. There is no review screen, and the automated decision path never calls it. |
| Twin trust | The twin protects only rows that reached the replica before any tampering. Registering a replica needs an operator secret, an operator-pinned customer key and a customer signature; see `SECURITY.md`. |

### Multi-host simulation, 2026-12-06: what was run, what it showed, what it could not

**Label: EXECUTED once, in a single sandbox session on 2026-12-06, on `main` @ `5a42b13` (the twin sync fix, #169, merged).** This is a simulation of separate machines on one computer. It is not real hardware, not the real internet, and not independent validation: the same project wrote the code and the tests. The test files themselves were scratch files and are **not in this repository**, so none of the results below can be re-run from it.

**How the "other machine" was built.** The customer's twin receiver and its own Postgres server ran in a separate Linux network namespace joined to the Sentinel side by a virtual cable. From the Sentinel side the customer's loopback and database were unreachable; the only way in was the cable, which could be cut and restored. Clocks were shifted with `faketime`. An earlier version of the clock test shifted only the customer's application and not its database, so it did not prove what it claimed; it was corrected before the results below.

| Condition | Result |
|---|---|
| Clean replication to the separate host | 5 rows shipped, 5 matched, 5 deep verified, verdict CLEAN. |
| Cable cut before shipping, then restored | 6 deliveries waited in the queue, 0 dead; all arrived after the cable returned, CLEAN. |
| Customer database clock 2 hours ahead; customer application clock 2 days behind, 3 days ahead, 400 days behind | CLEAN each time. Verification does not depend on the two sides agreeing on the time. |
| Tampering in the customer's own store | A flipped byte in a stored envelope was reported as `envelope_unopenable`; an edited hash as `clear_hash_mismatch`. Neither was reported as loss. |
| Slow, lossy network (150 ms delay, 100 ms jitter, throttled, 25% of connections dropped on arrival, 20% cut mid-request) | 8 of 8 delivered, no duplicates, 0 dead, CLEAN. This exposed the worker crash fixed in #169. |
| Encrypted connection with a test certificate authority | A client that trusts a different authority refuses the server. Plain http to the encrypted port gets nothing. A worker trusting the wrong authority delivers nothing and keeps its 3 jobs queued, 0 dead. |
| Wrong credentials at the twin receiver | A wrong ship token, read token and registration token were each refused with 401. |
| Front door with API keys required, called from the other host | No key: 401. Wrong key: 403, and 40 further wrong guesses were all 403 with no slowdown seen. The health route stays open. A good key passed the gate; that request failed as malformed (422) because the test body was deliberately incomplete, so **no decision was recorded through the keyed door in this test**. |
| Failover to a streaming standby on the other host, primary killed and standby promoted | 15 entries before, 15 after promotion, `verify_chain` OK; new decisions recorded on the promoted database verified (18 entries). |
| Failover to a standby that was **behind** (18 rows against the primary's 24) | With the primary's head anchor: `TRUNCATED`, 6 rows missing from the tail. **Without the anchor: `verify_chain OK`, and the loss goes unnoticed.** |

**What it changed in the code.** #169 (merged): the twin sync worker now retries any network transport error instead of crashing on a connection reset, failed write, pool timeout or proxy error. #170 (open when this was written): `verify_ledger.py` can audit a read-only server such as a hot standby, and the twin receiver compares the ship token in constant time. #171 (open when this was written): a deployment guide section on failing over to a lagging standby. On the branch of #170 (`main` plus three commits) the two CI test directories together (`sentinel_os/` and `tools/`) gave 1768 passed, 22 skipped, 0 failed, with `ruff==0.15.22` and `bandit==1.9.4` clean. The first CI run on #169 failed because the compliance document had not been re-read; that was fixed in the same pull request.

**What this does not show, and could not be shown here:**

- **Real hardware and the real internet.** Delay and loss came from a software proxy, because the kernel's network emulation was not available in the sandbox. It approximates a bad network; it is not one.
- **Clock speed drift.** Only fixed clock offsets were tested. Making a clock run fast or slow did not take effect in this setup.
- **A real certificate authority**, certificate expiry, or long-lived connections.
- **Long runs.** Each scenario lasted seconds to minutes, not days.
- **Several customers at once.** One replica at a time.
- **A ledger that spans machines.** Sentinel has no such feature of its own. The failover tests used Postgres streaming replication and then checked that the ledger verifies on the copy; that shows the ledger survives Postgres failover, not that Sentinel replicates itself.
- **Synchronous replication**, which would prevent the lagging-standby loss rather than detect it. Not tested.
- **The head anchor on a real second machine.** It was a file on the same computer; the point that it must survive the loss of the primary host is a requirement stated in `DEPLOYMENT.md`, not something proven by this run.
- **One unexplained CI result.** In one CI job on #169 an informational test run showed `Tests/test_equal_footing.py::test_statement_carries_bands_and_counts_never_raw_figures` failing, while the same test passed in the other full run of that job. It was not investigated here and may be a flaky test.

## 5. Core Invariants & Guarantees

- Fail-closed cassette load and conservation boundary.
- Recomputation over trust: `canonical_fields` hashed; stored strings not believed.
- Actor self-report is not ground truth for judgment (BISG is estimated; sealed demographics are not mixed into judgment plaintext).
- Policy/approval from other layers ≠ this kernel minting authorization.
- Twin is an independent replica, not a shared-memory echo (when infra is actually up).
- A decision that declares no obligation owes none, and an unreadable declaration raises instead of being skipped.

## 6. Inputs, Outputs & Type Contracts

**In:** an `Episode` (what was asked, what independent observation saw, what the acting system claims, and the timeline), `EventV1` events, and a cassette that supplies the domain rules. **Out:** ledger rows whose `current_hash` chains from the previous row, outcome obligations (`OutcomeV1`) that stay open until resolved, twin copies for the customer's own store, and receipts that `tools/verify_receipts.py` checks offline. Canonical field lists in `canonical_fields.py` are the hash surface. Do not add encrypted blobs *into* those fields.

## 7. Dependencies and Pins

Pins and relationships are in sections 1 and 4. ICEBURG and ICEBERG are lineage names and are not imported (`ICEBERG_*` environment variable names are fossils). New domains belong here as cassette modules, not as forks of the kernel.

Apache-2.0, copyright William N. King. The documents are indexed in [`docs/README.md`](docs/README.md), which separates current documents from the dated `docs/pass3/` briefs. Those briefs describe the code as it was in July to September 2026 and are not a description of what runs today.

Status: product candidate, not a shipped product. Last checked 2026-11-19 at commit `55aa6b7` (reviewed 2026-11-15 at `cf4bbc1`); the repository has moved on since (177 commits to `2cfa47a` on 2026-12-09) and that check was not repeated. On 2026-12-10 at `f7e81e9` the statements about the conservation override, BISG, GSA-815, STACK-Kernel, CNS and CI were re-checked against the code and CI; the rest were not. The six commits since removed the last fallbacks to the database password `iceberg` and stopped tracking `fortress_audit.log`, a signed log anyone could forge; no statement in this README changed as a result (INSPECTED). License: Apache-2.0 (`LICENSE`). Test results above are from 2026-11-10 (the newest CI result is stated in section 4 under "Test status": 2137 passed, 22 skipped as of 2026-12-10, CI job `test`); they were not re-run on 2026-11-15. EXECUTED 2026-11-19 at `55aa6b7` with CI's command, as root, with PostgreSQL 16 and Redis started locally: 1218 passed, 0 failed, 22 skipped. Maintainer: William N. King.

## 8. Quick start and required services

Not clone-and-run: the full suite and the ledger need **PostgreSQL** (a role and database named `iceberg` for the tests; CI installs the runner's default `postgresql` package, which was PostgreSQL 18 in CI job `test` as of 2026-12-10 (read from the job log); the repo's reports record runs on 15 and 16; no older version is tested, and no CI job pins 15 or 16), **Redis 7+** (the `redis-server` binary on `PATH`; as of 2026-12-10 CI job `test` used a `redis:7` service container plus the apt `redis-server` binary, 8.0.5) and `openssl` (a local certificate for the TLS tests). CI uses Python 3.12. The authoritative setup is `.github/workflows/tests.yml`; [`CONTRIBUTING.md`](CONTRIBUTING.md) copies it in prose, and every environment variable is in [`sentinel_os/DEPLOYMENT.md`](sentinel_os/DEPLOYMENT.md).

A check that needs no service (EXECUTED 2027-01-01 at `571ca36`, Python 3.13, in a fresh virtual environment):

```bash
python3 -m venv .venv && . .venv/bin/activate
pip install -r sentinel_os/requirements.txt pytest
pip install --no-deps -r sentinel_os/requirements-connections.txt
cd sentinel_os
python3 -m pytest Tests/test_dependency_provenance.py Tests/test_api_key_production_refusal.py \
    Tests/test_conservation_boundary.py Tests/test_cns_pin_docs.py -q    # 28 passed
```

The whole suite, the way CI runs it, is `python3 -m pytest . ../tools` from `sentinel_os/` with the services running. It was not run for this section. As of 2026-12-10, CI job `test` ran it: 2137 passed, 22 skipped (see section 4). The 23 passed on the four-file command above were re-run on 2026-12-10 for this change, with no Postgres or Redis; `python -m pytest ../tools` also passed (32 passed) there. The CI command does not collect the root `Tests/` directory (`Tests/test_backpressure.py`), so CI does not run that file.

## 9. What is hashed, signed, and neither

For a decision row written by `PostgreSQLLedger.append_decision` (read in `sentinel_os/governance/ledger_postgres.py` and `sentinel_os/canonical_fields.py`, 2026-12-09). Every other record kind hashes its own list of fields, and its remaining columns are for display only: [`docs/ledger_format_v1.md`](docs/ledger_format_v1.md) lists them all, with everything needed to write an independent checker.

Only a row that carries an `authorized_by` claim is signed, and only when a signing key is configured (see section 10). The decision rows `sentinel_worker.py` writes carry its service name, so each is signed over its whole content; a harness built without `service_identity` (a test, a demo) writes them unnamed and unsigned.

| Part of the row | In `current_hash` | Covered by the HMAC | Notes |
|---|---|---|---|
| `record_kind`, `action_type`, `node`, `cassette_version`, `input_data`, `policy_parameters`, `reasoning` (column `reason`), `output` (column `decision_output`), `previous_value`, `applied_value`, `parameter_changed`, `previous_hash` | Yes | Yes, through a digest of the hashed content (signature form `abv3`) | The fixed core of the hash. |
| The optional fields in `OPTIONAL_HASHED_FIELDS` (`cassette_hash`, `cassette_code_hash`, `model_identity`, `authorized_by`, `supersedes_hash`, `outcome_obligation`, `replaces_hash`, `ai_cost`, `shadow_run_hash`, `decision_hash`, `authorized_by_sig`, `subject_digest`, `shuffle_seed`) | Yes, only when present and truthy | `authorized_by` directly, the rest through the content digest; `authorized_by_sig` is the tag itself | A row written before a field existed hashes to the same bytes as before. |
| `cassette_snapshot` (the raw body) | No; only its digest `cassette_hash` is | No | Editing the body leaves the chain valid. The twin cross-checks it against its own copy (`test_twin_snapshot_forgery.py`). |
| `id`, `timestamp`, `call_sid`, `supersedes_id`, `data` | No, except `parameter_changed`, which is read from `data` | No | `timestamp` is stated as never hashed in the ledger code. `supersedes_id` is the row number; the hashed link is `supersedes_hash`. |

Rows written by the older `PostgreSQLLedger.append(action_type, node, ...)` path hash `action_type`, `node`, `previous_value`, `applied_value`, `reason`, `data` and `previous_hash`, and carry no HMAC.

The repository rule is that no new unhashed ledger column is added: new hashed data goes into the `output` mapping or into `OPTIONAL_HASHED_FIELDS`, as one present-when-truthy line (see `CLAUDE.md`).

## 10. Key handling and rotation

The full runbook is in [`sentinel_os/DEPLOYMENT.md`](sentinel_os/DEPLOYMENT.md) ("Key rotation"); the code's own account is the header of `sentinel_os/governance/authorized_by_attestation.py`. In short (read in both, 2026-12-09):

- **Or no key at all: signing through SIGNET.** With `ICEBERG_LEDGER_SIGNET_SOCKET` and its companions set, the writer asks [`SIGNET`](https://github.com/wking53214/SIGNET), a separate program under its own account, for every row signature (`abv4`, Ed25519) and every anchor seal. The writer then refuses to start if a shared signing key is set beside it. A checker needs only SIGNET's signed registry and a root public key, neither of which can sign. Every signature is also a line in SIGNET's own log: `tools/signed_digests.py` and `signet match-log` compare that log with the ledger, and that comparison finds history rewritten, signed again and sealed again by somebody who holds both the database and the writer, which `verify_chain` alone reports as `ok` (EXECUTED 2026-12-31). Off by default outside production; with `FORTRESS_ENV=production` a ledger that writes starts no other way. Once a ledger has switched it does not switch back: a later row signed with the shared key is `UNATTESTED`. Limits and steps: [`sentinel_os/DEPLOYMENT.md`](sentinel_os/DEPLOYMENT.md), "Signing through SIGNET". The rest of this list is about the shared key.
- **One current key signs.** New rows are signed under `ICEBERG_LEDGER_ATTESTATION_KEY` (or its `_KEY_FILE` form, which is re-read on every call, so rewriting the file rotates the key with no restart). With no key the ledger refuses to start, unless the developer-only `ICEBERG_LEDGER_ATTESTATION_DEV_OVERRIDE` is set. There is no default key in the code (`attestation_key()` returns nothing when none is configured).
- **Old keys stay listed.** `ICEBERG_LEDGER_ATTESTATION_KEYS_PREVIOUS` holds keys no longer signing but still trusted, so older rows verify as `ok`. `ICEBERG_LEDGER_ATTESTATION_KEYS_RETIRED` holds keys the operator distrusts: a row under one reports `retired_key`, a violation under enforcement. A row signed by a key in neither list reports `unknown_key`, a violation in every configuration.
- **Order matters.** Add the old key to `..._PREVIOUS` and let that reach every instance before the new key becomes current, or the whole earlier history reports `unknown_key` until it is restored.
- **A key id is a label.** Each signature names its key by a truncated fingerprint (16 hex characters of a hash of the key). The fingerprint identifies which key signed; it does not authenticate anything and gives no use of the key.
- **Keys are service-level.** Anyone holding a key can forge any signature made under it, and a row does not say which holder wrote it. Use a distinct key per environment.
- **Check the form you query for.** Decision rows are now signed in the `abv3` form (`abv3.<keyfp>.<digest>`). The example query in the DEPLOYMENT.md rotation runbook, step 4, matches `abv%`, which covers both `abv3` (every named row written now) and `abv2` (most other record kinds, as versions before January 2027 wrote them); a query that matches only `abv2.%` would not count new rows.

## 11. Interfaces: HTTP routes, command lines, environment variables

**HTTP ingress** (`sentinel_os/api_server_v2.py`, read 2026-12-09). Run from `sentinel_os/` with `python3 api_server_v2.py`. It listens on `INGRESS_HOST` (default `0.0.0.0`) and `INGRESS_PORT` (default `8000`), with `INGRESS_WORKERS` (default 1), and serves TLS when both `SSL_CERTFILE` and `SSL_KEYFILE` are set. A worker, `sentinel_worker.py`, takes jobs from the Redis queue and writes the ledger.

| Route | Method | Guard | What it does |
|---|---|---|---|
| `/submit-call` | POST | ingress guards | Queues a Twilio-style call record; returns 202 with a `job_id` (the call `sid`; a retry of the same `sid` is not queued twice). |
| `/submit-decision` (also `/submit-mortgage-decision`) | POST | ingress guards | Queues a decision payload for the worker's configured cassette; returns 202. |
| `/job/{job_id}` | GET | ingress guards | Status of a queued job. |
| `/queue/stats` | GET | ingress guards | Queue depth per state. |
| `/governance/decisions/{decision_id}` | GET | API key | The stored decision record, for a reviewer. |
| `/governance/decisions/{decision_id}/human-selection` | POST | API key | Records a human's concur, override or escalate against the stored decision hash. |
| `/health`, `/ready` | GET | none | Liveness, and readiness of the queue. |

"Ingress guards" means API-key authentication, attached only when `ICEBERG_API_KEYS` is set or `ICEBERG_REQUIRE_API_KEYS` is true (see "Failure behavior" in section 1 for what happens when it is not).

**Command lines** (each has `--help` or a header comment): `sentinel_os/scripts/bootstrap_ledger.py` (set the database up, as its owner, once), `sentinel_os/scripts/verify_ledger.py` (run the ledger's own integrity check), `sentinel_os/scripts/export_ledger.py` (export rows for offline checks), `sentinel_os/scripts/ledger_backup_verify.sh` (back up, restore and verify), `sentinel_os/scripts/record_floor_policy.py` and `record_reviewer_revocation.py` (append a policy or revocation row), `tools/verify_receipts.py` and `tools/verify_precedent.py` (offline verification, no database), `tools/compare_action_log.py` (was an action gate's own log changed after it was handed over), `tools/signed_digests.py` (the list `signet match-log` compares with SIGNET's log), `tools/doc_freshness.py` (CI check on `COMPLIANCE.md`), and `tools/wiring_verify/` (see its README).

**Environment variables**: the reference is [`sentinel_os/DEPLOYMENT.md`](sentinel_os/DEPLOYMENT.md). The ingress also reads `TRANSMISSION_REDIS_URL` and `TRANSMISSION_NAMESPACE` (named in the header of `api_server_v2.py`).

## 12. Document map

[`docs/README.md`](docs/README.md) is the full index and separates current documents from dated ones. The ones to start with:

| Question | Read |
|---|---|
| What are cassette, twin, ζ, δ? | [`docs/GLOSSARY_v1.md`](docs/GLOSSARY_v1.md) |
| What is this repo's one-page role in ≡TACK? | [`STACK.md`](STACK.md) |
| How do I configure and deploy it? | [`sentinel_os/DEPLOYMENT.md`](sentinel_os/DEPLOYMENT.md) |
| What does it claim for regulators? | [`sentinel_os/COMPLIANCE.md`](sentinel_os/COMPLIANCE.md) |
| How does an auditor check the ledger? | [`sentinel_os/AUDIT_PLAYBOOK.md`](sentinel_os/AUDIT_PLAYBOOK.md) |
| How do I set up and run the tests? | [`CONTRIBUTING.md`](CONTRIBUTING.md), [`TROUBLESHOOTING.md`](TROUBLESHOOTING.md) |
| How do I report a vulnerability, and what does it not defend against? | [`SECURITY.md`](SECURITY.md) |
| What is outstanding and not built? | [`docs/architecture/OUTSTANDING_SEPARATE_SIGNER_v1.md`](docs/architecture/OUTSTANDING_SEPARATE_SIGNER_v1.md) |
