"""Step 77: a cohort review says how many of its resolved obligations
came from a governed decision, an ungoverned one (recorded below the
trigger with the precedent lens inserted) or one the sweep could not
find (known limit 14 of APPLY_precedent_watch_only.md). The twin stores
and hashes it, and a review without it keeps the hash it always had.

Run: pytest Tests/test_cohort_governance_split.py -q
"""
import hashlib

from obligation_sweep import CohortEquityReview, assemble_cohort, record_reviews
from regulatory_cassette_interface import DecisionMaterial
from twin_custody import canonical_json
from Tests.test_obligation_sweep import _resolved
from Tests.test_twin_cohort_reviews import _review, twin  # noqa: F401


def _material(outcome):
    return DecisionMaterial(subject_id="x", domain="lending", reasons=(), input_fields={},
                            mismatched_fields=(), outcome=outcome, source="ledger")


def test_the_assembled_cohort_counts_governed_ungoverned_and_unfound():
    obligations = [_resolved("o1", "lending", "loan_performance", "h1"),
                   _resolved("o2", "lending", "loan_performance", "h2"),
                   _resolved("o3", "lending", "loan_performance", "h3"),
                   _resolved("o4", "lending", "loan_performance", "h4")]
    materials = {"h1": _material({"approved": True}),
                 "h2": _material({"approved": True, "governed": False}),
                 "h3": _material({"approved": False, "governed": False})}
    assembled = assemble_cohort("lending", "loan_performance", obligations, {}, materials)
    assert assembled.governance_split == {"governed": 1, "ungoverned": 2, "unknown": 1}


def _payload_hash(stored, prev_hash, with_split):
    keys = ("domain", "obligation_kind", "total_resolved", "dimension_4_cohort_size",
            "dimension_5_cohort_size", "dimension_6_cohort_size", "dimension_4_findings",
            "dimension_5_findings", "dimension_6_findings", "skipped", "swept_at")
    payload = {"replica_id": stored["replica_id"], "seq": stored["seq"],
               **{k: stored[k] for k in keys}, "prev_hash": prev_hash}
    if with_split:
        payload["governance_split"] = stored["governance_split"]
    return hashlib.sha256(canonical_json(payload)).hexdigest()


def test_the_twin_stores_and_hashes_the_split_only_when_given(twin):  # noqa: F811
    review = CohortEquityReview(
        domain="lending", obligation_kind="loan_performance", total_resolved=3,
        dimension_4_cohort_size=0, dimension_5_cohort_size=0, dimension_6_cohort_size=0,
        dimension_4_findings=[], dimension_5_findings=[], dimension_6_findings=[],
        skipped=[], governance_split={"governed": 1, "ungoverned": 2, "unknown": 0})
    record_reviews(twin, twin.replica_id, [review], swept_at=1_700_000_000.0)
    twin.post(f"/replica/{twin.replica_id}/cohort-reviews", json=_review())
    first, second = twin.get(f"/replica/{twin.replica_id}/cohort-reviews").json()["reviews"]
    assert first["governance_split"] == {"governed": 1, "ungoverned": 2, "unknown": 0}
    assert second["governance_split"] is None
    for stored in (first, second):
        stored["replica_id"] = twin.replica_id
    assert first["curr_hash"] == _payload_hash(first, "genesis", True)
    assert second["curr_hash"] == _payload_hash(second, first["curr_hash"], False)
