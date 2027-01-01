"""The CI workflow keeps a job that builds and runs the container image.

Tests/test_production_switch_wired.py reads the Dockerfile as text. The
`container` job in .github/workflows/tests.yml builds the image and runs it,
which is the only check that its dependencies install and that a bare
`docker run` refuses to start without API keys. This test fails if that job,
or one of its checks, is removed or renamed away.
"""
from pathlib import Path

import yaml

WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "tests.yml"


def _container_steps_text():
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert "container" in workflow["jobs"], "the container job is missing from tests.yml"
    steps = workflow["jobs"]["container"]["steps"]
    return "\n".join(step.get("run", "") for step in steps)


def test_the_container_job_builds_the_image_from_the_shipped_dockerfile():
    assert "docker build" in _container_steps_text()
    assert "sentinel_os" in _container_steps_text()


def test_the_container_job_checks_the_bare_run_and_the_baked_switch():
    text = _container_steps_text()
    assert "FORTRESS_ENV=production" in text
    assert "icebergkey_" in text
    assert "docker run --rm sentinel-os-ci" in text
    assert "import api_server_v2" in text


def test_the_container_job_runs_the_compose_boundary_check():
    assert "sentinel_os/scripts/check_compose_boundary.sh" in _container_steps_text()
