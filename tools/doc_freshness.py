#!/usr/bin/env python3
"""doc_freshness -- fail the build when COMPLIANCE.md has gone stale.

COMPLIANCE.md makes claims about specific source files (what is wired, what an
entry point starts, what was removed). A claim in a document is a claim to
test, not evidence, so this gate turns documentation drift into a red build.
It uses git history only. It never executes repo code and opens no network
connection.

Each re-check of the document is recorded in its own file, a revision entry,
in docs/compliance-revisions/ (every .md file there except README.md), so two
pull requests never edit the same line. An entry is part of the document for
every check below.

Three checks, all of which must hold:

  1. Every revision entry carries a verification stamp: the first
     `main` @ `<sha>` reference in it. A stamp on the document's own "Last
     Updated" line counts too. Every stamp must name a commit that exists and
     is an ancestor of HEAD, and there must be at least one.
  2. The newest stamped commit is no more than --max-age-days older than HEAD,
     measured in commit dates, so the result does not depend on today's date.
  3. No file the document makes claims about has changed without a refresh: a
     commit, the same one or a later one built on it, that touched the
     document or an entry. So a pull request can fix code and the document
     together. Two branches that each did so stay fresh when git merges them
     by itself; a file whose merge was edited by hand needs a refresh in a
     commit after the merge, since a merge never counts as one.

"Files the document makes claims about" means every backticked file name in
the document or an entry that resolves to a tracked source or config file (.py
.sql .yml .yaml .lua .sh, or a Dockerfile). Test files are excluded. Names
that no longer resolve are ignored, because the document names removed files
on purpose.

    python3 tools/doc_freshness.py
    python3 tools/doc_freshness.py --max-age-days 14

Exit code zero only when the document is FRESH. Needs full git history: in CI
the checkout must use fetch-depth 0.
"""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys

DEFAULT_DOC = "sentinel_os/COMPLIANCE.md"
DEFAULT_REVISIONS = "docs/compliance-revisions"
DEFAULT_MAX_AGE_DAYS = 28

_CLAIM_TOKEN = re.compile(
    r"`([A-Za-z0-9_./-]+\.(?:py|sql|yml|yaml|lua|sh)|Dockerfile)`"
)
_STAMP = re.compile(r"@\s*`([0-9a-f]{7,40})`")
_TEST_PATH = re.compile(r"(^|/)(Tests?|tests)/|(^|/)test_[^/]*$|(^|/)conftest\.py$")


class GitError(RuntimeError):
    pass


def _git(repo: str, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", repo, *args],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise GitError(f"git {' '.join(args)}: {proc.stderr.strip()}")
    return proc.stdout


def _git_ok(repo: str, *args: str) -> bool:
    proc = subprocess.run(
        ["git", "-C", repo, *args],
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.returncode == 0


def find_claim_files(repo: str, doc_text: str, doc_path: str) -> list[str]:
    """Tracked, non-test files named in backticks in the document."""
    tracked = _git(repo, "ls-files").splitlines()
    claimed: set[str] = set()
    for token in set(_CLAIM_TOKEN.findall(doc_text)):
        for path in tracked:
            if path == token or path.endswith("/" + token):
                claimed.add(path)
    claimed.discard(doc_path)
    return sorted(p for p in claimed if not _TEST_PATH.search(p))


def parse_stamp(doc_text: str) -> str | None:
    """First `main` @ `<sha>` reference on the Last Updated line."""
    for line in doc_text.splitlines():
        if line.startswith("**Last Updated:**"):
            match = _STAMP.search(line)
            return match.group(1) if match else None
    return None


def revision_entries(repo: str, revisions_dir: str) -> dict[str, str]:
    """Path from the repo root to text, for every tracked revision entry."""
    entries: dict[str, str] = {}
    for path in _git(repo, "ls-files", "--", revisions_dir).splitlines():
        if path.endswith(".md") and os.path.basename(path) != "README.md":
            with open(os.path.join(repo, path), encoding="utf-8") as handle:
                entries[path] = handle.read()
    return entries


def _merged_by_git(repo: str, merge: str, parents: list[str], path: str) -> bool:
    """True when `path` in this merge is exactly what git makes of its two
    parents by itself, so nobody edited it while merging."""
    if len(parents) != 2:
        return False
    proc = subprocess.run(
        ["git", "-C", repo, "merge-tree", "--write-tree", "--no-messages", *parents],
        capture_output=True, text=True, check=False,
    )
    if proc.returncode not in (0, 1):  # 1: a conflict, perhaps in another file
        return False
    tree = proc.stdout.split()[0]
    try:
        return (_git(repo, "rev-parse", f"{tree}:{path}")
                == _git(repo, "rev-parse", f"{merge}:{path}"))
    except GitError:
        return False


def _unrefreshed(repo: str, path: str, refreshes: list[str]) -> str | None:
    """A commit that changed `path` and that no refresh is built on, or None."""
    for commit in _git(
        repo, "rev-list", "HEAD", "--not", *refreshes, "--", path
    ).split():
        parents = _git(repo, "log", "-1", "--format=%P", commit).split()
        if len(parents) < 2 or not _merged_by_git(repo, commit, parents, path):
            return commit
    return None


def check(repo: str, doc_path: str, max_age_days: int,
          revisions_dir: str = DEFAULT_REVISIONS) -> list[str]:
    """Return a list of problems. An empty list means FRESH."""
    problems: list[str] = []
    full = os.path.join(repo, doc_path)
    if not os.path.isfile(full):
        return [f"{doc_path} does not exist"]
    with open(full, encoding="utf-8") as handle:
        doc_text = handle.read()
    entries = revision_entries(repo, revisions_dir)

    # 1 and 2: every stamp is real and reachable, and the newest not too old.
    stamps: list[tuple[str, str]] = []
    on_line = parse_stamp(doc_text)
    if on_line is not None:
        stamps.append((doc_path, on_line))
    for path, text in entries.items():
        match = _STAMP.search(text)
        if match:
            stamps.append((path, match.group(1)))
        else:
            problems.append(
                f"{path} has no verification stamp: it must name the commit "
                "the claims were checked against, as `main` @ `<sha>`"
            )
    if not stamps and not problems:
        problems.append(
            f"no verification stamp: an entry in {revisions_dir}/ must name the "
            "commit the document was checked against, as `main` @ `<sha>`"
        )
    newest: tuple[int, str] | None = None
    for where, stamp in stamps:
        if not _git_ok(repo, "cat-file", "-e", f"{stamp}^{{commit}}"):
            problems.append(
                f"stamp {stamp} in {where} is not a commit in this history (typo, "
                "or a shallow checkout: CI needs fetch-depth 0)"
            )
        elif not _git_ok(repo, "merge-base", "--is-ancestor", stamp, "HEAD"):
            problems.append(f"stamp {stamp} in {where} is not an ancestor of HEAD")
        else:
            stamp_time = int(_git(repo, "log", "-1", "--format=%ct", stamp).strip())
            newest = max(newest or (stamp_time, stamp), (stamp_time, stamp))
    if newest is not None:
        head_time = int(_git(repo, "log", "-1", "--format=%ct", "HEAD").strip())
        age_days = (head_time - newest[0]) // 86400
        if age_days > max_age_days:
            problems.append(
                f"stamp {newest[1]} is {age_days} days older than HEAD "
                f"(limit {max_age_days}): re-verify the document"
            )

    # 3: no claimed file changed without a refresh built on the change. Merges
    # are left out: one that brings two entries together differs from both of
    # its parents, yet nobody re-checked anything in it.
    refreshes = _git(
        repo, "rev-list", "--full-history", "--no-merges", "HEAD", "--",
        doc_path, revisions_dir
    ).split()
    if not refreshes:
        problems.append(f"{doc_path} has no commit in this history")
        return problems
    claim_files = find_claim_files(
        repo, "\n".join([doc_text, *entries.values()]), doc_path
    )
    if claim_files:
        # A file that reads as it did at the latest refresh needs no walk.
        changed = _git(
            repo, "diff", "--name-only", refreshes[0], "HEAD", "--", *claim_files
        ).splitlines()
        for path in sorted(changed):
            commit = _unrefreshed(repo, path, refreshes)
            if commit:
                problems.append(
                    f"{path} changed after {doc_path} was last updated "
                    f"(in {commit[:7]})"
                )
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", default=None, help="repo root (default: cwd's)")
    parser.add_argument("--doc", default=DEFAULT_DOC, help="path from repo root")
    parser.add_argument(
        "--max-age-days", type=int, default=DEFAULT_MAX_AGE_DAYS,
        help="largest allowed gap between the stamp and HEAD, in days",
    )
    args = parser.parse_args(argv)

    repo = args.repo
    if repo is None:
        repo = _git(os.getcwd(), "rev-parse", "--show-toplevel").strip()

    try:
        problems = check(repo, args.doc, args.max_age_days)
    except GitError as exc:
        print(f"STALE\n  cannot read git history: {exc}")
        return 1

    if problems:
        print("STALE")
        for problem in problems:
            print(f"  {problem}")
        print(
            f"Fix: re-check the claims in {args.doc} against the code, correct "
            f"any that changed, and add an entry in {DEFAULT_REVISIONS}/."
        )
        return 1
    print("FRESH")
    return 0


if __name__ == "__main__":
    sys.exit(main())
