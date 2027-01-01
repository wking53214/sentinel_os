"""
Tests for tools/doc_freshness.py. Each test builds a throwaway git repo with a
fake COMPLIANCE.md and runs the tool as a subprocess, the way CI does.
"""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(_HERE, "doc_freshness.py")
DOC = "sentinel_os/COMPLIANCE.md"
DAY = 86400
T0 = 1_790_000_000  # a fixed epoch second, so no test depends on today's date


def _git(repo, *args, when=None):
    env = dict(os.environ)
    env.update(
        GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
        GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid",
    )
    if when is not None:
        env["GIT_AUTHOR_DATE"] = f"{when} +0000"
        env["GIT_COMMITTER_DATE"] = f"{when} +0000"
    out = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, check=True, env=env,
    )
    return out.stdout.strip()


def _commit(repo, files, message, when):
    for rel, text in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        _git(repo, "add", rel)
    _git(repo, "commit", "-q", "-m", message, when=when)
    return _git(repo, "rev-parse", "--short", "HEAD")


def _doc(stamp, extra=""):
    return (
        "# Manifest\n\n"
        f"**Last Updated:** Day one. Re-checked against `main` @ `{stamp}`.\n\n"
        "Wiring: `app.py` starts `worker.py`. Removed long ago: `gone.py`.\n"
        f"{extra}"
    )


def _run(repo, *extra):
    proc = subprocess.run(
        [sys.executable, TOOL, "--repo", str(repo), *extra],
        capture_output=True, text=True, check=False,
    )
    return proc.returncode, proc.stdout


@pytest.fixture
def repo(tmp_path):
    _git(tmp_path, "init", "-q", "-b", "main")
    base = _commit(
        tmp_path,
        {"sentinel_os/app.py": "a = 1\n", "sentinel_os/worker.py": "w = 1\n",
         "sentinel_os/test_app.py": "t = 1\n"},
        "base", T0,
    )
    _commit(tmp_path, {DOC: _doc(base)}, "doc", T0 + DAY)
    return tmp_path


def test_fresh_document_passes(repo):
    code, out = _run(repo)
    assert code == 0, out
    assert out.strip() == "FRESH"


def test_claimed_file_changed_after_doc_is_stale(repo):
    _commit(repo, {"sentinel_os/app.py": "a = 2\n"}, "code", T0 + 2 * DAY)
    code, out = _run(repo)
    assert code == 1
    assert out.startswith("STALE")
    assert "sentinel_os/app.py changed after" in out


def test_code_and_doc_in_the_same_commit_counts_as_refresh(repo):
    head = _git(repo, "rev-parse", "--short", "HEAD")
    _commit(
        repo,
        {"sentinel_os/app.py": "a = 2\n", DOC: _doc(head, "More text.\n")},
        "code and doc together", T0 + 2 * DAY,
    )
    code, out = _run(repo)
    assert code == 0, out


def test_doc_touched_after_code_counts_as_refresh(repo):
    _commit(repo, {"sentinel_os/app.py": "a = 2\n"}, "code", T0 + 2 * DAY)
    head = _git(repo, "rev-parse", "--short", "HEAD")
    _commit(repo, {DOC: _doc(head)}, "doc refresh", T0 + 3 * DAY)
    code, out = _run(repo)
    assert code == 0, out


def test_unclaimed_and_test_files_do_not_trigger(repo):
    _commit(
        repo,
        {"sentinel_os/test_app.py": "t = 2\n", "sentinel_os/other.py": "o = 1\n"},
        "unclaimed", T0 + 2 * DAY,
    )
    code, out = _run(repo)
    assert code == 0, out


def test_names_that_no_longer_resolve_are_ignored(repo):
    # gone.py is named in the document but is not a tracked file.
    code, out = _run(repo)
    assert code == 0, out


def test_missing_stamp_fails(repo):
    _commit(repo, {DOC: "# Manifest\n\n**Last Updated:** no stamp here.\n"},
            "no stamp", T0 + 2 * DAY)
    code, out = _run(repo)
    assert code == 1
    assert "no verification stamp" in out


def test_unknown_stamp_fails(repo):
    _commit(repo, {DOC: _doc("deadbeef")}, "bad stamp", T0 + 2 * DAY)
    code, out = _run(repo)
    assert code == 1
    assert "not a commit in this history" in out


def test_old_stamp_fails_on_age(repo):
    _commit(repo, {"sentinel_os/other.py": "o = 1\n"}, "much later", T0 + 60 * DAY)
    code, out = _run(repo)
    assert code == 1
    assert "60 days older than HEAD" in out
    code, out = _run(repo, "--max-age-days", "90")
    assert code == 0, out


def test_missing_document_fails(tmp_path):
    _git(tmp_path, "init", "-q", "-b", "main")
    _commit(tmp_path, {"sentinel_os/app.py": "a = 1\n"}, "base", T0)
    code, out = _run(tmp_path)
    assert code == 1
    assert "does not exist" in out


# ---- revision entries: one file per re-check --------------------------------
REVISIONS = "docs/compliance-revisions"


def _entry(stamp, text="Re-checked."):
    return f"Stamp: `main` @ `{stamp}`. {text}\n"


@pytest.fixture
def split(repo):
    """The layout in use: the document carries no stamp, the entry does."""
    base = _git(repo, "rev-parse", "--short", "HEAD")
    _commit(repo, {DOC: "# Manifest\n\n**Last Updated:** see the entries.\n\n`app.py` starts.\n",
                   f"{REVISIONS}/first.md": _entry(base, "Names `worker.py`.")},
            "split", T0 + 2 * DAY)
    return repo


def _branch_with_entry(repo, name, files, when):
    """A branch off main that changes code and adds its own entry."""
    stamp = _git(repo, "rev-parse", "--short", "main")
    _git(repo, "checkout", "-q", "-b", name, "main")
    _commit(repo, {**files, f"{REVISIONS}/{name}.md": _entry(stamp)}, name, when)
    _git(repo, "checkout", "-q", "main")


def _merge(repo, name, when):
    _git(repo, "merge", "-q", "--no-ff", "-m", f"merge {name}", name, when=when)


def test_an_entry_file_carries_the_stamp_and_refreshes_the_document(split):
    assert _run(split) == (0, "FRESH\n")
    head = _git(split, "rev-parse", "--short", "HEAD")
    _commit(split, {"sentinel_os/app.py": "a = 2\n", f"{REVISIONS}/second.md": _entry(head)},
            "code and entry", T0 + 3 * DAY)
    assert _run(split) == (0, "FRESH\n")


def test_a_file_named_only_in_an_entry_is_still_watched(split):
    _commit(split, {"sentinel_os/worker.py": "w = 2\n"}, "code", T0 + 3 * DAY)
    code, out = _run(split)
    assert code == 1 and "sentinel_os/worker.py changed after" in out


@pytest.mark.parametrize("text, problem", [
    ("No stamp here.\n", "second.md has no verification stamp"),
    (_entry("deadbeef"), "stamp deadbeef in docs/compliance-revisions/second.md is not a commit"),
])
def test_every_entry_needs_a_real_stamp(split, text, problem):
    _commit(split, {f"{REVISIONS}/second.md": text}, "bad entry", T0 + 3 * DAY)
    code, out = _run(split)
    assert code == 1 and problem in out


def test_a_stamp_from_an_unmerged_branch_fails(split):
    _branch_with_entry(split, "elsewhere", {"sentinel_os/app.py": "a = 9\n"}, T0 + 3 * DAY)
    stray = _git(split, "rev-parse", "--short", "elsewhere")
    _commit(split, {f"{REVISIONS}/second.md": _entry(stray)}, "entry", T0 + 4 * DAY)
    code, out = _run(split)
    assert code == 1 and "is not an ancestor of HEAD" in out


def test_the_readme_is_no_entry(split):
    _commit(split, {f"{REVISIONS}/README.md": "How to add an entry.\n"}, "readme", T0 + 3 * DAY)
    assert _run(split) == (0, "FRESH\n")


def test_two_branches_with_their_own_entries_merge_without_a_conflict_and_stay_fresh(split):
    _branch_with_entry(split, "one", {"sentinel_os/app.py": "a = 2\n"}, T0 + 3 * DAY)
    _branch_with_entry(split, "two", {"sentinel_os/worker.py": "w = 2\n"}, T0 + 4 * DAY)
    _merge(split, "one", T0 + 5 * DAY)
    assert _run(split) == (0, "FRESH\n")
    _merge(split, "two", T0 + 6 * DAY)
    assert _run(split) == (0, "FRESH\n")


def test_an_entry_on_one_branch_does_not_cover_code_from_another(split):
    _git(split, "checkout", "-q", "-b", "silent")
    _commit(split, {"sentinel_os/app.py": "a = 2\n"}, "no entry", T0 + 3 * DAY)
    _git(split, "checkout", "-q", "main")
    _branch_with_entry(split, "honest", {"sentinel_os/worker.py": "w = 2\n"}, T0 + 4 * DAY)
    _merge(split, "silent", T0 + 5 * DAY)
    _merge(split, "honest", T0 + 6 * DAY)
    code, out = _run(split)
    assert code == 1
    assert "sentinel_os/app.py changed after" in out and "worker.py" not in out


LONG = "".join(f"line{i} = 0\n" for i in range(12))


@pytest.mark.parametrize("edited, expected", [(False, 0), (True, 1)])
def test_one_file_changed_on_two_branches_is_fresh_unless_the_merge_was_edited(
        split, edited, expected):
    head = _git(split, "rev-parse", "--short", "HEAD")
    _commit(split, {"sentinel_os/app.py": LONG, f"{REVISIONS}/long.md": _entry(head)},
            "long file", T0 + 3 * DAY)
    top, bottom = LONG.replace("line0 = 0", "line0 = 1"), LONG.replace("line11 = 0", "line11 = 1")
    _branch_with_entry(split, "top", {"sentinel_os/app.py": top}, T0 + 4 * DAY)
    _branch_with_entry(split, "bottom", {"sentinel_os/app.py": bottom}, T0 + 5 * DAY)
    _merge(split, "top", T0 + 6 * DAY)
    _git(split, "merge", "-q", "--no-ff", "--no-commit", "bottom")
    if edited:
        path = split / "sentinel_os/app.py"
        path.write_text(path.read_text(encoding="utf-8") + "slipped_in = 1\n", encoding="utf-8")
        _git(split, "add", "sentinel_os/app.py")
    _git(split, "commit", "-q", "-m", "merge bottom", when=T0 + 7 * DAY)
    code, out = _run(split)
    assert code == expected, out
    assert ("sentinel_os/app.py changed after" in out) is edited
