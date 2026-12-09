"""Step 85: the revocation command, given the roster file, refuses a name
it does not declare before anything is written (retest 9, D2). Without a
roster it still records, and says the name was not checked.

Run: pytest Tests/test_revocation_command_roster.py -q
"""
import json

import pytest

from canonical_fields import REVIEWER_REVOCATION_RECORD_KIND
from Tests.test_floor_policy import OFFICER, _chain, marked_ledger  # noqa: F401
from Tests.test_precedent_replay_attacks import REVIEWER
from Tests.test_reviewer_revocation import LENS, _command


@pytest.fixture
def roster_file(tmp_path):
    path = tmp_path / "roster.json"
    path.write_text(json.dumps({REVIEWER: "placeholder-public-key"}))
    return str(path)


def _revocations():
    return [r for r in _chain() if r["record_kind"] == REVIEWER_REVOCATION_RECORD_KIND]


@pytest.mark.parametrize("name", [REVIEWER.upper(), REVIEWER.replace(".", "-"), REVIEWER + "x"])
def test_a_name_the_roster_does_not_declare_is_refused(marked_ledger, monkeypatch, roster_file, name):  # noqa: F811
    from Tests.conftest import PG_CONFIG as RAW
    monkeypatch.setenv("POSTGRES_PASSWORD", RAW["password"])
    before = len(_chain())
    with pytest.raises(SystemExit) as stop:
        _command().main(["--lens", LENS, "--reviewer", name, "--by", OFFICER,
                         "--roster", roster_file])
    assert stop.value.code == 2
    assert len(_chain()) == before and _revocations() == []


def test_a_declared_name_is_recorded_and_an_unchecked_one_says_so(marked_ledger, monkeypatch,  # noqa: F811
                                                                   roster_file, capsys):
    from Tests.conftest import PG_CONFIG as RAW
    monkeypatch.setenv("POSTGRES_PASSWORD", RAW["password"])
    assert _command().main(["--lens", LENS, "--reviewer", REVIEWER, "--by", OFFICER,
                            "--roster", roster_file]) == 0
    said = capsys.readouterr().out
    assert "is revoked from this row" in said and "not checked" not in said
    assert _command().main(["--lens", LENS, "--reviewer", "someone.else", "--by", OFFICER]) == 0
    assert "not checked against a roster" in capsys.readouterr().out
    assert [r["data"]["reviewer"] for r in _revocations()] == [REVIEWER, "someone.else"]
