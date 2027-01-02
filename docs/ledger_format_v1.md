# The ledger's format, for somebody writing their own checker

Everything needed to check an exported ledger without running any of this repository's code. Written on January 1, 2027, after
an examiner who had only the documents could rebuild 14 of 69 rows. The tables below are from that examiner's own checker,
which now agrees with this repository's on every row; `Tests/test_ledger_format.py` holds the code to them.

**What a clean result means.** These bytes were signed by a holder of the key, in this order. It does not mean that a record is
true, when it was written, or that the person named in it was there. With a shared key, whoever can check can also forge.
Section 7 lists what no signature covers.

## 1. The files

- **Export** (`scripts/export_ledger.py`): a JSON object with `format` = `sentinel_os.ledger_export.v1` and `rows`, a list of
  objects, one key for each column. Put them in order of `id`. Refuse an object that names a key twice.
- **Anchor**: section 5. Get it some other way than the export.
- **Keys**: the shared keys, one per line, or SIGNET's registry and, from elsewhere, its root public key.

## 2. Two ways to write JSON

Both sort keys by code point, write every character outside ASCII as `\uXXXX` in lower case (a pair for one above `FFFF`), and
write numbers as Python does: a whole number in digits, any other as the shortest text that reads back as the same number, with an
exponent at `1e16` and above and below `0.0001` (`1e-05`). `1.0` and `1` are different.

- **Spaced**: `", "` between items and `": "` after a key. Used for row hashes.
- **Compact**: `","` and `":"`. Used for everything that is signed.

Below, `0x00` is one zero byte, and hashes and HMACs are SHA-256 in lower-case hex.

## 3. A row's hash

`current_hash` = hash of the spaced JSON of one object, built like this. `previous_hash` is the `current_hash` of the row before,
or the word `genesis` for the first.

1. For a kind in the table: `record_kind`, `previous_hash`, and each key listed. `a = b` says that key `a` holds what is stored
   in `b`. `data.x` is key `x` of column `data`; a missing one is `null`. A key that is missing from the row is still written.
2. Add each optional column that is filled: `cassette_hash`, `cassette_code_hash`, `model_identity`, `authorized_by`, `supersedes_hash`, `outcome_obligation`, `replaces_hash`, `ai_cost`, `shadow_run_hash`, `decision_hash`, `authorized_by_sig`, `subject_digest`, `shuffle_seed`. Filled means not `null`, `""`, `0`, `false`, `{}` or `[]`. Kinds marked
   "none" take no optional column.
3. Any other kind, `legacy` included: `action_type`, `node`, `previous_value`, `applied_value`, `reason`, `data` and `previous_hash`. No `record_kind`, no optional column.

An optional column that is filled and was not used by the rule above is a fault.

| Kind | Keys | Optional columns |
|---|---|---|
| `governance_decision` | `action_type`, `applied_value`, `cassette_version`, `input_data`, `node`, `output = decision_output`, `parameter_changed = data.parameter_changed`, `policy_parameters`, `previous_value`, `reasoning = reason` | all |
| `cassette_binding` | `cassette_version` | all |
| `regulatory_cassette_inserted` | `cassette_version`, `mode = data.mode`, `regulation = data.regulation` | all |
| `regulatory_cassette_removed` | `cassette_version`, `mode = data.mode`, `regulation = data.regulation` | all |
| `regulatory_disclosure` | `action = data.action`, `cassette_version`, `check = data.check`, `finding = decision_output`, `regulation = data.regulation`, `subject = data.subject` | all |
| `outcome_harm_event` | `cassette_version`, `discovered_at = data.discovered_at`, `finding = decision_output`, `harm_kind = data.harm_kind`, `harmed_decision = data.harmed_decision`, `subject = data.subject` | all |
| `contract_ingest` | `cassette_version`, `counterparty = data.counterparty`, `data_scope = data.data_scope`, `ingest_id = data.ingest_id`, `received_at = data.received_at` | all |
| `contract_egress` | `approval_reference = data.approval_reference`, `cassette_version`, `counterparty = data.counterparty`, `data_scope = data.data_scope`, `decision = data.decision`, `finding = decision_output`, `occurred_at = data.occurred_at`, `purpose = data.purpose`, `recipient = data.recipient`, `recipient_class = data.recipient_class` | all |
| `contract_approval` | `approval_id = data.approval_id`, `cassette_version`, `counterparty = data.counterparty`, `expires_at = data.expires_at`, `granted_at = data.granted_at`, `recipient = data.recipient`, `recipient_class = data.recipient_class`, `revoked_at = data.revoked_at`, `scope = data.scope`, `state = data.state` | all |
| `contract_deletion` | `cassette_version`, `counterparty = data.counterparty`, `deleted_at = data.deleted_at`, `ingest_id = data.ingest_id`, `method = data.method`, `scope = data.scope`, `stamp = data.stamp` | all |
| `floor_policy` | `cassette_version`, `floor = data.floor`, `level = data.level`, `set_at = data.set_at` | all |
| `reviewer_revocation` | `cassette_version`, `lens_identity = data.lens_identity`, `reviewer = data.reviewer`, `revoked_at = data.revoked_at` | all |
| `bar_commitment` | `bar_counterparty = data.bar_counterparty`, `cassette_version`, `entry = data.entry`, `seq = data.seq` | all |
| `bar_notice` | `bar_counterparty = data.bar_counterparty`, `cassette_version`, `entry = data.entry`, `seq = data.seq` | all |
| `bar_roster` | `bar_counterparty = data.bar_counterparty`, `cassette_version`, `entry = data.entry`, `seq = data.seq` | all |
| `custodian_checkpoint` | `cassette_version`, `checkpoint = data.checkpoint`, `custodian_chain = data.custodian_chain` | all |
| `anchor_reseal` | `cassette_version`, `entries_found = data.entries_found`, `found = data.found`, `old_anchor_sha256 = data.old_anchor_sha256`, `old_entries = data.old_entries`, `old_head = data.old_head`, `resealed_at = data.resealed_at`, `why = data.why` | all |
| `decision_attestation` | `cassette_version`, `required_from = data.required_from` | all |
| `binding_attestation` | `cassette_version`, `required_from = data.required_from` | all |
| `evidence_attestation` | `cassette_version`, `required_from = data.required_from` | all |
| `decision_supersession` | `authority = authorized_by`, `cassette_version`, `corrected_output = decision_output`, `reason`, `supersedes_id` | all |
| `recommendation_shadow_run` | `cassette_version`, `inputs = input_data`, `recommendation = decision_output`, `recommendation_kind = data.recommendation_kind`, `subject = data.subject` | all |
| `recommendation_shadow_score` | `actual = input_data`, `score = decision_output` | all |
| `human_selection` | `cassette_version`, `human_selection = data.human_selection`, `rationale = data.rationale`, `recommendation_shown = decision_output` | all |
| `observed_event` | `detail = input_data.detail`, `domain = input_data.domain`, `episode_id = input_data.episode_id`, `event_id = input_data.event_id`, `fields = input_data.fields`, `kind = input_data.kind`, `method = input_data.method`, `observed_at = input_data.observed_at`, `occurred_at = input_data.occurred_at`, `provenance = input_data.provenance`, `reducer_version = input_data.reducer_version`, `schema_version = input_data.schema_version`, `source = input_data.source` | none |
| `attestation_policy` | `enforced_at = data.enforced_at`, `key_fingerprint = data.key_fingerprint`, `reason` | none |

For a `governance_decision`, `parameter_changed` is `true` or `false`, never `null`.

## 4. A row's signature

`authorized_by_sig`, on a row that names somebody in `authorized_by`.

- **Content hash**: as in section 3, with `authorized_by_sig` left out of the object.
- **Name message**: the compact JSON of `authorized_by`, `previous_hash`, `record_kind`.
- **Content message**: the same with `content_prehash`, the content hash.

| Form | What it is |
|---|---|
| `abv4.<key id>.<signature>` | Ed25519 by SIGNET over the label of the row's purpose, then the content message. 86 characters of base64url without padding |
| `abv3.<fingerprint>.<hex>` | HMAC over `sentinel_os.authorized_by.v3`, `0x00`, the content message |
| `abv2.<fingerprint>.<hex>` | HMAC over `sentinel_os.authorized_by.v1`, `0x00`, the name message. **Covers the name and the place, not the content.** Written by versions before January 2027 |
| 64 hex digits alone | As `abv2`, with no key named |

**The row's purpose** is `sentinel-ledger-person` for `human_selection`, `decision_supersession`, `reviewer_revocation`,
`floor_policy`, `contract_approval`, `anchor_reseal` and `regulatory_cassette_removed` when the registry lists a purpose, under
any name, whose label is `sentinel-ledger-person/1 <ledger name>` and a newline. Otherwise it is `sentinel-ledger-row`, whose label is
`sentinel-ledger-row/1 <ledger name>` and a newline; the ledger's name comes from there. A signature by a key of the other purpose is worthless, wherever in the ledger it stands.

A shared key's **fingerprint** is the first 16 hex digits of the hash of `sentinel_os.authorized_by.keyid.v1`, `0x00`, the key.

**SIGNET's registry** is an object with `registry` and `signature`. The signature is hex; decoded, it is a key id, `:`, and 64 bytes
of Ed25519 by the root key over `signet-registry/1`, a newline, and the compact JSON of `registry`. That object holds `keys`, a list
(`key_id`, `public_key`, `purpose`, `status`: `current`, `verify-only` or `revoked`) and `purposes`, an object by name, each with its
`label`. `public_key` is 64 hex digits. A `verify-only` key was replaced: it signs no more, and what it signed while it was in use counts.

**A revoked key.** Nothing it signed counts, unless `purposes` has one named `sentinel-cut.<key id>` whose label is exactly
`sentinel-key-held-until/1 <key id> <row> <64 hex>` and a newline, with no leading zero in the number. Then a row with an `id` up
to `<row>` counts as if the key were `verify-only`, and the chain must hold a row with that `id` and that `current_hash`. Where
it holds another one there, or passes that `id` without it, history was written again. A whole chain that ends before it was cut.

**Markers.** A row of these kinds says from where on a rule holds. Use the first one of each.

| From the first | Every later |
|---|---|
| `attestation_policy` | row that names somebody is signed, and every row of a kind that needs a name has one: `anchor_reseal`, `bar_commitment`, `bar_notice`, `bar_roster`, `binding_attestation`, `contract_approval`, `custodian_checkpoint`, `decision_attestation`, `decision_supersession`, `evidence_attestation`, `floor_policy`, `human_selection`, `regulatory_cassette_inserted`, `regulatory_cassette_removed`, `reviewer_revocation` |
| `decision_attestation` | `governance_decision` is named and signed |
| `binding_attestation` | `cassette_binding` is named and signed |
| `evidence_attestation` | `contract_ingest`, `contract_egress`, `contract_approval`, `contract_deletion`, `regulatory_disclosure` is signed by content (`abv3`, `abv4`) |
| row signed `abv4` | signature is `abv4` too |
| row signed by a newer SIGNET key | signature by the one of the same purpose that it replaced is worthless. Newest is the one the registry calls `current`, wherever its first row is. Of two others, the one whose first row comes later |

## 5. The anchor

It says how many rows there were and what the last one's `current_hash` was. Row number `entries`, counted from 1, must have
`current_hash` = `head`, and there must be at least that many rows. Rows after it are held by the chain alone.

- `v` = 1: `hmac` is an HMAC over `sentinel_os.head_anchor.v1`, `0x00`, the compact JSON of `head`, `entries`, `sealed_at`,
  `key_fingerprint`, and `name` if there is one. Nothing else in the file is covered. Worthless once the row it names, or an
  earlier one, is signed `abv4`.
- `v` = 2: `signature` is `<key id>.<signature>`, by SIGNET, over the label of the purpose `sentinel-ledger-head`, then the
  compact JSON of every other key in the file.

## 6. A decision and what it was about

`subject_digest` is the hash of `input_data` (an empty object if there is none) written like this, in UTF-8:

| Value | Text |
|---|---|
| null; true, false | `n:`; `b:1`, `b:0` |
| whole number; other number | `i:<digits>:`; `f:<as in section 2>:`, with `-0.0` as `0.0` |
| text | `s:<number of characters>:<text>` |
| list | `l:<number of items>:` and each item |
| object | `d:<number of keys>:` and, sorted by key, each key as text and its value |

With a `subject_digest`, a decision's `decision_output.gate` must be `name` = `cassette_version`, `position` = `omega`, and
`outcome` = `pass` if `approved` is `true`, else `terminal_breach`; where there is no `approved`, `safe` stands for it. Where
`decision_output.decision_reading` is `cns_gate`, both, if present, are `true` or `false` and agree. From the first decision with a
`subject_digest`, every later decision has one.

`shuffle_seed` is an HMAC over `sentinel_os.shuffle_seed.v1`, `0x00`, and the compact JSON of `previous_hash` and `record_kind`.

### Its events

A decision's `decision_output.recorded_events` lists the ids of its events and `recorded_event_digests` the hash of what each one
says, in the same order. The digest is the hash of the spaced JSON of the keys the table in section 3 lists for
`observed_event`, all of them, without `previous_hash`.

Their rows come directly after the decision, in that order, each with its `event_id` and its digest. From the first decision
with `recorded_event_digests` on, no `observed_event` row may stand anywhere else, not even after a decision that has no
digests (or `null` there), and the event of such a row has no other key
than those, since no hash would cover it. Event ids are text. Event rows carry no signature: this is what
holds them. A decision older than that lists the ids only, or nothing.

### Who it came from

`decision_output.source_statements`, where there is one, is a list of `{"statement", "signature"}`. `signature` is
`<key id>.<86 characters>`, as in `abv4`, over a label and then the compact JSON of `statement`, by a key the registry lists for the
purpose `sentinel-source.<source>`. That purpose's label is `sentinel-source-observer/1 <source> <ledger name>` or
`sentinel-source-actor/1 <source> <ledger name>`, and a newline. What is revoked and from where on is as for a row, by the decision's `id`.
The order of keys is not asked here: a source's replaced key keeps counting until it is revoked.

A statement has exactly `schema` (`sentinel-source-statement/1`), `ledger`, `source`, `episode_id`, `episode_digest` (64 hex, or
empty), `correction`, `sequence`, `issued_at` and `events`, a list of `{"event_id", "sha256"}`. They hold together when:

- exactly one statement has an `episode_digest`, and it is `decision_output.episode_digest`. That is a hash of the whole case as
  it was judged (`episode_digest` in `governance_harness.py`). The ledger does not hold the whole case, so compare the two;
- that statement, the whole one, lists **every** event of the decision and no other, at least one, whoever reported it;
- any other statement lists events of its own source only: the event's `source` is the statement's `source`, or starts with it
  and `:`;
- each event is given once by its own source. An event of the whole statement's source is given by that one, and stands in no
  other. An event of another source stands in exactly one of that source's statements as well;
- each `sha256` is the digest above, and each event's `domain` is the decision's `node`;
- `ledger` is this ledger's name, and `episode_id` is that of the decision's `input_data`;
- an `actor` has no `episode_digest`, and its events have `provenance` = `attested`;
- where the decision has a `replaces_hash`, the statement with the digest has `correction` = `true`, and the decision it replaces
  is about the same `episode_id`.

`sequence` and `issued_at` are the source's own count and clock. The whole statement's `sequence` has to be higher than that of
every whole statement by the same source about the same `episode_id` on an earlier decision that held, by this section and by the one before ("Its events"): an older figure does not
replace a newer one. A gap in the count is a question to ask the source, not a fault.

One that does not hold is a violation. A decision without any is one only after a signed `floor_policy` row with `floor` = `source`
and `level` = `enforced`, until one with another level.

**It shows that the named source signed exactly this case. It does not show that the case is true**, and it says nothing about
what Sentinel then found, which is the writer's own statement.

## 7. What no hash covers

Somebody with the database owner's login can change these and every check still passes:

- `id` (as long as the order stays), `timestamp`, `call_sid`.
- `cassette_snapshot`. Check it yourself: the hash of its spaced JSON is `cassette_hash`.
- `supersedes_id`, except on a `decision_supersession`. Use `supersedes_hash`.
- Every column and every key of `data` that the table does not list for that kind. **A human review's own words are
  `data.human_selection` and `data.rationale`; its `reason` and `action_type` columns are for display.** Read what the table lists.
- Which empty value an optional column holds.
