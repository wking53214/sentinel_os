"""
test_code_hash_scope -- the code hash covers the files that make the approve or refuse call,
and a file it cannot read stops the binding.

It used to cover the cassette, its schema and the lens code, and not the governor, the
harness, the issue count or the conservation boundary; and a covered file that failed to
import was hashed as a fixed note, so its later edits never moved the hash.

Each case edits a copy of the kernel in a temporary folder and hashes it in a process of its
own. The last two bind on a live Postgres (PG_CONFIG in Tests/conftest.py).
"""

import compileall
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import cassette_forensics
import governance_harness
import sentinel_worker
from cassette_forensics import _GOVERNANCE_CODE_MODULES, CodeHashError
from cassettes.mortgage_cassette import MortgageCassette
from Tests.test_anchor_guard import world  # noqa: F401  (fixture)
from Tests.test_signed_decisions import _CONFIG

KERNEL = Path(__file__).resolve().parents[1]
DECIDING = ("governance_decider", "governor_injection_defense", "governance_harness",
            "issue_count", "conservation.boundary")
PROBE = """
import sys
sys.path.insert(0, sys.argv[1])
for name in sys.argv[2:]:
    __import__(name)
from cassette_forensics import compute_cassette_code_hash
from cassettes.mortgage_cassette import MortgageCassette
print(compute_cassette_code_hash(MortgageCassette()))
"""


def _path(root, module):
    return root.joinpath(*module.split(".")).with_suffix(".py")


@pytest.fixture
def kernel(tmp_path):
    root = tmp_path / "kernel"
    shutil.copytree(KERNEL, root, ignore=shutil.ignore_patterns(
        "Tests", "test_*", "__pycache__", "*.json", "*.jsonl", "docs", "ledger_data"))
    return root


def _hash(root, *imported):
    return subprocess.run([sys.executable, "-c", PROBE, str(root), *imported], cwd=root,
                          capture_output=True, text=True, timeout=120)


def _compiled_only(root, module):
    source = _path(root, module)
    assert compileall.compile_file(str(source), legacy=True, quiet=1)
    source.unlink()


def test_the_deciding_files_are_covered():
    assert set(DECIDING) <= set(_GOVERNANCE_CODE_MODULES)
    assert cassette_forensics.CODE_HASH_SCOPE == 2


def test_every_covered_module_is_a_file_of_the_kernel():
    for module in _GOVERNANCE_CODE_MODULES:
        assert _path(KERNEL, module).is_file(), module


def test_an_edit_to_any_deciding_file_moves_the_hash(kernel):
    seen = {_hash(kernel).stdout}
    for module in DECIDING:
        path = _path(kernel, module)
        path.write_text(path.read_text(encoding="utf-8") + "\n# one word\n", encoding="utf-8")
        result = _hash(kernel)
        assert result.returncode == 0, result.stderr
        assert result.stdout not in seen, module
        seen.add(result.stdout)


@pytest.mark.parametrize("module", ["contract_attestation", "governance_decider",
                                    "conservation.boundary"])
@pytest.mark.parametrize("break_it", [lambda root, m: _path(root, m).unlink(), _compiled_only])
def test_a_covered_file_without_readable_source_is_refused(kernel, module, break_it):
    break_it(kernel, module)
    result = _hash(kernel)
    assert result.returncode != 0 and not result.stdout
    assert f"CodeHashError: the source of {module} cannot be read" in result.stderr


def test_a_compiled_only_cassette_is_refused(kernel):
    _compiled_only(kernel, "cassettes.mortgage_cassette")
    result = _hash(kernel)
    assert result.returncode != 0 and "has no readable source file" in result.stderr


def test_a_covered_module_loaded_from_somewhere_else_is_refused(kernel, tmp_path):
    other = tmp_path / "other"
    other.mkdir()
    shutil.copy(_path(kernel, "episode"), other / "elsewhere.py")
    probe = ("import sys, importlib.util as u\n"
             "s = u.spec_from_file_location('contract_attestation', sys.argv.pop())\n"
             "sys.modules['contract_attestation'] = u.module_from_spec(s)\n" + PROBE)
    result = subprocess.run(
        [sys.executable, "-c", probe, str(kernel), str(other / "elsewhere.py")], cwd=kernel,
        capture_output=True, text=True, timeout=120)
    assert result.returncode != 0 and "Nothing is bound until they are the same" in result.stderr


def test_a_covered_file_that_does_not_import_still_counts(kernel):
    """Its text is what is hashed, so a missing library cannot freeze it."""
    path = _path(kernel, "contract_attestation")
    path.write_text("import no_such_library\n", encoding="utf-8")
    first = _hash(kernel)
    path.write_text("import no_such_library  # edited\n", encoding="utf-8")
    second = _hash(kernel)
    assert first.returncode == second.returncode == 0
    assert first.stdout != second.stdout


def test_the_worker_counts_with_the_covered_rule(monkeypatch):
    monkeypatch.setattr(sentinel_worker, "count_issues", lambda cassette, episode: 41)
    _, count = sentinel_worker._payload_to_episode(MortgageCassette(), {
        "episode_id": "C-1", "requested": {"amount": 1.0}, "actual": {"amount": 1.0}})
    assert count == 41


def _harness(open_ledger):
    return governance_harness.GovernanceHarness(
        {**_CONFIG, "postgres_db": open_ledger.dbname}, MortgageCassette())


def test_an_edited_governor_is_refused_under_the_same_label(world, kernel, monkeypatch):  # noqa: F811
    open_ledger, run, _ = world
    _harness(open_ledger).shutdown()
    path = _path(kernel, "governance_decider")
    path.write_text(path.read_text(encoding="utf-8").replace("safe", "sound", 1), encoding="utf-8")
    edited = _hash(kernel).stdout.strip()
    monkeypatch.setattr(governance_harness, "compute_cassette_code_hash", lambda cassette: edited)
    with pytest.raises(ValueError, match="binding conflict"):
        _harness(open_ledger)


def test_nothing_is_bound_when_a_covered_file_is_unreadable(world, monkeypatch):  # noqa: F811
    open_ledger, run, _ = world
    monkeypatch.setattr(cassette_forensics, "_GOVERNANCE_CODE_MODULES",
                        _GOVERNANCE_CODE_MODULES + ("not_there",))
    with pytest.raises(CodeHashError, match="not_there cannot be read"):
        _harness(open_ledger)
    assert run("SELECT count(*) FROM ledger_entries WHERE record_kind = 'cassette_binding'")[0][0] == 0
