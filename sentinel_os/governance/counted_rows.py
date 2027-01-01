"""Which ledger rows may a program act on?

verify_chain reports a row nobody signed. That does not stop a program from
reading the row and acting on it, and whoever holds the restricted login can add
one. So a reader whose result changes what happens next asks here first. The
rules are the verifiers' own functions, so a row refused here is a row they
report.

One of five answers for a row:

* ``COUNTED``: signed by a key trusted here, or written before this chain began
  to sign rows of its kind, when there was nothing to check.
* ``RETIRED``: signed by a key the operator has marked retired, before the
  current key began.
* ``UNCHECKED``: signed, and this process holds no key to check it with.
* ``UNKNOWN_KEY``: signed by a key that is not held here, while others are, or
  by a retired one after the current key began. It may be real, from before a
  key change nobody listed. It may be made up.
* ``NOT_OURS``: no writer of this ledger leaves such a row.

What to do with the middle three is the reader's choice, because the safe side
differs: an old revocation should still revoke, and nothing should be closed for
good on a row that was not checked.

It says nothing about a row written by a holder of the signing key: that one is
COUNTED.
"""
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

import readable_json
from canonical_fields import (ATTESTATION_POLICY_RECORD_KIND, BINDING_ATTESTATION_RECORD_KIND,
                              DECISION_ATTESTATION_RECORD_KIND, EVIDENCE_ATTESTATION_RECORD_KIND)
from twin_custody import (SHIPPED_COLUMNS, nameless_row, outdated_signature, recompute_current_hash,
                          signet_row_key, unsigned_binding, unsigned_decision, unsigned_evidence,
                          verify_row_attestation)

from .authorized_by_attestation import (SIGNATURE_FIELD, STATUS_ABSENT, STATUS_INVALID, STATUS_OK,
                                        STATUS_RETIRED_KEY, STATUS_UNATTESTED, STATUS_UNKNOWN_KEY,
                                        STATUS_UNVERIFIABLE, KeySet, attestation_keyset, covers_content,
                                        key_fingerprint)

COUNTED = "counted"
RETIRED = "retired"
UNCHECKED = "unchecked"
UNKNOWN_KEY = "unknown_key"
NOT_OURS = "not_ours"

#: What a job with no key says about a signed row.
HOLD_A_KEY = ("it is signed and this process holds no key to check it with: give it "
              "ICEBERG_LEDGER_ATTESTATION_KEY, or SIGNET's registry and root key")

readable_json.register()  # a row nobody can read must not stop a job that reads past it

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


#: What a signature says it was made with: "abv4.<SIGNET key id>" or "abv3.<key fingerprint>". The same text is
#: the index idx_ledger_signed_by, so PostgreSQL finds the first row of a key without reading the table.
SIGNED_BY = r"regexp_replace(authorized_by_sig, '\.[^.]*$', '')"


class RowJudge:
    """Judges the rows of one ledger under one set of keys.

    What was found about a row is kept, because rows are never changed. Where
    a key or a marker begins is asked each time: rows can be committed out of
    id order, so an earlier one may still appear.
    """

    def __init__(self, keys: KeySet, told: Callable[[Dict[str, Any], str, Optional[str]], None]
                 = lambda row, answer, why: None) -> None:
        """`told` hears of each row once, when it is first judged."""
        self.keys, self.told = keys, told
        self._held: Dict[Tuple[Any, int], bool] = {}
        self._standing: Tuple[Any, Dict[int, Verdict]] = (None, {})

    def first(self, cursor: Any, where: str, value: Any, what: Any,
              holds: Optional[Callable[[Dict[str, Any]], bool]]) -> Optional[int]:
        """The id of the first row matching `where` that `holds`, or None.
        Anybody who may insert can add rows that match and do not hold: each
        is read once for one `what`. With `holds` None the first is enough."""
        after, page = 0, 200
        while True:
            cursor.execute(f"SELECT id FROM ledger_entries WHERE {where} AND id > %s "  # nosec B608 (fixed text)
                           "ORDER BY id LIMIT %s", (value, after, page))
            ids = [row["id"] if isinstance(row, dict) else row[0] for row in cursor.fetchall()]
            for row_id in ids:
                if holds is None:
                    return row_id
                if (what, row_id) not in self._held:
                    self._held[what, row_id] = holds(whole_rows(cursor, "id = %s", (row_id,))[0])
                if self._held[what, row_id]:
                    return row_id
            if len(ids) < page:
                return None
            after = ids[-1]

    def signet_firsts(self, cursor: Any) -> Dict[str, int]:
        """{SIGNET key id: the first row it signed}, as note_signet_key finds them on a walk."""
        found = {} if self.keys.signet is None else {
            key_id: self.first(cursor, f"{SIGNED_BY} = %s", f"abv4.{key_id}", "signet",
                               lambda row: signet_row_key(row, self.keys) is not None)
            for key_id in self.keys.signet.row_key_ids()}
        return {key_id: row_id for key_id, row_id in found.items() if row_id is not None}

    def checker(self, cursor: Any) -> Check:
        """checked_signature, and INVALID for a row signed with a SIGNET key
        or the shared key after another had replaced it
        (twin_custody.outdated_signature)."""
        return self._checker(self.signet_firsts(cursor))

    def _checker(self, firsts: Dict[str, int]) -> Check:
        def check(row):
            late = outdated_signature(row, firsts, self.keys)
            return (STATUS_INVALID, late) if late else checked_signature(row, self.keys)
        return check

    def _current_from(self, cursor: Any) -> Optional[int]:
        """The first row the current shared key signed, when some other is marked retired."""
        current_from = None
        if self.keys.retired and self.keys.trusted and self.keys.signet is None:
            fp = key_fingerprint(self.keys.trusted[0])
            current_from = min((found for found in (self.first(
                cursor, f"{SIGNED_BY} = %s", f"{tag}.{fp}", "current",
                lambda row: checked_signature(row, self.keys)[0] == STATUS_OK) for tag in ("abv2", "abv3"))
                if found is not None), default=None)
        return current_from

    def judge(self, cursor: Any, rows: Iterable[Any]) -> Dict[int, Verdict]:
        """{row id: (answer, why)}. `rows` are whole rows, or the ids of rows
        to read only when they were not judged before."""
        firsts, current_from = self.signet_firsts(cursor), self._current_from(cursor)
        check = self._checker(firsts)
        # The first marker of each kind that may be believed. The policy marker is
        # never signed, so it is taken as it is: a false one only makes this stricter.
        began = {kind: self.first(
            cursor, "record_kind = %s", kind, (kind, str(firsts)),
            None if kind == ATTESTATION_POLICY_RECORD_KIND else lambda row: check(row)[0] in _SIGNED)
            for kind in _MARKERS}
        basis = (firsts, current_from, began)
        if self._standing[0] != basis:
            self._standing = (basis, {})
        known = self._standing[1]
        given = {row["id"] if isinstance(row, dict) else row: row for row in rows}
        new = [row for row_id, row in given.items() if row_id not in known]
        unread = [row for row in new if not isinstance(row, dict)]
        pages = [[row for row in new if isinstance(row, dict)]]
        pages += [unread[start:start + 500] for start in range(0, len(unread), 500)]
        for page in pages:
            if page and not isinstance(page[0], dict):
                page = whole_rows(cursor, "id = ANY(%s)", (page,))
            for row in page:
                answer, why = _judge(cursor, row, began, check)
                if answer == RETIRED and row["id"] > (current_from or row["id"]):
                    answer, why = UNKNOWN_KEY, f"{why}; the current key has signed since row {current_from}"
                known[row["id"]] = answer, why
                self.told(row, *known[row["id"]])
        return {row_id: known[row_id] for row_id in given}


def judge_over(ledger_conn: Any, rows: List[Dict[str, Any]]) -> Dict[int, Verdict]:
    """RowJudge.judge for a job that holds its own connection to the ledger,
    with the keys its environment names."""
    with ledger_conn.cursor() as cursor:
        return RowJudge(attestation_keyset()).judge(cursor, rows)


def _judge(cursor: Any, row: Dict[str, Any], began: Dict[str, Optional[int]], check: Check) -> Verdict:
    policy, decisions, bindings, evidence = (
        began[kind] if (began[kind] or row["id"]) < row["id"] else None for kind in _MARKERS)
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
