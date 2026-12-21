"""Proves the skip guard in conftest.py fails a run that skips a test.

Each case runs a separate pytest process on a throwaway test file in a temp
directory, with this repo's conftest.py loaded as a plugin (`-p conftest`), so
the real guard and its real SKIP_ALLOWLIST are exercised, not copies. The
control case shows a clean run still exits 0, so the failure is the skip.

The skip and xfail lines below are text written to the throwaway file; they
run only in the child process and skip nothing in this suite. They are
recorded in Tests/fixtures/repository_ratchet_baseline.json, because
Tests/test_repository_ratchets.py reads every line that looks like a skip.
"""

import importlib.util
import os
import subprocess
import sys
import textwrap

_CODE_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _run(tmp_path, body, file_name="test_probe.py"):
    test_file = tmp_path / file_name
    test_file.write_text(textwrap.dedent(body))
    env = dict(os.environ)
    env["PYTHONPATH"] = _CODE_ROOT
    env.pop("PYTEST_ADDOPTS", None)
    return subprocess.run(
        [sys.executable, "-m", "pytest", str(test_file), "-p", "conftest",
         "-p", "no:cacheprovider", "--rootdir", str(tmp_path), "-q"],
        cwd=str(tmp_path), env=env, capture_output=True, text=True,
        timeout=120,
    )


def test_clean_run_still_passes(tmp_path):
    result = _run(tmp_path, """
        def test_ok():
            assert True
    """)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "tests that declined to run" not in result.stdout


def test_skip_call_fails_the_run(tmp_path):
    result = _run(tmp_path, """
        import pytest

        def test_ok():
            assert True

        def test_declines():
            pytest.skip("probe skip")
    """)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "tests that declined to run" in result.stdout
    assert "test_declines" in result.stdout
    assert "probe skip" in result.stdout


def test_skipif_marker_fails_the_run(tmp_path):
    result = _run(tmp_path, """
        import pytest

        @pytest.mark.skipif(True, reason="probe skipif")
        def test_declines():
            assert True
    """)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "probe skipif" in result.stdout


def test_xpass_fails_the_run(tmp_path):
    result = _run(tmp_path, """
        import pytest

        @pytest.mark.xfail(reason="probe xfail")
        def test_now_passes():
            assert True
    """)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "XPASS" in result.stdout


def test_allowlisted_test_with_its_listed_reason_does_not_fail(tmp_path):
    result = _run(tmp_path, """
        import pytest

        def test_acs_national_totals_are_real_and_plausible():
            pytest.skip("CENSUS_API_KEY not set, or Census geocoding/ACS services unreachable")
    """, file_name="test_bisg_estimator_live.py")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "skips on the reviewed allowlist" in result.stdout


def test_allowlisted_test_skipping_for_another_reason_fails(tmp_path):
    result = _run(tmp_path, """
        import pytest

        def test_acs_national_totals_are_real_and_plausible():
            pytest.skip("some other reason")
    """, file_name="test_bisg_estimator_live.py")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "some other reason" in result.stdout


def test_the_deterministic_bisg_tests_are_not_on_the_allowlist():
    # Loaded under its own name: "conftest" in sys.modules may be Tests/conftest.py.
    spec = importlib.util.spec_from_file_location(
        "_root_conftest_for_skip_guard", os.path.join(_CODE_ROOT, "conftest.py"))
    root_conftest = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(root_conftest)
    keys = root_conftest.SKIP_ALLOWLIST
    assert not any(key.startswith("test_bisg_estimator.py") for key in keys)
    assert all(key.startswith("test_bisg_estimator_live.py::") for key in keys)
    assert len(keys) == 6
