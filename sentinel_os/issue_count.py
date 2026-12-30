"""How many decision-process integrity issues an episode carries.

The number a cassette's governance_trigger is compared with, so it decides
whether a case is governed at all. In a file of its own, and on the code-hash
surface (cassette_forensics._GOVERNANCE_CODE_MODULES), so that a change to the
rule moves every cassette's code hash and an edit to the rest of the worker
does not.

The rule is the one mortgage_cassette.py states for its governance_trigger:
"requested-vs-actual mismatches, or an adverse action recorded with a reason
too thin to be a documented basis". It reads the cassette's own
_THIN_REASON_WORD_COUNT rather than a duplicated literal, so it cannot drift
from judge()'s own reason-substance check.
"""
from cassette_interface import Cassette
from episode import Episode, outcome_mismatches


def count_issues(cassette: Cassette, episode: Episode) -> int:
    mismatch_count = len(outcome_mismatches(episode))
    # A cassette that declares no thin-reason bar contributes no thin-reason issues.
    thin_words = getattr(cassette, "_THIN_REASON_WORD_COUNT", None)
    thin_reason_count = 0 if thin_words is None else sum(
        1 for r in episode.outcome_reasons if len(r.split()) < thin_words
    )
    return mismatch_count + thin_reason_count
