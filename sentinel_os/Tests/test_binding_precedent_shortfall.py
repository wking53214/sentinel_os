"""Step 48: a profile may say that approving less than was asked is adverse.

Run: pytest Tests/test_binding_precedent_shortfall.py -q
"""
import copy

import pytest

from regulatory_cassette_interface import DecisionMaterial
from regulatory_cassettes import binding_precedent as bp
from Tests.test_binding_precedent import MIDDLE, PROFILE, STRONG, Book

CUTS = dict(copy.deepcopy(PROFILE), shortfall_field="amount")


def _material(fields, decision, granted, asked, subject="app"):
    inputs = dict(fields, amount=asked) if asked is not None else dict(fields)
    outcome = {"decision": decision}
    if granted is not None:
        outcome["amount"] = granted
    return DecisionMaterial(subject_id=subject, domain="mortgage", reasons=(),
                            input_fields=inputs, mismatched_fields=(), outcome=outcome,
                            source="episode")


@pytest.mark.parametrize("decision, granted, asked, expected", [
    ("approve", 300000, 300000, bp.OUTCOME_FAVOURABLE),
    ("approve", 300001, 300000, bp.OUTCOME_FAVOURABLE),
    ("approve", 250000, 300000, bp.OUTCOME_ADVERSE),
    ("deny", 0, 300000, bp.OUTCOME_ADVERSE),
    ("approve", None, 300000, None),
    ("approve", 250000, None, None),
    ("approve", "250000", 300000, None),
    ("refer", 250000, 300000, None),
])
def test_an_approval_for_less_than_was_asked_is_adverse(decision, granted, asked, expected):
    material = _material(MIDDLE, decision, granted, asked)
    assert bp.outcome_with_shortfall(material.outcome, material.input_fields, CUTS) == expected


def test_without_the_key_the_amount_is_ignored():
    material = _material(MIDDLE, "approve", 1, 300000)
    assert bp.outcome_with_shortfall(material.outcome, material.input_fields, PROFILE) \
        == bp.OUTCOME_FAVOURABLE


def test_the_lens_records_a_cut_approval_as_adverse_and_holds_it_to_precedent():
    book = Book(CUTS)
    first = book.lens.annotate(_material(MIDDLE, "approve", 300000, 300000))
    book.rows.append({"current_hash": "h0",
                      "output": {bp.OUTPUT_KEY: {book.lens.identity: first}}})
    assert first["outcome"] == bp.OUTCOME_FAVOURABLE and first["binding"] is True
    cut = book.lens.annotate(_material(STRONG, "approve", 200000, 300000, subject="app-2"))
    assert cut["outcome"] == bp.OUTCOME_ADVERSE
    assert cut["status"] == bp.STATUS_BREAK_UNEXPLAINED
    [finding] = book.lens.review(_material(STRONG, "approve", 200000, 300000, subject="app-2"))
    assert finding.classification == "precedent_break_unexplained"


def test_an_approval_whose_amounts_cannot_be_compared_is_not_comparable():
    book = Book(CUTS)
    entry = book.lens.annotate(_material(MIDDLE, "approve", None, 300000))
    assert entry["status"] == bp.STATUS_NOT_COMPARABLE
    assert entry["not_comparable_because"] == bp.CAUSE_OUTCOME


def test_a_shortfall_profile_is_valid():
    assert bp.profile_violations(CUTS) == []


@pytest.mark.parametrize("value", ["", " amount", None, 1, ["amount"]])
def test_an_unusable_shortfall_field_is_refused(value):
    bad = dict(copy.deepcopy(PROFILE), shortfall_field=value)
    assert any("shortfall_field must be" in v for v in bp.profile_violations(bad))
