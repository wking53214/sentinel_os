#!/usr/bin/env python3
"""The twin sync worker with one torn delivery, for the live suite only.

twin_sync_worker.py used to read TWIN_SYNC_CORRUPT_ONCE itself: a switch in
production code that corrupted an envelope before sending. The scenario is
still needed (torn delivery -> 422 -> DATA_CORRUPTION dead-letter -> the
operator's requeue_from_dlq path), so the switch moved here, into the test
tree. This wrapper runs the real worker unchanged except that the first
envelope it posts is truncated.

The truncation is hard enough that the raw ciphertext drops below the
receiver's structural minimum (a full AES-GCM tag is 16 bytes, so anything
under 17 raw bytes cannot be a real ciphertext and tag). A proportional
truncation is not guaranteed to cross that floor for small payloads: it can
decode to a plausible-length blob that passes shape validation and is
stored, which is not what a torn delivery is meant to simulate.

    python3 Tests/twin_fault_sync_worker.py --once

Never deployed: nothing outside test_twin_live.py starts it.
"""
import base64
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import twin_sync_worker  # noqa: E402

_real_post = twin_sync_worker.httpx.post
_torn = []


def _post_tearing_the_first(url, json=None, **kwargs):
    if not _torn and isinstance(json, dict) and isinstance(json.get("envelope"), dict):
        _torn.append(url)
        envelope = dict(json["envelope"])
        envelope["ct"] = base64.b64encode(base64.b64decode(envelope["ct"])[:8]).decode()
        json = dict(json, envelope=envelope)
    return _real_post(url, json=json, **kwargs)


class _Httpx:
    """twin_sync_worker's view of httpx, with post replaced. Everything else
    (the exception classes it catches) is the real module's."""

    def __getattr__(self, name):
        return getattr(sys.modules["httpx"], name)

    post = staticmethod(_post_tearing_the_first)


if __name__ == "__main__":
    twin_sync_worker.httpx = _Httpx()
    twin_sync_worker.main()
