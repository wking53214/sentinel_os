"""A lost audit record is never silent (ledger S45-028).

audit_append used to swallow IOError, so a kernel whose audit log could not
be written ran on with no record and no sign of the loss. It now raises
RuntimeError naming the record and the path, and a run_cycle that cannot
record its step stops there.

The audit key and log path are read once, when ``sage_k.kernel`` is
imported, so each case runs in a fresh interpreter with a controlled
environment, as in test_audit_key.py.
"""

import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]  # the sentinel_os directory, which contains sage_k/
KEY = "a-unique-secret-for-the-write-failure-tests"


def run_kernel(code, log_path):
    env = {k: v for k, v in os.environ.items() if not k.startswith("FORTRESS_")}
    env.update(FORTRESS_AUDIT_KEY=KEY, FORTRESS_AUDIT_LOG=str(log_path))
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=120,
    )


def test_an_unwritable_audit_log_raises_instead_of_passing(tmp_path):
    log = tmp_path / "no-such-directory" / "audit.log"
    result = run_kernel("import sage_k.kernel as k; k.audit_append('probe', {'n': 1}); print('ran on')", log)
    assert result.returncode != 0
    assert "ran on" not in result.stdout
    assert "RuntimeError" in result.stderr and "Audit Exception" in result.stderr
    assert "'probe'" in result.stderr and str(log) in result.stderr
    assert not log.exists()


def test_the_original_os_error_is_kept_as_the_cause(tmp_path):
    log = tmp_path / "a-directory-not-a-file"
    log.mkdir()
    code = (
        "import sage_k.kernel as k\n"
        "try:\n"
        "    k.audit_append('probe', {'n': 1})\n"
        "except RuntimeError as e:\n"
        "    print(type(e.__cause__).__name__, isinstance(e.__cause__, OSError))\n"
    )
    result = run_kernel(code, log)
    assert result.returncode == 0, result.stderr
    assert result.stdout.split()[-1] == "True"


def test_a_run_cycle_that_cannot_record_its_step_stops(tmp_path):
    log = tmp_path / "no-such-directory" / "audit.log"
    code = (
        "from sage_k.kernel import Fortress\n"
        "Fortress(operational_seed=1).run_cycle()\n"
        "print('cycle completed')\n"
    )
    result = run_kernel(code, log)
    assert result.returncode != 0
    assert "cycle completed" not in result.stdout
    assert "Audit Exception" in result.stderr and "'action_enforced'" in result.stderr


def test_a_writable_audit_log_still_records_every_step(tmp_path):
    log = tmp_path / "audit.log"
    code = "from sage_k.kernel import Fortress\nFortress(operational_seed=1).run_cycle()\nprint('cycle completed')\n"
    result = run_kernel(code, log)
    assert result.returncode == 0, result.stderr
    assert "cycle completed" in result.stdout
    assert len(log.read_text().splitlines()) == 60
