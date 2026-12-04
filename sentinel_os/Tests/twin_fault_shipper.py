#!/usr/bin/env python3
"""The twin shipper with a forced omission, for the live suite only.

twin_shipper.py used to read TWIN_SHIPPER_SKIP_SIDS itself: a switch in
production code that silently dropped rows from shipping. The scenario is
still needed (the divergence detector must catch an omitted row through
the Independent Completeness Cross-check), so the switch moved here, into
the test tree. This wrapper runs the real shipper unchanged except that a
payload for a listed call_sid never reaches the queue.

    TWIN_SHIPPER_SKIP_SIDS=sid1,sid2 python3 Tests/twin_fault_shipper.py --once ...

Never deployed: nothing outside test_twin_live.py starts it.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import twin_shipper  # noqa: E402

SKIP_SIDS = {s for s in os.environ.get("TWIN_SHIPPER_SKIP_SIDS", "").split(",") if s}


class OmittingQueue(twin_shipper.TransmissionQueue):
    def enqueue(self, payload, *args, **kwargs):
        if payload.get("call_sid") in SKIP_SIDS:
            return None  # forced omission
        return super().enqueue(payload, *args, **kwargs)


if __name__ == "__main__":
    twin_shipper.TransmissionQueue = OmittingQueue
    twin_shipper.main()
