# Delivery records

One note per piece of agent-run work, written under the standing rules in [`../../CLAUDE.md`](../../CLAUDE.md). Each note says
what a run changed on its date, why, what was tested, which pre-existing tests were edited (if any) and what was not verified.

How to read them:

- They are dated history, not current documentation. A later note can supersede an earlier one, and the later note says so.
  For what is true now, read the [`README`](../../README.md), [`COMPLIANCE.md`](../../sentinel_os/COMPLIANCE.md) and the
  [changelog](../changelog/README.md).
- Other documents name a note by its bare file name (for example `APPLY_verdict_receipts.md`). Every such note is in this folder.
- New notes go here, named `APPLY_<topic>.md`. Do not edit an old note to change its meaning; add a new one.

| Note | What it records |
|---|---|
| [`APPLY_action_custody.md`](APPLY_action_custody.md) | Custody of actions decided by an action gate (observe-perceive) |
| [`APPLY_always_named_kinds.md`](APPLY_always_named_kinds.md) | An approval or other always-named row that names no one is reported |
| [`APPLY_authorized_by_attestation.md`](APPLY_authorized_by_attestation.md) | Keyed attestation for `authorized_by` |
| [`APPLY_binding_precedent_counterparty.md`](APPLY_binding_precedent_counterparty.md) | Binding Precedent pools scoped to a counterparty |
| [`APPLY_binding_precedent_first_light.md`](APPLY_binding_precedent_first_light.md) | Binding Precedent first light, with the lens floor |
| [`APPLY_cassette_by_config.md`](APPLY_cassette_by_config.md) | Worker and API choose the cassette by configuration |
| [`APPLY_ci_skip_guard_and_bisg_step.md`](APPLY_ci_skip_guard_and_bisg_step.md) | CI fails on an unreviewed skip, runs the BISG tests, and drops sudo -E |
| [`APPLY_ci_speed.md`](APPLY_ci_speed.md) | The bar signer stops repeating finished work, and CI runs the suite once |
| [`APPLY_chain_link_test_and_container_build.md`](APPLY_chain_link_test_and_container_build.md) | Chain-link test and container build check |
| [`APPLY_changelog_entries.md`](APPLY_changelog_entries.md) | New changelog entries are one file each |
| [`APPLY_checkpoint_freshness.md`](APPLY_checkpoint_freshness.md) | Checkpoint freshness takes the earlier of the keeper's and the custodian's times |
| [`APPLY_cns_pin_docs.md`](APPLY_cns_pin_docs.md) | CNS pin in the documents matches requirements.txt |
| [`APPLY_cns_pin_v4_5_1.md`](APPLY_cns_pin_v4_5_1.md) | The CNS pin moves to v4.5.1 |
| [`APPLY_cns_pin_v5_0_0.md`](APPLY_cns_pin_v5_0_0.md) | The CNS pin moves to v5.0.0 |
| [`APPLY_compliance_reverification_2026_12_11.md`](APPLY_compliance_reverification_2026_12_11.md) | COMPLIANCE.md re-verified and its stamp moved (2026-12-11) |
| [`APPLY_compliance_revisions.md`](APPLY_compliance_revisions.md) | COMPLIANCE.md revision entries move to one file each, and the freshness gate reads them |
| [`APPLY_connect_production_switch.md`](APPLY_connect_production_switch.md) | Connect the container to the production switch |
| [`APPLY_conservation_evidence_guard.md`](APPLY_conservation_evidence_guard.md) | The conservation boundary on the current Conservation_Kernel |
| [`APPLY_correction_job_ids.md`](APPLY_correction_job_ids.md) | A correction seals the job id it was recorded for, so the customer can match it to a submission |
| [`APPLY_custodian_checkpoints.md`](APPLY_custodian_checkpoints.md) | Per-customer custodian log chains and checkpoints kept outside the custodian |
| [`APPLY_custodian_enrollment.md`](APPLY_custodian_enrollment.md) | Authenticated enrollment, key change and revocation at the custodian |
| [`APPLY_customer_key_declaration.md`](APPLY_customer_key_declaration.md) | The customer's own key declaration, probe checks production cannot skip, the two Gate 2 claims |
| [`APPLY_customer_side_checks.md`](APPLY_customer_side_checks.md) | The custodian opens only the row signed for, its log stays readable, and the detector reports withheld, relabelled and deleted rows |
| [`APPLY_dit_gate_ledger_note.md`](APPLY_dit_gate_ledger_note.md) | The DIT gate's docstring matches what the ledger seals |
| [`APPLY_enrollment_list_read.md`](APPLY_enrollment_list_read.md) | The custodian refuses a pipe or a directory at the enrollment list path |
| [`APPLY_episode_uniqueness.md`](APPLY_episode_uniqueness.md) | One decision per episode, enforced where the write happens |
| [`APPLY_export_ledger_password.md`](APPLY_export_ledger_password.md) | Export_ledger.py requires POSTGRES_PASSWORD |
| [`APPLY_fair_lending_test.md`](APPLY_fair_lending_test.md) | Standalone fair lending test |
| [`APPLY_gsa_chain_key.md`](APPLY_gsa_chain_key.md) | Keyed GSA chain (history sweep DR-G6-017) |
| [`APPLY_gsa_chain_key_env.md`](APPLY_gsa_chain_key_env.md) | GSA chain key from the environment (history sweep DR-G6-017 follow-up) |
| [`APPLY_head_anchor_not_replaced.md`](APPLY_head_anchor_not_replaced.md) | A write after tampering no longer replaces the head anchor |
| [`APPLY_history_sweep_round_3.md`](APPLY_history_sweep_round_3.md) | History sweep round 3 (sentinel_os) |
| [`APPLY_ledger_and_worker_hardening.md`](APPLY_ledger_and_worker_hardening.md) | Start-up checks on the locks and the anchor, signed decisions, fingerprint scope 2, and the twin's newer rows (engine 1.2.0) |
| [`APPLY_ledger_conservation_boundary.md`](APPLY_ledger_conservation_boundary.md) | The conservation boundary at the ledger |
| [`APPLY_connections.md`](APPLY_connections.md) | HERALD, UAI-2 and ZTS connected, opt-in: a denial the applicant can check |
| [`APPLY_link_people_settings.md`](APPLY_link_people_settings.md) | The database refuses a row out of place, what a person did is signed apart, and a misspelt safety setting stops the start |
| [`APPLY_signet_required.md`](APPLY_signet_required.md) | Production signs through SIGNET and no other way, and the compose file runs it |
| [`APPLY_multi_worker_breaker_test_race.md`](APPLY_multi_worker_breaker_test_race.md) | The multi-worker breaker test offers jobs until both workers have probed |
| [`APPLY_outcomes_and_blocking.md`](APPLY_outcomes_and_blocking.md) | Outcome results, proof of obligations, blocking prerequisites and linked corrections |
| [`APPLY_outsider_ready_front_page.md`](APPLY_outsider_ready_front_page.md) | Outsider-ready front page |
| [`APPLY_precedent_phase2_fixes.md`](APPLY_precedent_phase2_fixes.md) | Fixes from the independent check of Binding Precedent |
| [`APPLY_precedent_transparency.md`](APPLY_precedent_transparency.md) | Precedent Transparency, Stage 1 (report mode) |
| [`APPLY_precedent_watch_only.md`](APPLY_precedent_watch_only.md) | The mortgage precedent lens, wired watch-only with placeholder values |
| [`APPLY_refused_swap.md`](APPLY_refused_swap.md) | A refused cassette swap leaves the current cassette governing |
| [`APPLY_other_reason.md`](APPLY_other_reason.md) | A denial reason of "Other" with nothing after it is flagged |
| [`APPLY_sweep_login_and_reason_codes.md`](APPLY_sweep_login_and_reason_codes.md) | The cohort sweep without the owner login; a bare number or mashed keys as a denial reason |
| [`APPLY_register_operator_secret.md`](APPLY_register_operator_secret.md) | Operator secret on the twin register route |
| [`APPLY_registration_pinning.md`](APPLY_registration_pinning.md) | Operator-pinned customer key for replica registration |
| [`APPLY_remove_rl_capability.md`](APPLY_remove_rl_capability.md) | Move reinforcement learning out of the kernel (DR-G4-020) |
| [`APPLY_remove_telephony_pieces.md`](APPLY_remove_telephony_pieces.md) | Remove friction_core and recommendation_impact from the kernel |
| [`APPLY_retired_from_log.md`](APPLY_retired_from_log.md) | Revoked and replaced keys are restored from the custodian's signed log at startup |
| [`APPLY_security_refresh_2026_11_16.md`](APPLY_security_refresh_2026_11_16.md) | Default-password sweep and the forgeable audit log |
| [`APPLY_ship_token_anchor_cassette_labels.md`](APPLY_ship_token_anchor_cassette_labels.md) | Twin ship token name, production head anchor, kernel cassette labels |
| [`APPLY_signed_bindings.md`](APPLY_signed_bindings.md) | Every cassette binding is signed, and one the ledger did not write no longer claims a version label |
| [`APPLY_signed_evidence.md`](APPLY_signed_evidence.md) | Contract, deletion and disclosure records are signed over their content, the twin shipper can only read, and an event no decision lists is reported |
| [`APPLY_signet_connection.md`](APPLY_signet_connection.md) | Row signatures and the head anchor made by SIGNET, opt-in |
| [`APPLY_submission_job_ids.md`](APPLY_submission_job_ids.md) | The submission check matches the job ids the worker seals, names corrections apart, and one request cannot fill the custodian log |
| [`APPLY_trust_review.md`](APPLY_trust_review.md) | The trust review: no program acts on a row this ledger did not write, every checker agrees, and how to upgrade |
| [`APPLY_twin_read_token.md`](APPLY_twin_read_token.md) | Twin receiver read token (AC-13 follow-up) |
| [`APPLY_verdict_receipts.md`](APPLY_verdict_receipts.md) | Verdict receipts (TACK Layer 5, Blueprint B) |
| [`APPLY_why_explainer_and_hardcode_ratchet.md`](APPLY_why_explainer_and_hardcode_ratchet.md) | Self-heal reasons and a governance-hardcode ratchet |
| [`APPLY_witness_checks.md`](APPLY_witness_checks.md) | The customer's witness runs the replay and the floors |
| [`APPLY_writer_without_owner_login.md`](APPLY_writer_without_owner_login.md) | The writer no longer holds the database owner's login |
