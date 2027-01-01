"""Proof, read from the database's own catalogs, that the ledger is append-only.

Each question is answered with a list of the facts that failed (empty means
proven):

* ``lock_problems``: are the three append-only triggers and the link check on
  ``public.ledger_entries``, switched on, unconditional, and pointing at
  functions whose text is the text ``ledger_immutability.sql`` ships?
* ``account_problems``: can the connected account, or any account it can act
  as, change the ledger, its triggers or its accounts?
* ``reader_problems``: the same, and can it add a row? Asked of an account that
  only reads (the twin shipper's).

The ledger asks the first two at start-up and in ``verify_chain``. They describe the
moment they are asked, not the time between two asks, and they say nothing
about any account other than the one connected.
"""

import re
from pathlib import Path
from typing import Any, Dict, List, Optional

IMMUTABILITY_SQL = Path(__file__).resolve().parent.parent / "ledger_immutability.sql"

# trigger name -> (function it must call, pg_trigger.tgtype it must have).
# tgtype is a bit set: 1 row level, 2 before, 4 insert, 8 delete, 16 update, 32 truncate.
LOCKS = {
    "prevent_ledger_update": ("block_ledger_update", 1 | 2 | 16),
    "prevent_ledger_delete": ("block_ledger_delete", 1 | 2 | 8),
    "prevent_ledger_truncate": ("block_ledger_truncate", 2 | 32),
    "check_ledger_link": ("check_ledger_link", 1 | 2 | 4),
}

#: Without it a session could change what the names in the link check mean.
LINK_SETTINGS = ["search_path=pg_catalog, pg_temp"]

_FUNCTION = re.compile(
    r"CREATE OR REPLACE FUNCTION (\w+)\(\)\s*RETURNS TRIGGER AS \$\$(.*?)\$\$", re.S)

HOW_TO_RESTORE = (
    "Find out why first: while a lock was open, rows could be changed. Then, as "
    "the table owner, apply ledger_immutability.sql, which re-creates them all, "
    "and run scripts/verify_ledger.py")


def shipped_function_bodies(sql_path: Path = IMMUTABILITY_SQL) -> Dict[str, str]:
    """The text between the ``$$`` marks of each function the file creates."""
    return dict(_FUNCTION.findall(sql_path.read_text(encoding="utf-8")))


def lock_problems(cursor: Any, only_installed: bool = False,
                  bodies: Optional[Dict[str, str]] = None) -> List[str]:
    """Every reason the locks are not proven to block edits and rows out of place.

    ``only_installed`` leaves out locks that are absent, for the start-up step
    that is about to install them.
    """
    bodies = shipped_function_bodies() if bodies is None else bodies
    out = []
    cursor.execute("SHOW session_replication_role")
    if cursor.fetchone()[0] == "replica":
        out.append("this session runs with session_replication_role=replica, "
                   "which skips ordinary triggers")
    cursor.execute("SELECT to_regclass('ledger_entries') IS DISTINCT FROM "
                   "to_regclass('public.ledger_entries')")
    if cursor.fetchone()[0]:
        out.append("the name ledger_entries does not resolve to public.ledger_entries "
                   "on this connection's search_path")
    cursor.execute("""
        SELECT t.tgname, t.tgenabled::text, t.tgtype::int, t.tgqual IS NOT NULL,
               cardinality(t.tgattr::int2[]) > 0,
               fn.nspname, p.proname, p.prosrc, p.proconfig
        FROM pg_catalog.pg_trigger t
        JOIN pg_catalog.pg_proc p ON p.oid = t.tgfoid
        JOIN pg_catalog.pg_namespace fn ON fn.oid = p.pronamespace
        WHERE t.tgrelid = to_regclass('public.ledger_entries') AND NOT t.tgisinternal
    """)
    installed = {row[0]: row[1:] for row in cursor.fetchall()}
    for name, (function, tgtype) in LOCKS.items():
        if name not in installed:
            if not only_installed:
                out.append(f"{name} is missing from public.ledger_entries")
            continue
        enabled, found_type, has_when, has_columns, schema, proname, source, settings = installed[name]
        if enabled not in ("O", "A"):
            out.append(f"{name} is switched off")
        if found_type != tgtype:
            out.append(f"{name} does not fire on the operation it is named for")
        if has_when or has_columns:
            out.append(f"{name} has a condition or column list, so it does not always fire")
        if (schema, proname) != ("public", function):
            out.append(f"{name} calls {schema}.{proname}, not public.{function}")
        elif source.replace("\r\n", "\n") != bodies.get(function):
            out.append(f"the text of {function}, which {name} calls, is not the "
                       f"text in ledger_immutability.sql")
        elif name == "check_ledger_link" and settings != LINK_SETTINGS:
            out.append(f"{function}, which {name} calls, does not have the fixed search path "
                       f"ledger_immutability.sql gives it")
    return out


# An operator planted there runs as whoever next queries the ledger, the owner
# included (CVE-2018-1058). PostgreSQL 14 and older give this right to everyone.
SCHEMA_OPEN = ("allowed to create objects in the schema the ledger is in (its owner can "
               "REVOKE CREATE ON SCHEMA public FROM PUBLIC)")

# Built-in roles that read or write the server's own files, or run programs on
# it. PostgreSQL documents each as a way to superuser.
SERVER_ROLES = ("pg_read_server_files", "pg_write_server_files", "pg_execute_server_program")


def account_problems(cursor: Any, account: Optional[str] = None) -> List[str]:
    """Every reason the connected account is not restricted to reading and
    adding rows. Asked of every account it can act as, so a right reached
    through membership counts, whether it is inherited or needs SET ROLE.
    ``account`` names another account to ask about, for the provisioning step,
    which asks before it gives that account a password, and before there is
    a table."""
    cursor.execute("""
        SELECT r.rolname, r.rolname = a.account, r.rolsuper, r.rolcreaterole,
               r.oid = c.relowner, r.oid = n.nspowner,
               EXISTS (SELECT 1 FROM pg_catalog.pg_trigger t
                       JOIN pg_catalog.pg_proc p ON p.oid = t.tgfoid
                       WHERE t.tgrelid = c.oid AND NOT t.tgisinternal
                         AND p.proowner = r.oid),
               has_any_column_privilege(r.oid, c.oid, 'UPDATE'),
               has_table_privilege(r.oid, c.oid, 'DELETE'),
               has_table_privilege(r.oid, c.oid, 'TRUNCATE'),
               has_table_privilege(r.oid, c.oid, 'TRIGGER'),
               r.rolreplication, r.rolname = ANY(%s::name[]),
               has_schema_privilege(r.oid, n.oid, 'CREATE'),
               r.oid = d.datdba, has_database_privilege(r.oid, d.oid, 'CREATE')
        FROM (SELECT COALESCE(%s::name, current_user) AS account) a
        JOIN pg_catalog.pg_roles r ON pg_has_role(a.account, r.oid, 'MEMBER')
        JOIN pg_catalog.pg_database d ON d.datname = current_database()
        LEFT JOIN pg_catalog.pg_class c ON c.oid = to_regclass('public.ledger_entries')
        LEFT JOIN pg_catalog.pg_namespace n ON n.nspname = 'public'
        ORDER BY r.rolname <> a.account, r.rolname
    """, (list(SERVER_ROLES), account))
    out: List[str] = []
    for (name, is_self, superuser, createrole, table_owner, schema_owner, function_owner,
         update, delete, truncate, trigger, replication, server_role,
         schema_create, database_owner, database_create) in cursor.fetchall():
        if superuser:
            facts = ["a superuser"]  # the rest follows from it
        else:
            facts = [text for held, text in (
                (table_owner, f"the table owner ({name})"),
                (schema_owner, "the owner of the schema the table is in"),
                (function_owner, "the owner of a function the locks call"),
                (createrole, "allowed to create and change accounts (CREATEROLE)"),
                (replication, "allowed to copy the whole server (REPLICATION)"),
                (server_role, "able to reach the server's files or programs"),
                (schema_create and not schema_owner, SCHEMA_OPEN),
                (database_owner, "the owner of the database, which it can drop"),
                # a schema named like the owner comes first on the owner's search_path
                (database_create and not database_owner,
                 "allowed to create schemas in the database"),
            ) if held]
            rights = [right for held, right in (
                (update, "UPDATE"), (delete, "DELETE"),
                (truncate, "TRUNCATE"), (trigger, "TRIGGER")) if held]
            if rights and not table_owner:
                facts.append(f"granted {', '.join(rights)} on ledger_entries")
        out.extend(fact if is_self else f"a member of {name}, which is {fact}"
                   for fact in facts)
        if is_self and superuser:
            return out  # a superuser is a member of everything
    return out


def reader_problems(cursor: Any, account: Optional[str] = None) -> List[str]:
    """Every reason the account can do more to the ledger than read it. Adding a
    row counts: the hash chain is unkeyed, so an account that can insert can add
    a false record that links."""
    out = account_problems(cursor, account)
    cursor.execute("""
        SELECT r.rolname, r.rolname = a.account,
               has_any_column_privilege(r.oid, c.oid, 'INSERT'),
               s.oid IS NOT NULL AND has_sequence_privilege(r.oid, s.oid, 'USAGE, UPDATE')
        FROM (SELECT COALESCE(%s::name, current_user) AS account) a
        JOIN pg_catalog.pg_roles r ON pg_has_role(a.account, r.oid, 'MEMBER')
        JOIN pg_catalog.pg_class c ON c.oid = to_regclass('public.ledger_entries')
        LEFT JOIN pg_catalog.pg_class s ON s.oid = to_regclass('public.ledger_entries_id_seq')
        ORDER BY r.rolname <> a.account, r.rolname
    """, (account,))
    for name, is_self, insert, number in cursor.fetchall():
        for held, fact in ((insert, "allowed to add rows to ledger_entries"),
                           (number, "allowed to use the sequence that numbers the rows")):
            if held:
                out.append(fact if is_self else f"a member of {name}, which is {fact}")
    return out
