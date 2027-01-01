# Connections: a denial held to the file, a second reviewer, and the letter

Four sibling repositories can be joined to Sentinel. Each is **off until configured**, and with none configured nothing here changes: no package is imported, no call is made and no row differs.

| Connection | What it adds | Where | Turned on by |
|---|---|---|---|
| [HERALD](https://github.com/wking53214/HERALD) | Figures in a denial reason, and the factors you list, are held to the applicant's file | `regulatory_cassettes/stated_figures.py` | `SENTINEL_HERALD_KEYS` |
| [UAI-2](https://github.com/wking53214/UAI-2) | A second AI model sees the facts of the case, only the fields you list, and can raise a concern | `regulatory_cassettes/case_facts_review.py` | `SENTINEL_AI_REVIEW_FIELDS` |
| [ZTS](https://github.com/wking53214/ZTS) with [Enforcer](https://github.com/wking53214/Enforcer) | The letter leaves only as written, for the decision in force, with a one-time grant for that text | `letter_release.py` | Your sending program calls it |
| Binding Precedent (already here) | The applicant checks alone whether a weaker case was approved | `regulatory_cassettes/binding_precedent.py`, `bar_proofs.py` | See the runbook |

`Tests/test_connections_first_light.py` runs all four on two made-up denials. The honest one goes out and its applicant's check is clean. The false one is flagged three ways, no letter leaves, and its applicant's own check says `BREAK`, because a weaker case was approved.

**What the applicant can check alone is precedent, and nothing else.** Their check says `CLEAN` about a denial built on an invented figure. HERALD and the AI reviewer flag that one, inside, where the applicant does not look.

## Install

```bash
pip install -r sentinel_os/requirements.txt
pip install --no-deps -r sentinel_os/requirements-connections.txt
```

The Docker image has them. `docker-compose.yml` does not pass the variables below to the worker: add the ones you use to the worker's `environment`, and mount the key file.

## HERALD: figures held to the file

1. Whoever submits the case runs HERALD on the applicant's file and signs the handoff (version 4) with its own export key, for the audience `sentinel:<domain>:<episode_id>`.
2. The handoff goes in the job's `attributes`, under `herald_handoff`.
3. The worker holds the public key only:

```bash
SENTINEL_HERALD_KEYS=/etc/sentinel/herald.pem      # one or more PEM public keys
SENTINEL_HERALD_FACTORS=dti_ratio,ltv_ratio        # optional: recorded factors to compare as well
```

Everything it finds is a flag; it never blocks. It flags an adverse outcome with no usable handoff, a figure in a reason that is nowhere in the file, and a listed factor that is nowhere in the file. Each figure is compared with figures of its own kind, a ratio with percentages only. Numbers it could not read, words such as "fifty percent" included, are listed in the sealed entry.

What it cannot do: say whether the document is real, or whether a figure is used for the right thing. HERALD reads money, percentages, durations and counts with a unit. **It does not read a bare credit score**, so "score of 612" is counted as not read, and a credit score must not be listed as a factor. A figure worded as a limit ("over 72%") is listed in the sealed entry and not flagged.

The signed handoff holds the document's text. It is not written to the ledger, but it does travel through the job queue.

## UAI-2: an AI reviewer that sees the facts

The governor is told the cassette, the domain, the issue count and the tier. This reviewer is shown facts, so the list of fields is yours to make and there is no default:

```bash
SENTINEL_AI_REVIEW_FIELDS=requested.amount,outcome.outcome,input.dti_ratio,input.ltv_ratio,reasons
SENTINEL_AI_REVIEW_ON_CONCERN=flag                 # or block
UAI_PROVIDER=gemini                                # anthropic, gemini, groq, openrouter, cloudflare
UAI_MODEL=<model name>
GEMINI_API_KEY=<key>                               # the provider's own variable
```

- **These values leave your systems** and go to that provider, for every case whose outcome differs from what was asked for, or whose request named no outcome. Check your agreement with the provider, and your privacy duties, first. The case id is not sent. `reasons` is sent as written.
- A field named like a protected characteristic or a known proxy (race, age, ZIP code) is refused at start. So are fields named like a date of birth, an address or an identity number. That reads the name, not the content.
- It can only raise a concern. "pass" approves nothing. Anything else, a failed call or an answer of the wrong shape included, is a finding. With `block`, a provider outage therefore withholds every denial it was asked about.
- The ledger keeps the names of the fields, the verdict and the model's reasons, which may quote a value. Nothing on the ledger can be erased.
- One call for each such case, up to 20 seconds between bytes and 60 seconds in all. When the ledger write fails after the answer, the retry asks again and the second answer is the one sealed with the decision. The first stays on the ledger as its own disclosure row if it was a concern.
- Like the precedent lens, it records every case it screens, so the decision count and the open outcome obligations rise to the full volume.

## ZTS: the letter

Sentinel sends no letters. The program that does calls `letter_release.release_letter` with the ledger, a ZTS tower that requires Enforcer, the episode, the letter, its own identity and an `approve` function. That function is given the recorded outcome, whether a governor looked, every finding disclosed about this decision and what every check sealed with it. It returns a grant from your authority or nothing. Who signs grants is your decision; the repository has only a test signer.

A letter is refused when the decision is missing, unsigned, withheld, corrected meanwhile, superseded, overridden or escalated by a person, or about another episode; when a recorded reason is not in it word for word, as a line or paragraph of its own; when it holds markup, since the letter must be plain text; and when ZTS would reword it. ZTS removes wording such as "Thank you" and "We are", so write "The application was denied", not "We are unable to approve".

The release is recorded in ZTS's ledger, under the decision's hash, and not in Sentinel's. Each grant works once, and a second grant sends a second letter.

## Changing the configuration

Each lens's version label includes a short mark of its configuration, so a changed field list, model or key is a new lens, recorded as such. To stop using one, unset its variables and restart. Until its removal is recorded (`RegulatoryDeck.remove`), `verify_chain` reports each later decision as not screened by it, and counts that as a violation if you enforce the lens floor. That is the same for every lens, and a changed configuration counts as a removal too.

## What none of this shows

That a decision was fair or lawful. That a real AI provider answers well: the tests use a stand-in, and no real model was called. That the bands in the placeholder precedent rulebook are right for anybody. And nobody outside this project has reviewed it.
