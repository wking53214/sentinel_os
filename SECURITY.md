# Security Policy

## Reporting a vulnerability

Report privately via GitHub's **Security → Report a vulnerability** on this
repository. If that is not available to you, contact the maintainer
(**@wking53214**) directly. Do not open a public issue for a suspected
vulnerability.

Please include: what you found, how to reproduce it, the affected file(s) and
`main` commit, and the impact you believe it has. A failing test or a minimal
script that demonstrates it is the most useful thing you can send.

Expect an acknowledgement within a few days. This is a small project. There is
no dedicated security team and no bug-bounty program. Fixes land on `main`;
there are no separate patch releases (see below).

## Supported versions

There are no published releases. The repo has three old git tags (`v1-soft-release`, `v0.4.0-governor-hardening`, `harness-complete-verified`), and none of them is a supported line. **`main` is the only supported line.** Consumers
pin a commit (as GSA-815 does) and move the pin forward deliberately. A
security fix is a normal commit to `main` with an entry in `docs/CHANGELOG.md`.

## What this system is, and what it does not defend against

Sentinel OS is a governance **witness**: it records what a decision was, what
governance was in force, and the evidence to check it later, in a PostgreSQL
append-only hash-chained ledger with an independently-held twin replica.

**Read [`sentinel_os/AUDIT_PLAYBOOK.md`](sentinel_os/AUDIT_PLAYBOOK.md) before
relying on the ledger for anything adversarial.** It is the honest analysis of
what `verify_chain()` proves and does not. In short:

- `verify_chain()` reliably catches **accidental corruption and naive in-place
  edits**: it recomputes every row's content hash and every chain link.
- It **cannot prove an operator with database superuser access has not
  rewritten history.** Such an operator can disable the immutability triggers,
  produce a fully internally-consistent alternative chain, and `verify_chain()`
  reports zero violations. The playbook demonstrates this with runnable SQL
  (H3), and covers two related cases: `cassette_snapshot` is a real column but
  is not part of the hashed object (H4), and a full wipe verifies "clean"
  because nothing is left to check (H5).
- The control that closes this, the **customer-held-key twin**, is built and
  tested, but **regulatory/auditor acceptance of customer-held-key witnessing
  as a formal control has not been granted.** Until it is, the accurate claim
  is: *internally consistent and operator-attestable today; independently
  verifiable once the twin is accepted as a control.*

### Twin receiver: who can do what

- **Where it listens.** The reference runner binds to `127.0.0.1` only, and it has
  no setting to listen on another address. Anyone who serves the app another way
  is responsible for how exposed it is.
- **Writes** (entries, custody events, obligation derivation and transition)
  require the replica's ship token. **Reads** (meta, head, entries,
  custody-log) require the customer's read token. A replica registered without
  a read token refuses every read.
- **Registration needs an operator secret.** `POST /replica/{id}/register` requires
  the Bearer token in `TWIN_RECEIVER_REGISTRATION_SECRET`. Unset, it refuses every
  registration (503); a wrong token is refused (401).
- **Registration needs an operator-pinned customer key.** Only replica ids the
  operator has pinned can register. The pins come from the file named by
  `TWIN_CUSTOMER_KEYS_FILE`, reread on every request; a missing or unreadable
  file pins nothing, so registration fails closed. Each registration must be
  signed by the pinned customer key over its fields, including the ship and
  read tokens. Repeating the same registration is a no-op; a different one for
  an existing id returns a conflict (409). The trust boundary is the operator's
  pin file, the customer's private key, and the local machine and database
  login. Production deployments must still restrict who can reach the receiver
  (see `twin_attestation_spec_v1.md`, section 4.6).

Other disclosed limitations are in the root README's **Brutally Honest Current
Status & Gaps** section (section 4) and in the Known Limitations section of
`sentinel_os/COMPLIANCE.md`. A documented limitation is
acceptable; an undisclosed one is a governance failure.

## Scope

**In scope:** the kernel (`sentinel_os/`), the ledger and its immutability
triggers, the twin custody / shipper / receiver, the keyed `authorized_by`
attestation, the cassette framework and its capability gate, the conservation
boundary (`conservation/`), the transmission-queue workers, the fail-closed
credential handling (`ICEBERG_LEDGER_RUNTIME_USER`), and the API ingress
(`api_server_v2.py`).

**Out of scope here:** the IVR/Iceberg application layer, which lives in the
separate **GSA-815** repository and consumes this kernel. Research-mode features
(e.g. BISG demographic inference behind `SENTINEL_BISG_RESEARCH_MODE`) are
disabled by default and gated deliberately. Report issues in the gating
itself, not in a capability you have explicitly enabled.

Third-party dependency CVEs: the CI `deps` job runs `pip-audit` against
`requirements.txt` on every change. If you find one it misses, please report it.

## What CI enforces on every change

- `ruff check .` (hard gate, zero findings)
- `bandit -r . -c bandit.yaml` (hard gate, whole tree, every severity; the skip
  list in `bandit.yaml` is individually justified)
- `pip-audit` against `requirements.txt` (hard gate; one CVE, PYSEC-2026-1845, is
  ignored with a written justification in the workflow)
- `gitleaks` secret scan of the working tree
- a `container` job that builds `sentinel_os/Dockerfile`, checks the image carries
  `FORTRESS_ENV=production`, runs as a non-root user and imports the ingress, and checks that
  a bare `docker run` with no API keys refuses to start and prints no generated key
- `tools/doc_freshness.py` (hard gate; fails when `COMPLIANCE.md` no longer
  matches the code it names)
- the test suites for `sentinel_os/` and `tools/`, run against real PostgreSQL
  and Redis. Some tests replace specific functions (for example the conservation
  check, a ledger append, and HTTP client calls) with test doubles, so the suite
  is not mock-free. The twin's traffic between replica and receiver runs over
  plain HTTP in the tests, not TLS.
