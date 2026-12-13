# Delivery record: COMPLIANCE.md re-verified and its stamp moved (2026-12-11)

Branch: claude/circuit-validation-benchmark-8nelby, from `main` @ `321afa6`.

Source: the owner's decision of 2026-12-11 to re-verify the files `sentinel_os/COMPLIANCE.md` names and move its
stamp, rather than relax the doc-freshness gate. Without it, every sentinel_os push and pull request would fail
the gate from 2027-01-02T20:45:41Z, 29 days after the old stamp `2c2546b` (2026-12-04).

## Steps

1. Step 1: `sentinel_os/COMPLIANCE.md`. Every claim in the body (Status through Contact & Support) was re-read
   against the code of the files it names at `321afa6`. The notes on the Last Updated line are the record of earlier
   revisions; their present-tense facts were spot-checked (each of the 336 backticked names in the document was
   looked up in the tracked source: every function, route, flag, environment variable, record kind and version
   label still exists; the 46 that are not source text are commit ids, branch names, qualified names whose parts
   exist, the two intent fields corrected below, and the hypothetical `tcpa_compliance_cassette.py`). Claims the
   code no longer supports were corrected, listed below. The stamp moves from `main` @ `2c2546b` to `main` @
   `321afa6`, and the old stamp is kept on the line as the previous one.
2. Step 2: this delivery record.

## Claims corrected (step 1)

| Claim as it stood | What the code shows |
|---|---|
| Executive Summary: a governance system "for contact-center IVR platforms" | The kernel is domain-blind; the IVR lane moved to GSA-815 (commit 85acbc5, 2026-08-28). `governance_harness.py:202` refuses a telephony cassette; `sentinel_worker.py:172` defaults to mortgage. |
| Logged "with full context: policy version, intent inference, reasoning, confidence, risk assessment" | `governance_harness.py:514` builds the row: cassette version, parameter snapshot, `input_data` (episode id, issue count, trigger), reasoning, `output` (approved, episode digest), model identity. No intent, confidence or risk field. `AUDIT_PLAYBOOK.md:208` says the same. |
| `cassette_code_hash` "committed to the canonical hash" of each decision | The harness never sets it (`governance_harness.py:514`), so `governance/ledger_postgres.py:1862` writes none on governed-lane rows. The code hash reaches them through the `cassette_binding` entry (`governance_harness.py:260`). |
| `model_identity` is always the resolved model | `governance_decider.py:173` falls back to the configured name when a response names none; `governance_harness.py:367` records None on rows written below the trigger. |
| "Authorizing identity is now in every decision row" (e.g. `harness:production`), table row ✅ | The harness never sets `authorized_by` (`governance_harness.py:514`; `governance/ledger_postgres.py:1864` takes it from the record). The removed `production_harness.py` set `harness:production`. Write paths check only non-empty (`governance/ledger_postgres.py:134`). Now ⚠️. |
| "Every decision record includes `intent_reasoning` and `intent_confidence`" | Neither name appears in any non-test source file. |
| "Prometheus metrics track decision rate, approval rate, error rate, rejection rate"; "Continuous monitoring: Prometheus metrics"; "Prometheus dashboard"; incident reports via Prometheus | No metrics exporter or `prometheus_client` in the repo; `governance_harness.py:44` records the export as GSA-815's. `operational_resilience.py:234` only emits alert-rule YAML. Now ⚠️, pointing to `/health`, `/ready`, `/queue/stats` (`api_server_v2.py:668`, `:710`, `:726`) and the ledger. |
| "No protected attributes in decision: intent classification is a queue-based rule lookup" | The lookup exists only in the IVR and banking cassettes (`cassettes/ivr_cassette.py:196`, `cassettes/banking_cassette.py:145`) and nothing in the governed lane calls it. Narrowed to the lookup; decisions point to the Reg B lens. |
| Forensic reconstruction shows "caller journey, friction count, intent classification" | Not on the row (see the second row of this table). Now lists what the row holds; the episode is present as its SHA-256 digest (`governance_harness.py:90`). |
| "Every decision includes reasoning: `intent_reasoning` and governor `reasoning`" | Governor reasoning only; a below-trigger row carries `UNGOVERNED_REASONING` (`governance_harness.py:83`). |
| Justifications populated for IVR and banking only (mortgage "not re-checked"); "Three of the banking cassette's justifications explicitly self-flag as unreviewed placeholders" | All ten parameters across the three cassettes carry a justification; `approval_date` and `last_reviewed` are None for all ten (checked by loading each cassette through `cassette_schema.validate_cassette`). The banking placeholders are gone (`cassettes/banking_cassette.py:13`, removed in fdd9330). |
| Reg B lens inserted "whenever the harness has a ledger" | Unless `SENTINEL_REGULATORY_LENS` names another lens or `none` (`sentinel_worker.py:175`). |
| "Sentinel currently governs inbound IVR interactions" (TCPA) | The governed lane refuses the IVR cassette (`cassettes/ivr_cassette.py:32` declares telephony ingest; `governance_harness.py:202`). |
| Summary table: "Ledger schema stores every decision" | Governed decisions only; below-trigger episodes leave no row unless a lens records every decision (`governance_harness.py:358`). |
| "API key invalid: logged as error" | The decider returns a `transport_error:` not-approved decision (`governance_decider.py:207`) or "No API client configured" (`:141`); the decider has no logger, and the worker logs the job at info as completed and blocked (`sentinel_worker.py:849`). |
| "all compliance docs are in the repo root" | `COMPLIANCE.md`, `MODEL_CARD.md` and `AUDIT_PLAYBOOK.md` are in `sentinel_os/`; `SECURITY.md` is at the root. |

## Pre-existing tests edited

None. No test reads the corrected text; `tools/test_doc_freshness.py` tests the gate on its own fixtures.

## Not changed

- `tools/doc_freshness.py`, `canonical_fields.py` and the CI workflow (batch 12, the `sudo -E` change, is not
  part of this work). No code changed, so no ledger column or hashed field changed.
- `AUDIT_PLAYBOOK.md` Section 7.7 still queries Prometheus metrics (`sentinel_governance_decisions_total`) that
  nothing in this repo emits. It is outside this batch and is left for a separate change.
- Six commits the older notes name (`419642d`, `5e9a8a3`, `7157884`, `c4869bf`, `d15a874`, `dd4296d`) are not
  reachable from any branch or tag after a full fetch. The notes stay as records; the document now says so.
- `MODEL_CARD.md` and the `AUDIT_PLAYBOOK.md` queries stay "not independently re-verified", as the document says.

## Verification

- `python3 tools/doc_freshness.py` on the branch head: FRESH, exit 0. The claimed-file set is unchanged (57 files).
- Throwaway probe commits on a detached worktree, never pushed, then removed: an empty commit dated 28 days after
  the stamp's commit date (2027-01-07T22:11:16-05:00) gives FRESH; one dated 29 days after
  (2027-01-08T22:11:16-05:00) gives "STALE ... stamp 321afa6 is 29 days older than HEAD (limit 28)", exit 1; a
  commit touching `sentinel_os/loan_results.py` gives STALE for that file. The gate still works.
- With this stamp, the gate starts failing for any commit made from 2027-01-09T03:11:16Z (29 days after
  `321afa6`). The next re-verification is due before then.
- `pytest tools` (32 passed) and `sentinel_os/Tests/test_cns_pin_docs.py` (1 passed) before and after step 1. The
  full suite needs Postgres, Redis and root; it runs in CI on the pull request.
