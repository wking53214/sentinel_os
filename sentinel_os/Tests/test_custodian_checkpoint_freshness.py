"""The checkpoint freshness check cannot be satisfied by a keeper's clock alone.

With a max age set, the probe calls the custodian silent when no kept
checkpoint is fresh. A copy is as fresh as the earlier of when its keeper
recorded it and when the custodian signed it. Before this change only the
keeper's time counted, so a keeper recording an old checkpoint again made a
custodian that had stopped answering look current, and a saved time of
infinity or not-a-number turned the check off.

No database and no network: the custodian runs in a FastAPI TestClient.

Run: pytest Tests/test_custodian_checkpoint_freshness.py -q
"""
import time

from Tests import test_custodian_checkpoints as cps
from Tests.test_custodian_checkpoints import _check, _checkpoint, _copy, _resign

desk = cps.desk  # the same custodian fixture the checkpoint tests use

HOUR = 3600


def test_an_old_checkpoint_recorded_again_does_not_look_fresh(desk):
    old = _checkpoint(desk)
    now = old["issued_at"] + 9000
    result = _check(desk, [_copy(old, "twin", recorded_at=now - 9000),
                           _copy(old, "ledger", recorded_at=now - 5)],
                    max_age_seconds=HOUR, now=now)
    assert result["stale"] is True
    assert result["findings"] == ["no custodian checkpoint recorded in the last 3600 seconds"]


def test_a_saved_time_of_infinity_or_not_a_number_does_not_turn_the_check_off(desk):
    cp = _checkpoint(desk)
    for bad in (float("inf"), float("-inf"), float("nan")):
        result = _check(desk, [_copy(cp, "ledger", recorded_at=bad)],
                        max_age_seconds=60, now=cp["issued_at"] + 10**6)
        assert result["stale"] is True, bad
        assert result["newest_recorded_at"] is None


def test_a_custodian_clock_running_ahead_does_not_look_fresh(desk):
    cp = _checkpoint(desk)
    ahead = _resign(desk, {**cp, "issued_at": cp["issued_at"] + 10 * HOUR})
    now = cp["issued_at"] + 2 * HOUR
    result = _check(desk, [_copy(ahead, recorded_at=cp["issued_at"])],
                    max_age_seconds=HOUR, now=now)
    assert result["stale"] is True


def test_a_checkpoint_recorded_when_it_was_issued_is_fresh(desk):
    cp = _checkpoint(desk)
    result = _check(desk, [_copy(cp, recorded_at=cp["issued_at"] + 2)],
                    max_age_seconds=HOUR, now=cp["issued_at"] + 60)
    assert result["stale"] is False and result["findings"] == []
    assert result["newest_recorded_at"] == cp["issued_at"]


def test_a_live_checkpoint_is_fresh_end_to_end(desk):
    cp = _checkpoint(desk)
    result = _check(desk, [_copy(cp, recorded_at=time.time())], max_age_seconds=HOUR)
    assert result["stale"] is False
