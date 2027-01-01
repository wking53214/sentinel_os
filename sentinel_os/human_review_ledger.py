"""Lazy adapter for human-review API access to the governed-decision ledger."""

from __future__ import annotations

import os
from functools import lru_cache


@lru_cache(maxsize=1)
def get_human_review_ledger():
    """Return the process-wide PostgreSQL ledger used by review routes.

    Construction retains PostgreSQLLedger's startup checks for restricted
    runtime credentials, immutable-table triggers, and attestation settings.
    It opens as ICEBERG_LEDGER_RUNTIME_USER; no owner login is read.
    """
    from governance.ledger_postgres import PostgreSQLLedger

    # The worker's three settings and defaults, so both open the same ledger.
    return PostgreSQLLedger(
        host=os.getenv("POSTGRES_HOST", "localhost"),
        port=int(os.getenv("POSTGRES_PORT", "5432")),
        dbname=os.getenv("POSTGRES_DB", "iceberg"))
