"""Two lists that may only shrink: test skips, and test hooks in production code.

A skipped test is a check that did not run, and a switch in a production
module that exists so a test (or a developer) can change what the module
does is a switch an operator can also flip. Both exist in this repository
today. This test does not remove them. It records every one in a baseline
(Tests/fixtures/repository_ratchet_baseline.json) and fails on any that is
not recorded, so a new one has to be added to the baseline in the open,
where a reviewer sees it. A recorded one that has been removed also fails,
with a request to delete its row, so the lists can only shrink.

Same shape as Tests/test_governance_hardcode_ratchet.py. Occurrences are
counted per (file, line text), so a second copy of a recorded line in the
same file is new.

Skip sites are scanned in every Python file under sentinel_os/ and tools/.
Hooks are scanned in the files that are not tests. The scan looks for the
ways each has been written here before; it is a net, not a proof.
"""
import json
import os
import re
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = os.path.dirname(ROOT)
SCANNED = (ROOT, os.path.join(REPO, "tools"))
BASELINE = os.path.join(ROOT, "Tests", "fixtures", "repository_ratchet_baseline.json")
SKIP_DIRS = {".git", "__pycache__", ".pytest_cache", "venv", ".venv", "node_modules"}
THIS_FILE = os.path.relpath(os.path.abspath(__file__), REPO).replace(os.sep, "/")

SKIP_SITE = re.compile(
    r"pytest\.skip\(|pytest\.mark\.skip|pytest\.importorskip\(|pytest\.xfail\(|"
    r"pytest\.mark\.xfail|unittest\.skip|\bSkipTest\b")

# An environment-style name, quoted: at least two words joined by "_".
_ENV_NAME = re.compile(r"""["']([A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+)["']""")
_HOOK_WORDS = {"TEST", "TESTING", "PYTEST", "SKIP", "ONEROW", "CORRUPT", "FAULT",
               "INJECT", "CHAOS", "FAKE", "MOCK"}
_OVERRIDE_WORDS = {"OVERRIDE", "BYPASS", "INSECURE", "UNSAFE", "DISABLE"}
_TEST_AWARE = re.compile(r"""["']pytest["']\s+in\s+sys\.modules|unittest\.mock|^\s*import\s+mock\b""")


def _is_test_file(rel):
    name = rel.rsplit("/", 1)[-1]
    return "/Tests/" in f"/{rel}" or name.startswith("test_") or name == "conftest.py"


def _hook_rules(code):
    rules = []
    for name in _ENV_NAME.findall(code):
        words = set(name.split("_"))
        if words & _HOOK_WORDS:
            rules.append("test or fault-injection switch")
        if words & _OVERRIDE_WORDS:
            rules.append("override switch")
    if _TEST_AWARE.search(code):
        rules.append("production code that knows it is under test")
    return rules


def _python_files():
    for top in SCANNED:
        for dirpath, dirnames, filenames in os.walk(top):
            dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
            for name in sorted(filenames):
                if name.endswith(".py"):
                    full = os.path.join(dirpath, name)
                    rel = os.path.relpath(full, REPO).replace(os.sep, "/")
                    if rel != THIS_FILE:
                        yield full, rel


def _scan():
    skips, hooks = [], []
    for full, rel in _python_files():
        try:
            with open(full, encoding="utf-8") as fh:
                lines = fh.read().splitlines()
        except (UnicodeDecodeError, OSError):
            continue
        production = not _is_test_file(rel)
        for line in lines:
            code = line.split("#", 1)[0]
            if SKIP_SITE.search(code):
                skips.append({"file": rel, "line": line.strip()})
            if production:
                for rule in _hook_rules(code):
                    hooks.append({"file": rel, "rule": rule, "line": line.strip()})
    return skips, hooks


def _counts(occurrences, fields):
    return Counter(tuple(o[f] for f in fields) for o in occurrences)


def _compare(found, recorded, fields):
    found_n, recorded_n = _counts(found, fields), _counts(recorded, fields)
    new = sorted((found_n - recorded_n).elements())
    fixed = sorted((recorded_n - found_n).elements())
    return new, fixed


def _show(rows):
    return "\n".join("  " + ": ".join(row) for row in rows)


def _baseline():
    with open(BASELINE, encoding="utf-8") as fh:
        return json.load(fh)


def test_no_new_skip_sites():
    new, fixed = _compare(_scan()[0], _baseline()["skip_sites"], ("file", "line"))
    assert not new, (
        "A skipped test is a check that did not run. New skip sites (make the "
        "test run, or record the site in the baseline where a reviewer will "
        "see it):\n" + _show(new))
    assert not fixed, (
        "These recorded skip sites are gone. Delete them from "
        "Tests/fixtures/repository_ratchet_baseline.json:\n" + _show(fixed))


def test_no_new_test_hooks_in_production_modules():
    new, fixed = _compare(_scan()[1], _baseline()["production_hooks"],
                          ("file", "rule", "line"))
    assert not new, (
        "A switch in production code for tests or development is a switch an "
        "operator can flip. New ones (move it into the test, or record it in "
        "the baseline where a reviewer will see it):\n" + _show(new))
    assert not fixed, (
        "These recorded hooks are gone. Delete them from "
        "Tests/fixtures/repository_ratchet_baseline.json:\n" + _show(fixed))


def test_a_second_copy_of_a_recorded_line_is_new():
    recorded = [{"file": "a.py", "line": "pytest.skip('x')"}]
    found = recorded * 2
    new, fixed = _compare(found, recorded, ("file", "line"))
    assert new == [("a.py", "pytest.skip('x')")] and fixed == []
    new, fixed = _compare([], recorded, ("file", "line"))
    assert new == [] and fixed == [("a.py", "pytest.skip('x')")]


def test_the_scans_catch_each_kind():
    skip_lines = [
        'pytest.skip("no database")',
        "pytestmark = pytest.mark.skipif(not _pg_available(), reason='x')",
        "@pytest.mark.skip(reason='later')",
        'dit = pytest.importorskip("dit")',
        "@pytest.mark.xfail(strict=False)",
        'pytest.xfail("known")',
        "@unittest.skip('later')",
        "raise unittest.SkipTest('later')",
    ]
    for line in skip_lines:
        assert SKIP_SITE.search(line), line
    assert not SKIP_SITE.search("skip_sids = set()")

    hook_lines = {
        'if os.environ.pop("TWIN_SYNC_CORRUPT_ONCE", None):': "test or fault-injection switch",
        'one_row = os.environ.get("TWIN_SHIPPER_ONEROW") == "1"': "test or fault-injection switch",
        'if os.getenv("APP_TESTING"):': "test or fault-injection switch",
        "if os.environ.get('PYTEST_CURRENT_TEST'):": "test or fault-injection switch",
        'ENV_DEV_OVERRIDE = "ICEBERG_LEDGER_ATTESTATION_DEV_OVERRIDE"': "override switch",
        'if "pytest" in sys.modules:': "production code that knows it is under test",
        "from unittest.mock import patch": "production code that knows it is under test",
    }
    for line, rule in hook_lines.items():
        assert rule in _hook_rules(line), line
    for clean in ('ENV_KEY = "ICEBERG_LEDGER_ATTESTATION_KEY"',
                  'if value not in {"CONCUR", "OVERRIDE", "ESCALATE"}:',
                  'Rejection("ROOT_NOT_ATTESTED", str(exc))',
                  'host = os.environ.get("POSTGRES_HOST", "localhost")'):
        assert _hook_rules(clean) == [], clean

    assert _is_test_file("sentinel_os/Tests/test_x.py")
    assert _is_test_file("sentinel_os/test_worker_bad_input.py")
    assert _is_test_file("sentinel_os/Tests/conftest.py")
    assert not _is_test_file("sentinel_os/twin_shipper.py")
    assert not _is_test_file("tools/verify_receipts.py")
