"""The twin sync worker must treat any network transport error as a retryable failure.

A connection reset, a failed write, a pool timeout or a proxy error used to escape
handle_one and crash the worker. The job was not lost (its lease expired and the reaper
requeued it), but a routine network hiccup killed the process. These tests pin the
intended behaviour: the job is failed as retryable and the worker keeps running.
"""
import httpx
import pytest

from queue_schema import Reason
from twin_sync_worker import TwinSyncWorker


class _FakeQueue:
    def __init__(self):
        self.failed_calls = []
        self.acked = 0

    def fail(self, job, reason, detail, retryable=True):
        self.failed_calls.append((reason, detail, retryable))
        return "retry", 0

    def ack(self, job, result=None):
        self.acked += 1
        return "done"


class _Job:
    payload = {}


def _worker_raising(exc):
    w = TwinSyncWorker.__new__(TwinSyncWorker)
    w.queue = _FakeQueue()
    w.failed = 0
    w.delivered = 0

    def _boom(job):
        raise exc

    w._post = _boom
    return w


@pytest.mark.parametrize("exc", [
    httpx.ConnectError("refused"),
    httpx.ConnectTimeout("slow connect"),
    httpx.ReadTimeout("slow read"),
    httpx.WriteTimeout("slow write"),
    httpx.RemoteProtocolError("bad framing"),
    httpx.ReadError("connection reset by peer"),
    httpx.WriteError("broken pipe"),
    httpx.PoolTimeout("no free connection"),
    httpx.ProxyError("proxy refused"),
])
def test_any_transport_error_is_a_retryable_failure_not_a_crash(exc):
    w = _worker_raising(exc)
    w.handle_one(_Job())
    assert w.queue.acked == 0
    assert w.failed == 1
    assert len(w.queue.failed_calls) == 1
    reason, _detail, retryable = w.queue.failed_calls[0]
    assert retryable is True
    assert reason in (Reason.SERVICE_INTERRUPTION, Reason.NETWORK_LATENCY)
