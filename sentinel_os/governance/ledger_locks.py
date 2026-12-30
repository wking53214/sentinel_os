"""Proof, read from the database's own catalogs, that the ledger is append-only.

Two questions, each answered with a list of the facts that failed (empty means
proven):

* ``lock_problems``: are the three append-only triggers on
  ``public.ledger_entries``, switched on, unconditional, and pointing at
  functions whose text is the text ``ledger_immutability.sql`` ships?
* ``account_problems``: can the connected account, or any account it can act
  as, change the ledger, its triggers or its accounts?

The ledger asks both at start-up and in ``verify_chain``. They describe the
moment they are asked, not the time between two asks, and they say nothing
about any account other than the one connected.
"""

import re
from pathlib import Path
from typing import Any, Dict, List, Optional

IMMUTABILITY_SQL = Path(__file__).resolve().parent.parent / "ledger_immutability.sql"

# trigger name -> (function it must call, pg_trigger.tgtype it must have).
# tgtype is a bit set: 1 row level, 2 before, 8 delete, 16 update, 32 truncate.
LOCKS = {
    "prevent_ledger_update": ("block_ledger_update", 1 | 2 | 16),
    "prevent_ledger_delete": ("block_ledger_delete", 1 | 2 | 8),
    "prevent_ledger_truncate": ("block_ledger_truncate", 2 | 32),
}

_FUNCTION = re.compile(
    r"CREATE OR REPLACE FUNCTION (\w+)\(\)\s*RETURNS TRIGGER AS \$\$(.*?)\$\$", re.S)

HOW_TO_RESTORE = (
    "Find out why first: while a lock was open, rows could be changed. Then, as "
    "the table owner, apply ledger_immutability.sql, which re-creates all three, "
    "and run scripts/verify_ledger.py")


def shipped_function_bodies(sql_path: Path = IMMUTABILITY_SQL) -> Dict[str, str]:
    """The text between the ``$$`` marks of each function the file creates."""
    return dict(_FUNCTION.findall(sql_path.read_text(encoding="utf-8")))


def lock_problems(cursor: Any, only_installed: bool = False,
                  bodies: Optional[Dict[str, str]] = None) -> List[str]:
    """Every reason the three locks are not proven to block edits.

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
               fn.nspname, p.proname, p.prosrc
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
        enabled, found_type, has_when, has_columns, schema, proname, source = installed[name]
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
    return out


def account_problems(cursor: Any) -> List[str]:
    """Every reason the connected account is not restricted to reading and
    adding rows. Asked of every account it can act as, so a right reached
    through membership counts, whether it is inherited or needs SET ROLE."""
    cursor.execute("""
        SELECT r.rolname, r.rolname = current_user, r.rolsuper, r.rolcreaterole,
               r.oid = c.relowner, r.oid = n.nspowner,
               EXISTS (SELECT 1 FROM pg_catalog.pg_trigger t
                       JOIN pg_catalog.pg_proc p ON p.oid = t.tgfoid
                       WHERE t.tgrelid = c.oid AND NOT t.tgisinternal
                         AND p.proowner = r.oid),
               has_any_column_privilege(r.oid, c.oid, 'UPDATE'),
               has_table_privilege(r.oid, c.oid, 'DELETE'),
               has_table_privilege(r.oid, c.oid, 'TRUNCATE'),
               has_table_privilege(r.oid, c.oid, 'TRIGGER')
        FROM pg_catalog.pg_class c
        JOIN pg_catalog.pg_namespace n ON n.oid = c.relnamespace
        JOIN pg_catalog.pg_roles r ON pg_has_role(current_user, r.oid, 'MEMBER')
        WHERE c.oid = to_regclass('public.ledger_entries')
        ORDER BY r.rolname <> current_user, r.rolname
    """)
    out: List[str] = []
    for (name, is_self, superuser, createrole, table_owner, schema_owner, function_owner,
         update, delete, truncate, trigger) in cursor.fetchall():
        if superuser:
            facts = ["a superuser"]  # the rest follows from it
        else:
            facts = [text for held, text in (
                (table_owner, f"the table owner ({name})"),
                (schema_owner, "the owner of the schema the table is in"),
                (function_owner, "the owner of a function the locks call"),
                (createrole, "allowed to create and change accounts (CREATEROLE)"),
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
