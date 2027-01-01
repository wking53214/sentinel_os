"""Reading JSON out of a table that somebody else may also write to.

PostgreSQL stores a number with thousands of digits and a value nested
thousands deep. Python refuses both, and psycopg2 parses a jsonb column while
it fetches rows, so one such row stops every read it is part of. A program that
reads the ledger calls `register()` once; what cannot be read then comes back
as a list that says so. No writer stores such a list, so the row's hash does
not recompute and the verifiers name that row.
"""
import json
from typing import Any, Dict

import psycopg2.extras

from twin_custody import NOT_READ


def readable_json(text: str) -> Any:
    try:
        return json.loads(text)
    except (ValueError, RecursionError) as exc:
        return [f"{NOT_READ} read ({type(exc).__name__})"]


def writable_row(row: Dict[str, Any]) -> Dict[str, Any]:
    """The row, with any value nested too deep to be written out as JSON again
    replaced by a list that says so."""
    for name, value in row.items():
        if isinstance(value, (dict, list)):
            try:
                json.dumps(value, indent=1, default=str)
            except (ValueError, RecursionError) as exc:
                row[name] = [f"{NOT_READ} write ({type(exc).__name__})"]
    return row


def register() -> None:
    psycopg2.extras.register_default_json(globally=True, loads=readable_json)
    psycopg2.extras.register_default_jsonb(globally=True, loads=readable_json)
