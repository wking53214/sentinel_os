"""The key that sends a case cannot also say a human agreed with it.

Every key in ICEBERG_API_KEYS used to open both doors, so the loan system could submit a case and then record a CONCUR
on it, signed as what a person did (docs/assurance/EVIDENCE_TRUST_REPORT.md, T10 and T13).

The ingress runs as a process of its own, with the settings a deployment gives it, and is asked over HTTP. The reviews
are written to a real PostgreSQL ledger.
"""
import os
import secrets
import socket
import subprocess
import sys
import time

import httpx
import pytest

from Tests.test_human_review_endpoints_e2e import (  # noqa: F401  (fixture)
    REVIEWER_NAME, _selection_count, _write_real_decision, review)

_APP = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ALICE, LOANS = "a-" + secrets.token_hex(12), "l-" + secrets.token_hex(12)
CASE = {"episode_id": "RK-1", "requested": {"amount": 1.0}, "actual": {"amount": 1.0},
        "outcome_reasons": ["reduced based on updated appraisal value on file"]}


def _environment(port, **settings):
    """No Redis listens at this address, so a submission that is let in ends as 503 and one that is not as 403."""
    kept = {k: v for k, v in os.environ.items() if not k.startswith(("ICEBERG_", "FORTRESS_", "TRANSMISSION_"))}
    return {**kept, "INGRESS_PORT": str(port), "INGRESS_HOST": "127.0.0.1", "ICEBERG_REQUIRE_API_KEYS": "true",
            "TRANSMISSION_REDIS_URL": "redis://127.0.0.1:1/0", "ICEBERG_API_KEYS": f"{ALICE}:alice,{LOANS}:loan-system",
            **settings}


@pytest.fixture
def ingress():
    started = []

    def start(**settings):
        with socket.socket() as free:
            free.bind(("127.0.0.1", 0))
            port = free.getsockname()[1]
        started.append(subprocess.Popen([sys.executable, "api_server_v2.py"], cwd=_APP, env=_environment(port, **settings),
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        client = httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=10, trust_env=False)
        for _ in range(150):
            try:
                client.get("/health")
                return client
            except httpx.TransportError:
                time.sleep(0.1)
        raise AssertionError("the ingress did not come up")
    yield start
    for process in started:
        process.terminate()
        process.wait(timeout=10)


def _submit(client, key, route="/submit-decision"):
    return client.post(route, json=CASE, headers={"X-API-Key": key})


def _review(client, key):
    return client.post("/governance/decisions/1/human-selection", json={"human_selection": "CONCUR"},
                       headers={"X-API-Key": key})


@pytest.mark.parametrize("profile", ["production", "test"])
def test_a_key_opens_one_door_and_not_both(ingress, profile):
    client = ingress(ICEBERG_REVIEWERS="alice", FORTRESS_ENV=profile)
    refused = _review(client, LOANS)
    assert (refused.status_code, refused.json()["detail"]) == (403, "not_a_reviewers_key")
    for route in ("/submit-decision", "/submit-mortgage-decision", "/submit-call"):
        refused = _submit(client, ALICE, route)
        assert (refused.status_code, refused.json()["detail"]) == (403, "a_reviewers_key_submits_nothing"), route
    assert _submit(client, LOANS).status_code not in (401, 403)
    assert _review(client, ALICE).status_code not in (401, 403), "it gets as far as the ledger, which is not here"


def test_production_takes_no_review_until_somebody_is_named(ingress):
    client = ingress(FORTRESS_ENV="production")
    for key in (ALICE, LOANS):
        assert _review(client, key).json()["detail"] == "not_a_reviewers_key"
    assert _submit(client, LOANS).status_code not in (401, 403)


def test_a_misspelt_reviewer_stops_the_start():
    done = subprocess.run([sys.executable, "api_server_v2.py"], cwd=_APP, capture_output=True, text=True, timeout=60,
                          env=_environment(1, ICEBERG_REVIEWERS="alcie", FORTRESS_ENV="production"))
    assert done.returncode != 0 and "ICEBERG_REVIEWERS names alcie" in done.stderr


def test_what_a_reviewer_says_reaches_the_ledger_and_what_another_key_says_does_not(
        review, test_ledger, monkeypatch):  # noqa: F811
    decision_id, decision_hash = _write_real_decision(test_ledger)
    route = f"/governance/decisions/{decision_id}/human-selection"
    monkeypatch.setenv("ICEBERG_REVIEWERS", "somebody-else")
    assert review.post(route, json={"human_selection": "CONCUR"}).status_code == 403
    assert _selection_count(test_ledger) == 0
    monkeypatch.setenv("ICEBERG_REVIEWERS", REVIEWER_NAME)
    assert review.post(route, json={"human_selection": "OVERRIDE"}).status_code == 201
    assert [s["selected_by"] for s in test_ledger.get_human_selections(decision_hash)] == [REVIEWER_NAME]
