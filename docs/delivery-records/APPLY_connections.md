# Delivery record: a denial the applicant can check (HERALD, UAI-2, ZTS)

On `main` @ `41f270e`. Date: January 1, 2027. Off by default: with none of the new variables set, no package is imported,
no call is made and every row is the same as before.

Sentinel proved what was decided and by which rules. It did not check that the figures in a denial reason were the
applicant's, the AI governor never saw the facts of the case, and nothing tied the letter to the decision. Three sibling
repositories do those things. `docs/CONNECTIONS.md` has the setup and the limits.

## Before you upgrade

Nothing to do if you do not turn any of it on. To run the test suite, install `requirements-connections.txt` as well
(`--no-deps`; its header says why). The Docker image installs it.

## Steps

| Step | What changed |
|---|---|
| 1 | `requirements-connections.txt`: HERALD, UAI-2, ZTS and Enforcer, each pinned to a commit. CI and the image install it, and the dependency check covers it |
| 2 | Two lenses. `stated_figures.py` holds figures in a reason, and the factors listed, to the applicant's file as read by HERALD and signed for that case. `case_facts_review.py` shows an AI reviewer the listed fields of a case with an adverse outcome, through UAI-2; its answer can only raise a concern. The worker inserts them when configured and does not start on half a configuration |
| 3 | `letter_release.py`: a letter must match the decision in force, and ZTS must hold a grant for its exact text. The ledger gains one read, `decision_in_force` |
| 4 | `Tests/test_connections_first_light.py`: both denials, from the file to the applicant's own check |
| 5 | Documents and this record |

Both checks are lenses because the lens contract already seals an entry with the decision, discloses findings first and
can withhold an action. So no file in a cassette's code hash changed, and no cassette needs a new label.

## What was run

EXECUTED, January 1, 2027, Python 3.12, PostgreSQL 16, Redis:

- The full suite at step 4: 3,008 tests, 3,008 passed, in parallel parts, and the separate BISG run, 16 passed and 6
  skipped (they need a Census key and the live Census service, as in CI). 85 of these tests are new.
- 41 checks in the new code were removed one at a time, and a test failed each time. The first round left two unnoticed:
  one check ZTS already guarantees, now dropped, and the signature on a forged newer decision, whose test now inserts a
  real forged row.
- What the AI reviewer sends was read off the wire, not off the code: the listed fields leave, and the case id, the
  applicant's name and the ZIP code do not.
- A search of every ledger row after a run found none of the applicant's document.
- A fresh virtual environment on Python 3.13 installs both requirements files, and the README's quick check passes there.
- Ruff and bandit: no findings.

One pre-existing test file was edited (rule 6, step 1): `Tests/test_dependency_provenance.py` also reads the new
requirements file. What it asserts about the old pins did not change.

## Not done

- No real AI provider was called. The stand-in speaks one provider's format on this machine.
- Nothing calls `letter_release.py`: Sentinel sends no letters. The release is in ZTS's ledger, not this one.
- HERALD does not read a bare credit score, so one cannot be held to the file yet.
- `docker-compose.yml` does not pass the new variables to the worker.
- The image build runs in CI only.
- GSA-815 pins an older commit and was not run.
- Not reviewed by anybody outside this session.
