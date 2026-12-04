"""
tools/verify_precedent.py: the witness's replay of the Binding Precedent
record, run on an export of the first-light ledger with no database.

The first-light run (Tests/test_binding_precedent_first_light.py) is the
record. Here its rows are written out the way scripts/export_ledger.py
writes them and the offline tool is asked the questions a customer or an
auditor would ask of their own copy: is this the lens that was sealed, does
the replay agree, did screening ever stop, does this person's statement
match. Then the copy is altered the ways an operator could alter it.

Run: pytest Tests/test_verify_precedent_tool.py -q
"""
import copy
import importlib.util
import json
import os
import subprocess  # nosec B404 -- runs this repository's own tool with a fixed argument list
import sys

import pytest

import twin_custody as tc
from canonical_fields import FLOOR_POLICY_RECORD_KIND
from regulatory_cassettes import binding_precedent as bp
from Tests.test_binding_precedent_first_light import (  # noqa: F401  (light, statement_case: fixtures)
    PROFILE, _decisions, _entry, light, statement_case)

_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
TOOL = os.path.join(_REPO, "tools", "verify_precedent.py")
_spec = importlib.util.spec_from_file_location("verify_precedent", TOOL)
vp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(vp)

LENS = {"name": "mortgage_precedent", "version": "1.0", "profile": PROFILE,
        "regulation": "ECOA / Regulation B (consistency of treatment)",
        "authority": "first light"}


def _exported(rows):
    """Rows as an export file holds them: through JSON, timestamps as text."""
    return json.loads(json.dumps(rows, default=str))


def _write(tmp_path, name, value):
    path = tmp_path / name
    path.write_text(json.dumps(value, default=str), encoding="utf-8")
    return str(path)


def _export_file(tmp_path, rows, name="ledger.json"):
    return _write(tmp_path, name, {"format": "sentinel_os.ledger_export.v1",
                                   "columns": list(tc.SHIPPED_COLUMNS), "rows": rows})


def test_the_first_light_record_is_consistent_from_an_export_alone(light):  # noqa: F811
    result = vp.check(_exported(light["final"]), LENS)
    assert result["verdict"] == vp.CONSISTENT and result["reasons"] == []
    assert result["sealed"]["ok"] is True
    assert result["sealed"]["identity"] == light["identity"]
    assert result["sealed"]["content_hash"] == light["inserted"]["cassette_hash"]
    assert result["rows"] is None
    assert result["replay"]["ok"] is True
    assert result["replay"]["checked"] == result["comparability"]["compared"] >= 201
    # step 8's decision without the lens: reported, and it fails nothing here
    # because no floor_policy row has enforced the floor
    assert len(result["floor"]["reported"]) == 1 and result["floor"]["enforced"] == []


def test_the_tool_runs_as_a_command_and_exits_zero_only_when_consistent(light, tmp_path):  # noqa: F811
    export = _export_file(tmp_path, light["final"])
    lens = _write(tmp_path, "lens.json", LENS)
    done = subprocess.run([sys.executable, TOOL, "--export", export, "--lens", lens],  # nosec B603 -- fixed argument list, no shell
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr
    lines = done.stdout.strip().splitlines()
    assert lines[-1] == vp.CONSISTENT
    assert lines[0].endswith(light["identity"])
    assert any(line.startswith("sealed lens .... MATCH") for line in lines)
    assert any(line.startswith("  ? entry ") for line in lines)

    operator = copy.deepcopy(light["final"])
    row = _decisions(operator)[-3]
    _entry(row, light)["status"] = bp.STATUS_CONSISTENT
    forged = _export_file(tmp_path, operator, "forged.json")
    assert vp.main(["--export", forged, "--lens", lens]) == 1


def test_a_lens_that_is_not_the_sealed_one_is_named(light):  # noqa: F811
    rows = _exported(light["final"])
    looser = copy.deepcopy(LENS)
    looser["profile"]["break_reasons"].append("underwriter_discretion")
    result = vp.check(rows, looser)
    assert result["verdict"] == vp.INCONSISTENT
    assert result["sealed"]["ok"] is False and "not the hash of the lens in hand" in result["reason"]

    renamed = dict(LENS, version="9.9")
    result = vp.check(rows, renamed)
    assert result["sealed"]["ok"] is False
    assert "records no insertion of this lens identity" in result["reason"]

    broken = copy.deepcopy(LENS)
    del broken["profile"]["factors"]
    result = vp.check(rows, broken)
    assert result["verdict"] == vp.INCONSISTENT and "not a valid lens" in result["reason"]


def test_an_altered_copy_is_inconsistent(light):  # noqa: F811
    honest = light["after_step_4"]
    assert vp.check(_exported(honest), LENS)["verdict"] == vp.CONSISTENT

    # the reviewed break of step 4, with the acknowledgment written by hand
    forged = copy.deepcopy(honest)
    _entry(_decisions(forged)[-1], light).pop("review_signature")
    result = vp.check(_exported(forged), LENS)
    assert result["verdict"] == vp.INCONSISTENT
    assert result["rows"] is not None            # the row's hash no longer recomputes
    assert result["replay"]["ok"] is False       # and the rule disagrees with it

    # a precedent dropped from the copy
    dropped = [row for row in honest if row is not _decisions(honest)[10]]
    result = vp.check(_exported(dropped), LENS)
    assert result["verdict"] == vp.INCONSISTENT and result["reason"].startswith("rows: ")


def test_an_enforced_lens_floor_fails_the_copy(light):  # noqa: F811
    """The same unscreened decision, on a copy where a named floor_policy
    row sits before it. Built in memory: the tool reads the marker the way
    verify_chain does, and here only the floor answer is under test."""
    rows = _exported(light["final"])
    [(unscreened_id, _)] = vp.check(rows, LENS)["floor"]["reported"]
    marker = {"id": unscreened_id - 0.5, "record_kind": FLOOR_POLICY_RECORD_KIND,
              "authorized_by": "compliance:m.alvarez",
              "data": {"floor": "lens", "level": "enforced",
                       "set_at": "2026-12-04T00:00:00+00:00"}}
    marked = sorted(rows + [marker], key=lambda row: row["id"])
    result = vp.check(marked, LENS)
    assert result["floor"]["reported"] == []
    assert [(row_id, since) for row_id, _, since in result["floor"]["enforced"]] == [
        (unscreened_id, marker["id"])]
    assert result["verdict"] == vp.INCONSISTENT
    assert any(reason.startswith("lens floor: ") for reason in result["reasons"])


def test_a_statement_is_checked_against_the_copy_and_the_pinned_key(light, statement_case, tmp_path):  # noqa: F811
    rows = _exported(light["final"])
    statement = _exported(statement_case["statement"])
    good = vp.check(rows, LENS, statement, statement_case["public"])
    assert good["verdict"] == vp.CONSISTENT and good["statement"]["ok"] is True

    _, another_public = tc.generate_signing_keypair()
    wrong_key = vp.check(rows, LENS, statement, another_public)
    assert wrong_key["verdict"] == vp.INCONSISTENT
    assert wrong_key["reason"].startswith("statement: ")

    kinder = copy.deepcopy(statement)
    kinder["footing"]["status"] = bp.STATUS_CONSISTENT
    assert vp.check(rows, LENS, kinder, statement_case["public"])["statement"]["ok"] is False

    no_key = vp.check(rows, LENS, statement, None)
    assert no_key["statement"]["ok"] is False

    export = _export_file(tmp_path, light["final"])
    lens = _write(tmp_path, "lens.json", LENS)
    stated = _write(tmp_path, "statement.json", statement)
    assert vp.main(["--export", export, "--lens", lens, "--statement", stated,
                    "--signer-pub", statement_case["public"]]) == 0
    with pytest.raises(SystemExit):
        vp.main(["--export", export, "--lens", lens, "--statement", stated])


def test_a_lens_file_must_carry_all_five_values(tmp_path):
    path = _write(tmp_path, "lens.json", {"name": "mortgage_precedent", "version": "1.0"})
    with pytest.raises(SystemExit, match="lens file is missing"):
        vp.load_lens(path)
