"""test_queue_identity_converter.py -- live regression lock for F-J:
the ingress (api_server_v2.py) and worker (sentinel_worker.py) used to
have two INDEPENDENT queue-identity settings that had to be manually
kept in sync (TRANSMISSION_NAMESPACE vs --queue-name/SENTINEL_QUEUE_NAME).
With stock defaults on both sides they silently pointed at different
Redis key prefixes -- a submitted job sat at 'pending' forever, the
worker polled an empty keyspace, and nothing anywhere raised an error.

This suite runs both processes together for real (not the Drainer
test_api_server_v2.py otherwise uses) and proves:
  1. Stock defaults, nothing configured beyond the Redis URL, resolve
     to the SAME prefix on both sides and a submitted job actually
     completes -- this is the converter fix itself, proven live.
  2. The shared SENTINEL_QUEUE_ID override still keeps both sides
     aligned when set to a non-default value.
  3. TRANSMISSION_NAMESPACE remains a working escape hatch for direct
     ingress-side control.

This is queue-IDENTITY plumbing, domain-agnostic by construction --
which prefix a job lands on has nothing to do with what the job
governs. Submits through POST /submit-mortgage-decision (2026-08-07:
sentinel_worker.py's default worker governs MortgageCassette decisions
via GovernanceHarness now, not Twilio calls via IcebergProductionHarness
-- see sentinel_worker.py's module docstring) rather than /submit-call,
so a submitted job actually reaches "done" against the worker these
tests spawn for real, same as before the re-point.

Run:  python3 -m pytest test_queue_identity_converter.py -v -s
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
import uuid

import httpx
import redis

from governance.ledger_postgres import PostgreSQLLedger

BUILD_DIR = os.path.dirname(os.path.abspath(__file__))
REDIS_URL = "redis://localhost:6379/0"
INGRESS_PORT = 8220


def wait_for(fn, timeout=15.0, interval=0.1, desc="condition"):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        try:
            out = fn()
            if out:
                return out
        except Exception as exc:  # noqa: BLE001
            last = exc
        time.sleep(interval)
    raise TimeoutError(f"timed out waiting for {desc} (last error: {last})")


def random_job_id() -> str:
    return f"QIC{uuid.uuid4().hex}"


def _flush(prefix: str):
    r = redis.from_url(REDIS_URL)
    keys = list(r.scan_iter(match=f"{prefix}:*"))
    if keys:
        r.delete(*keys)


def _spawn(cmd, env_extra, logname):
    env = os.environ.copy()
    env.update(env_extra)
    logf = open(os.path.join(BUILD_DIR, logname), "w")
    return subprocess.Popen(cmd, cwd=BUILD_DIR, env=env, stdout=logf,
                            stderr=subprocess.STDOUT, text=True)


def _provision_ledger():
    """The worker takes no owner login and sets nothing up; this does, first.
    CI's test Postgres role, and the dev containers', use the password "iceberg"."""
    PostgreSQLLedger.provision(
        host="localhost", port=5432, dbname="iceberg", user="iceberg",
        password=os.environ.get("POSTGRES_PASSWORD") or "iceberg",
        runtime_user=os.environ["ICEBERG_LEDGER_RUNTIME_USER"],
        runtime_password=os.environ["ICEBERG_LEDGER_RUNTIME_PASSWORD"])


def _run_pair_and_submit(ingress_env: dict, worker_env: dict, port: int,
                          timeout_s: float = 8.0) -> str:
    """Spawn a real ingress + real worker with the given env, submit one
    real governed call, and return its final polled status."""
    ingress_env = {**{"TRANSMISSION_REDIS_URL": REDIS_URL, "PYTHONPATH": BUILD_DIR}, **ingress_env}
    _provision_ledger()
    worker_env = {
        **{
            "SENTINEL_REDIS_URL": REDIS_URL,
            "PYTHONPATH": BUILD_DIR,
        },
        **worker_env,
    }

    ingress_proc = _spawn(
        [sys.executable, "-m", "uvicorn", "api_server_v2:app",
         "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
        ingress_env, f"qic_ingress_{port}.log",
    )
    worker_proc = _spawn(
        [sys.executable, "sentinel_worker.py", "--worker-id", f"qic-{port}"],
        worker_env, f"qic_worker_{port}.log",
    )
    try:
        wait_for(lambda: httpx.get(f"http://127.0.0.1:{port}/health", timeout=1.0).status_code == 200,
                 desc=f"ingress /health on :{port}")
        episode_id = random_job_id()
        with httpx.Client(timeout=5.0) as c:
            # 1 requested-vs-actual mismatch with a substantive reason
            # on file -- >= MortgageCassette's governance_trigger (1),
            # so this is a real governed decision, not just a queue
            # round trip.
            r = c.post(f"http://127.0.0.1:{port}/submit-mortgage-decision",
                      json={"episode_id": episode_id, "requested": {"amount": 300000.0},
                            "events": [{"event_id": f"{episode_id}:decision", "episode_id": episode_id,
                                        "domain": "mortgage", "kind": "decision_observed",
                                        "occurred_at": 1000.0, "observed_at": 1001.0,
                                        "source": "loan_system", "provenance": "verified",
                                        "fields": {"amount": 250000.0}}],
                            "outcome_reasons": ["reduced based on updated appraisal value on file"]})
            assert r.status_code == 202, f"submit failed: {r.status_code} {r.text}"

            deadline = time.monotonic() + timeout_s
            last_status = None
            while time.monotonic() < deadline:
                jr = c.get(f"http://127.0.0.1:{port}/job/{episode_id}")
                last_status = jr.json().get("status")
                if last_status == "done":
                    break
                time.sleep(0.2)
        return last_status
    finally:
        ingress_proc.terminate()
        worker_proc.terminate()
        try:
            ingress_proc.wait(timeout=5)
            worker_proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            ingress_proc.kill()
            worker_proc.kill()


def test_stock_defaults_resolve_to_same_prefix_and_job_completes():
    """THE regression this file exists to prevent: nothing configured on
    either side beyond the Redis URL. Before the converter fix, this
    left the ingress on 'tq' and the worker on 'sq:v12' -- a job would
    sit at 'pending' forever. After the fix, both derive 'sq:v12' from
    the same default and the job must actually complete."""
    _flush("tq")
    _flush("sq:v12")
    status = _run_pair_and_submit(ingress_env={}, worker_env={}, port=INGRESS_PORT)
    assert status == "done", (
        f"stock-default ingress/worker pair did not complete a job "
        f"(got status={status!r}) -- the queue-identity converter may "
        f"have regressed"
    )


def test_shared_queue_id_override_keeps_both_sides_aligned():
    """A non-default SENTINEL_QUEUE_ID set on BOTH processes (the
    supported way to run a second, isolated queue) must still resolve
    both sides to the same prefix."""
    _flush("sq:qic_custom")
    status = _run_pair_and_submit(
        ingress_env={"SENTINEL_QUEUE_ID": "qic_custom"},
        worker_env={"SENTINEL_QUEUE_ID": "qic_custom"},
        port=INGRESS_PORT + 1,
    )
    assert status == "done"


def test_transmission_namespace_escape_hatch_still_works():
    """TRANSMISSION_NAMESPACE (ingress-only, direct dialect control)
    must still take precedence over SENTINEL_QUEUE_ID when explicitly
    set, for anyone who wants it -- as long as the worker's queue-name
    is set to match it directly (this is the escape hatch, not the
    converter
    alignment here is the operator's explicit choice, not
    automatic, which is the whole point of it being an override)."""
    _flush("manual_ns_match")
    status = _run_pair_and_submit(
        ingress_env={"TRANSMISSION_NAMESPACE": "sq:manual_ns_match"},
        worker_env={"SENTINEL_QUEUE_NAME": "manual_ns_match"},
        port=INGRESS_PORT + 2,
    )
    assert status == "done"


def test_mismatched_explicit_overrides_still_silently_fail():
    """Honest negative case: the escape hatches are still two
    independent knobs by design (that's what makes them useful for
    running deliberately separate queues) -- setting them to genuinely
    different values must NOT complete a job. This documents that the
    converter protects the DEFAULT path, not manual misuse of the
    explicit override knobs."""
    _flush("sq:mismatch_a")
    _flush("sq:mismatch_b")
    status = _run_pair_and_submit(
        ingress_env={"SENTINEL_QUEUE_ID": "mismatch_a"},
        worker_env={"SENTINEL_QUEUE_NAME": "mismatch_b"},
        port=INGRESS_PORT + 3,
        timeout_s=3.0,
    )
    assert status != "done", (
        "expected the job to stay stuck when explicit overrides are "
        "deliberately set to different values -- if this now completes, "
        "something changed about how the escape hatches resolve"
    )


# ---------------------------------------------------------------------------
# Item 4 (2026-11-13): SENTINEL_QUEUE_ID set on ONE side only, and the
# "no worker has ever drained this queue" warning that makes it visible.
# ---------------------------------------------------------------------------
def _run_pair_probe(ingress_env: dict, worker_env: dict, port: int,
                    settle_s: float = 3.0):
    """Like _run_pair_and_submit, but also returns the ingress /ready
    warnings after `settle_s` seconds. NO_WORKER_WARN_AFTER_S is dropped to
    1s on the ingress so the test does not have to wait a real minute."""
    ingress_env = {"NO_WORKER_WARN_AFTER_S": "1", **ingress_env}
    ingress_env = {**{"TRANSMISSION_REDIS_URL": REDIS_URL, "PYTHONPATH": BUILD_DIR}, **ingress_env}
    _provision_ledger()
    worker_env = {**{"SENTINEL_REDIS_URL": REDIS_URL, "PYTHONPATH": BUILD_DIR}, **worker_env}
    ingress_proc = _spawn([sys.executable, "-m", "uvicorn", "api_server_v2:app", "--host", "127.0.0.1",
                           "--port", str(port), "--log-level", "warning"], ingress_env, f"qic_ingress_{port}.log")
    worker_proc = _spawn([sys.executable, "sentinel_worker.py", "--worker-id", f"qic-{port}"],
                         worker_env, f"qic_worker_{port}.log")
    try:
        wait_for(lambda: httpx.get(f"http://127.0.0.1:{port}/health", timeout=1.0).status_code == 200,
                 desc="ingress /health")
        episode_id = random_job_id()
        with httpx.Client(timeout=5.0) as c:
            r = c.post(f"http://127.0.0.1:{port}/submit-mortgage-decision",
                       json={"episode_id": episode_id, "requested": {"amount": 300000.0},
                             "events": [{"event_id": f"{episode_id}:decision", "episode_id": episode_id,
                                         "domain": "mortgage", "kind": "decision_observed",
                                         "occurred_at": 1000.0, "observed_at": 1001.0,
                                         "source": "loan_system", "provenance": "verified",
                                         "fields": {"amount": 250000.0}}],
                             "outcome_reasons": ["reduced based on updated appraisal value on file"]})
            assert r.status_code == 202, r.text
            time.sleep(settle_s)
            status = c.get(f"http://127.0.0.1:{port}/job/{episode_id}").json().get("status")
            ready = c.get(f"http://127.0.0.1:{port}/ready")
            assert ready.status_code == 200  # a warning, NOT an outage
            warnings = ready.json().get("warnings")
            stats_warnings = c.get(f"http://127.0.0.1:{port}/queue/stats").json().get("warnings")
        return status, warnings, stats_warnings
    finally:
        ingress_proc.terminate()
        worker_proc.terminate()
        try:
            ingress_proc.wait(timeout=5)
            worker_proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            ingress_proc.kill()
            worker_proc.kill()


def test_queue_id_set_on_ingress_only_strands_the_job_and_raises_the_warning():
    _flush("sq:oneside_a")
    _flush("sq:v12")
    status, warnings, stats_warnings = _run_pair_probe(
        ingress_env={"SENTINEL_QUEUE_ID": "oneside_a"}, worker_env={}, port=INGRESS_PORT + 10)
    assert status != "done", "worker on a different queue must not drain this job"
    codes = [w["code"] for w in warnings]
    assert codes == ["no_worker_has_drained"], warnings
    assert warnings[0]["namespace"] == "sq:oneside_a"
    assert [w["code"] for w in stats_warnings] == ["no_worker_has_drained"]


def test_queue_id_set_on_worker_only_strands_the_job_and_raises_the_warning():
    _flush("sq:oneside_b")
    _flush("sq:v12")
    status, warnings, _ = _run_pair_probe(
        ingress_env={}, worker_env={"SENTINEL_QUEUE_ID": "oneside_b"}, port=INGRESS_PORT + 11)
    assert status != "done"
    assert [w["code"] for w in warnings] == ["no_worker_has_drained"], warnings
    assert warnings[0]["namespace"] == "sq:v12"


def test_aligned_pair_raises_no_warning_after_work_completes():
    """The false-alarm control: a healthy pair that has drained work must
    report an empty warning list."""
    _flush("sq:v12")
    status, warnings, stats_warnings = _run_pair_probe(
        ingress_env={}, worker_env={}, port=INGRESS_PORT + 12, settle_s=5.0)
    assert status == "done"
    assert warnings == [] and stats_warnings == []
