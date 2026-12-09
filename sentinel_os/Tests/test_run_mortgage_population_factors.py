"""Step 67: the sample population runner sends the three precedent factors as
numbers, including ltv_ratio, so a lens that bands them can compare them.

Run: pytest Tests/test_run_mortgage_population_factors.py -q
"""
import csv

import run_mortgage_population as rmp
from episode import make_episode


def test_every_sample_row_sends_the_three_factors_as_numbers():
    with open(rmp.CSV_PATH, newline="") as fh:
        rows = list(csv.DictReader(fh))
    assert len(rows) == 10000
    for row in rows:
        episode, _ = rmp.build_episode(row, make_episode)
        attrs = episode.attributes
        assert type(attrs["credit_score"]) is int
        assert type(attrs["dti_ratio"]) is float and type(attrs["ltv_ratio"]) is float
        assert attrs["credit_score"] == int(row["credit_score"])
        assert attrs["ltv_ratio"] == float(row["ltv_ratio"])


def test_step_87_a_bad_factor_cell_leaves_that_factor_out_not_the_run():
    """Retest 9, D6: one cell that is not a whole number ended the run."""
    with open(rmp.CSV_PATH, newline="") as fh:
        row = next(csv.DictReader(fh))
    for cell, expected in (("677.0", 677), ("677.5", None), ("", None), ("n/a", None),
                           ("nan", None)):
        episode, _ = rmp.build_episode(dict(row, credit_score=cell), make_episode)
        assert episode.attributes.get("credit_score") == expected, cell
        assert type(episode.attributes["dti_ratio"]) is float
    episode, _ = rmp.build_episode(dict(row, ltv_ratio=" "), make_episode)
    assert "ltv_ratio" not in episode.attributes
