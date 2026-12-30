"""The container is wired to the production switch the code reads.

The code's one production switch is FORTRESS_ENV=production (api_key_auth,
the ledger and sage_k read it). The Dockerfile used to set ICEBERG_ENV, a name
nothing reads, so a bare `docker run` of the image started the ingress with no
API-key guard and printed a generated development key. These tests read the
Dockerfile and docker-compose.yml as shipped and prove their own settings turn
the guard on, so a rename on either side fails here.
"""

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

KERNEL_DIR = Path(__file__).resolve().parents[1]
DOCKERFILE = KERNEL_DIR / "Dockerfile"
COMPOSE = KERNEL_DIR / "docker-compose.yml"


def _image_env():
    """The ENV pairs the Dockerfile bakes into the image, as a dict."""
    pairs = {}
    for line in DOCKERFILE.read_text(encoding="utf-8").splitlines():
        match = re.match(r"^\s*ENV\s+([A-Za-z_][A-Za-z0-9_]*)[= ](.*)$", line)
        if match:
            pairs[match.group(1)] = match.group(2).strip().strip('"')
    return pairs


def test_image_sets_the_switch_the_code_reads():
    assert _image_env().get("FORTRESS_ENV") == "production"


def test_image_does_not_set_the_unread_name():
    """ICEBERG_ENV is read by no code. Keeping it would look like a switch."""
    assert "ICEBERG_ENV" not in _image_env()


@pytest.mark.parametrize("service", ["ingress", "worker"])
def test_compose_states_the_switch_for_each_governed_service(service):
    compose = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    environment = compose["services"][service]["environment"]
    assert str(environment.get("FORTRESS_ENV")) == "production"


def test_compose_keeps_the_queue_on_disk():
    """A job the ingress accepted exists only in Redis until the ledger has its row."""
    compose = yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))
    redis = compose["services"]["redis"]
    command = " ".join(redis["command"])
    assert "--appendonly yes" in command and "--appendfsync always" in command
    assert redis["volumes"] == ["queue_data:/data"] and "queue_data" in compose["volumes"]


def test_image_defaults_refuse_to_start_the_ingress_without_keys():
    """Start the ingress with exactly the environment the image bakes in and no
    API keys, as a bare `docker run` would. It must refuse, and print no key."""
    env = {k: v for k, v in os.environ.items()
           if k not in ("FORTRESS_ENV", "ICEBERG_API_KEYS", "ICEBERG_REQUIRE_API_KEYS")}
    env.update(_image_env())
    result = subprocess.run([sys.executable, "-c", "import api_server_v2"],
                            cwd=KERNEL_DIR, env=env, capture_output=True,
                            text=True, timeout=120)
    assert result.returncode != 0
    assert "FORTRESS_ENV=production" in result.stderr
    assert "icebergkey_" not in result.stdout
