"""No generated development API key in production (ledger S15-033).

With no ICEBERG_API_KEYS, APIKeyManager generates a development key and
prints it. Under FORTRESS_ENV=production (the repo's production switch, the
one sage_k/kernel.py and sage_k/gsa_adapter.py read) it now refuses to
start instead. Outside production nothing changes.

api_key_auth builds its manager when it is first imported, and the API
suites rely on being first to import it (see the note in
test_human_review_endpoints_e2e.py), so every case here runs in a fresh
interpreter and this process never imports the module.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

KERNEL_DIR = Path(__file__).resolve().parents[1]
GENERATED = "Generated development key"
REFUSAL = "FORTRESS_ENV=production"


def run(code="import api_key_auth", **env_overrides):
    """Run ``code`` from the kernel directory. A value of None removes that variable."""
    env = {k: v for k, v in os.environ.items()
           if k not in ("FORTRESS_ENV", "ICEBERG_API_KEYS", "ICEBERG_REQUIRE_API_KEYS")}
    for name, value in env_overrides.items():
        if value is None:
            env.pop(name, None)
        else:
            env[name] = value
    return subprocess.run([sys.executable, "-c", code], cwd=KERNEL_DIR, env=env,
                          capture_output=True, text=True, timeout=120)


@pytest.mark.parametrize("keys", [None, ""])
def test_production_with_no_keys_refuses_to_start(keys):
    result = run(FORTRESS_ENV="production", ICEBERG_API_KEYS=keys)
    assert result.returncode != 0
    assert "RuntimeError" in result.stderr and REFUSAL in result.stderr
    assert GENERATED not in result.stdout and "icebergkey_" not in result.stdout


def test_production_refusal_also_stops_the_ingress_import():
    """api_server_v2 imports api_key_auth at module level, so the ingress
    does not start either."""
    result = run("import api_server_v2", FORTRESS_ENV="production")
    assert result.returncode != 0
    assert REFUSAL in result.stderr
    assert "icebergkey_" not in result.stdout


def test_production_with_configured_keys_starts():
    code = "import api_key_auth as a; print(sorted(a.api_key_manager.keys))"
    result = run(code, FORTRESS_ENV="production", ICEBERG_API_KEYS="k-one:alice,k-two:bob")
    assert result.returncode == 0, result.stderr
    assert "['k-one', 'k-two']" in result.stdout
    assert GENERATED not in result.stdout


@pytest.mark.parametrize("environment_name", [None, "development", "staging", "Production"])
def test_outside_production_a_development_key_is_still_generated(environment_name):
    """Only exactly `production` is gated, as in sage_k."""
    code = "import api_key_auth as a; print('names', [v['name'] for v in a.api_key_manager.keys.values()])"
    result = run(code, FORTRESS_ENV=environment_name)
    assert result.returncode == 0, result.stderr
    assert GENERATED in result.stdout and "ICEBERG_API_KEYS=icebergkey_" in result.stdout
    assert "names ['development']" in result.stdout


def test_require_flag_still_refuses_outside_production():
    result = run(ICEBERG_REQUIRE_API_KEYS="true")
    assert result.returncode != 0
    assert "ICEBERG_REQUIRE_API_KEYS=true" in result.stderr
