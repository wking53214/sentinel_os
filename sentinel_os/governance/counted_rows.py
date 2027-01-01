"""Which ledger rows may a program act on?

verify_chain reports a row nobody signed. That does not stop a program from
reading the row and acting on it, and whoever holds the restricted login can add
one. So a reader whose result changes what happens next asks here first. The
rules are the verifiers' own functions, so a row refused here is a row they
report.

One of five answers for a row:

* ``COUNTED``: signed by a key trusted here, or written before this chain began
  to sign rows of its kind, when there was nothing to check.
* ``RETIRED``: signed by a key the operator has marked retired.
* ``UNCHECKED``: signed, and this process holds no key to check it with.
* ``UNKNOWN_KEY``: signed by a key that is not held here, while others are. It
  may be real, from before a key change nobody listed. It may be made up.
* ``NOT_OURS``: no writer of this ledger leaves such a row.

What to do with the middle three is the reader's choice, because the safe side
differs: an old revocation should still revoke, and nothing should be closed for
good on a row that was not checked.

It says nothing about a row written by a holder of the signing key: that one is
COUNTED.
"""
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from canonical_fields import (ATTESTATION_POLICY_RECORD_KIND, BINDING_ATTESTATION_RECORD_KIND,
                              DECISION_ATTESTATION_RECORD_KIND, EVIDENCE_ATTESTATION_RECORD_KIND)
from twin_custody import (SHIPPED_COLUMNS, nameless_row, note_signet_key, outdated_signature,
                          recompute_current_hash, unsigned_binding, unsigned_decision,
                          unsigned_evidence, verify_row_attestation)

from .authorized_by_attestation import (SIGNATURE_FIELD, STATUS_ABSENT, STATUS_INVALID, STATUS_OK,
                                        STATUS_RETIRED_KEY, STATUS_UNATTESTED, STATUS_UNKNOWN_KEY,
                                        STATUS_UNVERIFIABLE, KeySet, attestation_keyset, covers_content)

COUNTED = "counted"
RETIRED = "retired"
UNCHECKED = "unchecked"
UNKNOWN_KEY = "unknown_key"
NOT_OURS = "not_ours"

#: What a job with no key says about a signed row.
HOLD_A_KEY = ("it is signed and this process holds no key to check it with: give it "
              "ICEBERG_LEDGER_ATTESTATION_KEY, or SIGNET's registry and root key")

Verdict = Tuple[str, Optional[str]]
Check = Callable[[Dict[str, Any]], Verdict]

_SIGNED = {STATUS_OK: COUNTED, STATUS_RETIRED_KEY: RETIRED, STATUS_UNVERIFIABLE: UNCHECKED,
           STATUS_UNKNOWN_KEY: UNKNOWN_KEY}
_MARKERS = (ATTESTATION_POLICY_RECORD_KIND, DECISION_ATTESTATION_RECORD_KIND,
            BINDING_ATTESTATION_RECORD_KIND, EVIDENCE_ATTESTATION_RECORD_KIND)


def checked_signature(row: Dict[str, Any], keys: Any) -> Verdict:
    """verify_row_attestation for a row anybody who may insert could have put
    there: INVALID as well when its hash is not the hash of its content, or when
    it cannot be read. With the hash checked, a row with the content, place and
    signature of a real one has its hash too, and current_hash is unique."""
    try:
        if recompute_current_hash(row) != row.get("current_hash"):
            return STATUS_INVALID, "its hash is not the hash of its content"
        return verify_row_attestation(row, keys)
    except Exception as exc:
        return STATUS_INVALID, f"it cannot be read ({type(exc).__name__})"


def whole_rows(cursor: Any, where: str, params: Iterable[Any], order: str = "ORDER BY id") -> List[Dict[str, Any]]:
    """Whole rows for a fixed WHERE clause, as the witness holds them, whatever
    row type the connection's cursor returns."""
    cursor.execute(f"SELECT {', '.join(SHIPPED_COLUMNS)} FROM ledger_entries "  # nosec B608 (fixed text)
                   f"WHERE {where} {order}", tuple(params))
    return [dict(row) if isinstance(row, dict) else dict(zip(SHIPPED_COLUMNS, row))
            for row in cursor.fetchall()]


def signet_firsts(cursor: Any, keys: KeySet, firsts: Dict[str, int], after: int = 0) -> int:
    """Add to `firsts`, {SIGNET key id: the first row it signed}, from the rows
    past `after`. Returns the last row looked at, where the next call goes on."""
    if keys.signet is None:
        return after
    cursor.execute("SELECT max(id) AS newest FROM ledger_entries")
    newest = cursor.fetchone()
    newest = (newest["newest"] if isinstance(newest, dict) else newest[0]) or 0
    for key_id in keys.signet.row_key_ids():
        at, start = after, f"abv4.{key_id}."
        while key_id not in firsts:
            rows = whole_rows(cursor, "id > %s AND id <= %s AND left(authorized_by_sig, %s) = %s",
                              (at, newest, len(start), start), "ORDER BY id LIMIT 1")
            if not rows:
                break
            at = rows[0]["id"]
            note_signet_key(rows[0], keys, firsts)
    return max(newest, after)


def signature_checker(keys: KeySet, firsts: Dict[str, int]) -> Check:
    """checked_signature, and INVALID for a row signed with a key that another
    had replaced by then (twin_custody.outdated_signature)."""
    def check(row):
        late = outdated_signature(row, firsts, keys)
        return (STATUS_INVALID, late) if late else checked_signature(row, keys)
    return check


def judge_rows(cursor: Any, rows: List[Dict[str, Any]], check: Check) -> Dict[int, Verdict]:
    """{row id: (answer, why)} for whole rows of one ledger. `check` is
    signature_checker's."""
    if not rows:
        return {}
    # The first marker of each kind that may be believed. The policy marker is
    # never signed, so it is taken as it is: a false one only makes this stricter.
    began: Dict[str, int] = {}
    for marker in whole_rows(cursor, "record_kind = ANY(%s)", (list(_MARKERS),)):
        kind = marker["record_kind"]
        if kind not in began and (kind == ATTESTATION_POLICY_RECORD_KIND
                                  or check(marker)[0] in _SIGNED):
            began[kind] = marker["id"]
    return {row["id"]: _judge(cursor, row, began, check) for row in rows}


def judge_over(ledger_conn: Any, rows: List[Dict[str, Any]]) -> Dict[int, Verdict]:
    """judge_rows for a job that holds its own connection to the ledger, with
    the keys its environment names."""
    keys = attestation_keyset()
    firsts: Dict[str, int] = {}
    with ledger_conn.cursor() as cursor:
        signet_firsts(cursor, keys, firsts)
        return judge_rows(cursor, rows, signature_checker(keys, firsts))


def _judge(cursor: Any, row: Dict[str, Any], began: Dict[str, int], check: Check) -> Verdict:
    policy, decisions, bindings, evidence = (
        began[kind] if kind in began and began[kind] < row["id"] else None for kind in _MARKERS)
    status, detail = check(row)
    if status == STATUS_INVALID:
        return NOT_OURS, detail or "its signature does not hold"
    unsigned = (unsigned_decision(row, decisions) or unsigned_binding(row, bindings)
                or unsigned_evidence(row, evidence) or nameless_row(row, policy))
    if not unsigned and status == STATUS_UNATTESTED and policy is not None:
        unsigned = f"a name with no signature; attestation has been enforced since row {policy}"
    if unsigned:
        return NOT_OURS, unsigned
    if status in (STATUS_ABSENT, STATUS_UNATTESTED):
        return COUNTED, None
    if status == STATUS_OK and not covers_content(row.get(SIGNATURE_FIELD)):
        # It covers the name, the kind and the place, so the same signature fits
        # other content in the same place. The place itself is then the check.
        cursor.execute("SELECT current_hash FROM ledger_entries WHERE id < %s ORDER BY id DESC LIMIT 1",
                       (row["id"],))
        before = cursor.fetchone()
        before = (list(before.values()) if isinstance(before, dict) else before or ["genesis"])[0]
        if before != row.get("previous_hash"):
            return NOT_OURS, "its signature covers a name and a place, and it is not in that place"
    return _SIGNED[status], detail
