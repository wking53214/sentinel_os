"""The read-only ledger account: it may read the ledger and nothing else.

The runtime account (``ledger_reader``) reads and ADDS rows. A program that only
reads, the twin shipper above all, has no use for the second right, and holding
it makes that program a way in: the hash chain is unkeyed, so whoever can insert
can add a false record that links and hashes correctly.

``provision`` creates the account, with the owner's login, as part of
``scripts/bootstrap_ledger.py``. ``connect`` is how a reader opens the ledger:
it refuses a login that can do more than read.
"""

import os
from typing import Any

import psycopg2
from psycopg2 import sql

from .ledger_locks import reader_problems

ENV_USER = "ICEBERG_LEDGER_READONLY_USER"
ENV_PASSWORD = "ICEBERG_LEDGER_READONLY_PASSWORD"  # nosec B105 -- a variable's name
DEFAULT_USER = "ledger_readonly"


def account_name() -> str:
    return os.environ.get(ENV_USER) or DEFAULT_USER


def provision(*, readonly_user: str, readonly_password: str, runtime_user: str,
              runtime_password: str, **owner: Any) -> None:
    """Create the account if it is absent, grant it SELECT on the ledger and set
    its password. ``owner`` is the owner's connection. Safe to run again. An
    account that is there and can do more than read is refused, not repaired."""
    if readonly_user in (owner["user"], runtime_user):
        raise RuntimeError(f"Provisioning refused: the read-only account '{readonly_user}' is "
                           f"the owner's or the runtime account, and both can write.")
    if readonly_password in (owner["password"], runtime_password):
        raise RuntimeError("Provisioning refused: the read-only password is the owner's or the "
                           "runtime account's. Its holder could log in as that account.")
    conn = psycopg2.connect(options="-c search_path=pg_catalog", **owner)
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT pg_advisory_xact_lock(hashtext('ledger_schema_init'))")
        cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (readonly_user,))
        role = sql.Identifier(readonly_user)
        if cursor.fetchone() is None:
            cursor.execute(sql.SQL("CREATE ROLE {} WITH LOGIN").format(role))
        cursor.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(role))
        cursor.execute(sql.SQL("GRANT SELECT ON public.ledger_entries TO {}").format(role))
        problems = reader_problems(cursor, readonly_user)
        if problems:
            raise RuntimeError(_refusal(readonly_user, problems))
        cursor.execute(sql.SQL("ALTER ROLE {} WITH PASSWORD %s").format(role),
                       (readonly_password,))
        conn.commit()
    finally:
        conn.close()  # without a commit, nothing above happened
    connect(**{**owner, "user": readonly_user, "password": readonly_password}).close()


def connect(**login: Any) -> Any:
    """A connection to the ledger for a program that only reads it. Raises when
    the login could also write, and says how to get one that cannot."""
    conn = psycopg2.connect(**login)
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT current_user")
        account = cursor.fetchone()[0]
        problems = reader_problems(cursor)
        conn.rollback()
        if problems:
            raise RuntimeError(_refusal(account, problems))
    except BaseException:
        conn.close()
        raise
    return conn


def _refusal(account: str, problems: list) -> str:
    return (f"Refusing the account '{account}' for a program that only reads the ledger: it is "
            f"{'; and '.join(problems)}. Use the read-only account ({ENV_USER}, "
            f"{DEFAULT_USER} by default): set {ENV_PASSWORD} and run "
            f"scripts/bootstrap_ledger.py, which creates it.")
