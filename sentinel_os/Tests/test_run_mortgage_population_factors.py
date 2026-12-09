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
