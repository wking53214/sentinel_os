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
* ``NOT_OURS``: no writer of this ledger leaves such a row. So is a decision
  that is not followed by the events it seals, as it seals them, an event of
  such a decision or of none (governance/event_coverage.py), and a decision
  whose source did not sign the case it rests on, where one should have
  (governance/source_statement.py).

What to do with the middle three is the reader's choice, because the safe side
differs: an old revocation should still revoke, and nothing should be closed for
good on a row that was not checked.

It says nothing about a row written by a holder of the signing key: that one is
COUNTED, unless it is a decision on a case no source signed, on a ledger where a
person required that.
"""
from array import array
from bisect import bisect_left
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

import readable_json
from canonical_fields import (ATTESTATION_POLICY_RECORD_KIND, BINDING_ATTESTATION_RECORD_KIND,
                              DECISION_ATTESTATION_RECORD_KIND, EVIDENCE_ATTESTATION_RECORD_KIND,
                              FLOOR_POLICY_RECORD_KIND, RECORDED_EVENT_DIGESTS_KEY, RECORDED_EVENTS_KEY)
from twin_custody import (SHIPPED_COLUMNS, nameless_row, outdated_signature, recompute_current_hash,
                          signet_row_key, unsigned_binding, unsigned_decision, unsigned_evidence,
                          verify_row_attestation)

from .authorized_by_attestation import (SIGNATURE_FIELD, STATUS_ABSENT, STATUS_INVALID, STATUS_OK,
                                        STATUS_RETIRED_KEY, STATUS_UNATTESTED, STATUS_UNKNOWN_KEY,
                                        STATUS_UNVERIFIABLE, KeySet, attestation_keyset, covers_content,
                                        key_fingerprint)
from .event_coverage import events_fault
from .floor_policy import LEVEL_ENFORCED, SOURCE_FLOOR, policy_of_row
from .source_statement import FALSE, SOURCED, UNSOURCED, check as check_sources, out_of_order, whole_case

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
        self._standing: Tuple[Any, Dict[int, Tuple[Any, Verdict]]] = (None, {})
        self._stretch: Optional[Tuple[array, bytes]] = None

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

    def _source_policies(self, cursor: Any) -> List[Tuple[int, bool]]:
        """[(row id, enforced)] of the floor_policy rows about the source floor
        that may be believed, oldest first. One signed by a key not held here
        can raise the floor and never lower it."""
        rows = whole_rows(cursor, "record_kind = %s AND data->>'floor' = %s", (FLOOR_POLICY_RECORD_KIND, SOURCE_FLOOR))
        if not rows:
            return []
        verdicts, found = self.judge(cursor, rows), []
        for row in rows:
            policy, answer = policy_of_row(row), verdicts[row["id"]][0]
            raises = policy is not None and policy[1] == LEVEL_ENFORCED
            if policy is not None and answer != NOT_OURS and (raises or answer != UNKNOWN_KEY):
                found.append((row["id"], raises))
        return found

    def source_required(self, cursor: Any) -> bool:
        """Whether a decision written now has to rest on a case its source signed."""
        policies = self._source_policies(cursor)
        return bool(policies) and policies[-1][1]

    def _sourced(self, cursor: Any, row: Dict[str, Any], policies: List[Tuple[int, bool]]) -> Verdict:
        """COUNTED, or why this decision is not to be acted on for want of its source."""
        fault, events = self._events_of(cursor, row)
        if fault:
            return NOT_OURS, fault
        answer, why = check_sources(row, [event["input_data"] for event in events], self.keys.signet)
        if answer == SOURCED:
            said = whole_case(row)
            late = out_of_order(said, self.last_statement(cursor, said, row["id"]))
            answer, why = (FALSE, late) if late else (answer, why)
        if answer == SOURCED and row.get("replaces_hash"):
            cursor.execute("SELECT count(*) AS n FROM ledger_entries WHERE current_hash = %s "
                           "AND record_kind = 'governance_decision' AND input_data->>'episode_id' = %s AND id < %s",
                           (row["replaces_hash"], row["input_data"]["episode_id"], row["id"]))
            found = cursor.fetchone()
            if not (found["n"] if isinstance(found, dict) else found[0]):
                answer, why = FALSE, "it replaces no earlier decision of this ledger about the same episode"
        required = next((on for since, on in reversed(policies) if since < row["id"]), False)
        if answer == FALSE or (answer == UNSOURCED and required):
            return NOT_OURS, why
        if answer in (SOURCED, UNSOURCED):
            return COUNTED, None
        return (UNCHECKED if self.keys.is_empty() else UNKNOWN_KEY), why

    def last_statement(self, cursor: Any, said: Dict[str, Any], before: Optional[int] = None) -> Optional[int]:
        """The number of the last statement the same source made about the same whole case, on a decision that counts."""
        rows = whole_rows(cursor, "record_kind = 'governance_decision' AND input_data->>'episode_id' = %s "
                                  "AND (%s IS NULL OR id < %s)", (said["episode_id"], before, before))
        rows = [(row, other["sequence"]) for row in rows for other in [whole_case(row)]
                if other and other["source"] == said["source"]]
        verdicts = self.judge(cursor, [row for row, _ in rows]) if rows else {}
        return max((number for row, number in rows if verdicts[row["id"]][0] == COUNTED), default=None)

    def _events_of(self, cursor: Any, row: Dict[str, Any]) -> Tuple[Optional[str], List[Dict[str, Any]]]:
        """(why the rows after this decision are not the events it seals, or None; those rows)."""
        output = row.get("decision_output")
        output = output if isinstance(output, dict) else {}
        ids, events = output.get(RECORDED_EVENTS_KEY), []
        many = max(len(ids) if isinstance(ids, list) else 0, 1)
        for event in whole_rows(cursor, "id > %s", (row["id"], many), "ORDER BY id LIMIT %s"):
            if event["record_kind"] != "observed_event":
                break
            events.append(event)
        since = self._sealed_since(cursor)
        return events_fault(row, events, since is not None and since < row["id"]), events

    def _sealed_since(self, cursor: Any) -> Optional[int]:
        """The first decision that seals what its events say."""
        return self.first(cursor, f"record_kind = 'governance_decision' AND jsonb_typeof(decision_output->"
                                  f"'{RECORDED_EVENT_DIGESTS_KEY}') <> 'null' AND id > %s", 0, "digests", None)

    def _event(self, cursor: Any, row: Dict[str, Any]) -> Optional[Verdict]:
        """What to think of an event row, which no signature covers: what its decision is worth, once decisions seal
        their events. None before that."""
        since = self._sealed_since(cursor)
        if since is None or since > row["id"]:
            return None
        before = whole_rows(cursor, "record_kind IS DISTINCT FROM 'observed_event' AND id < %s", (row["id"],),
                            "ORDER BY id DESC LIMIT 1")
        fault, events = self._events_of(cursor, before[0]) if before \
            and before[0]["record_kind"] == "governance_decision" else (None, [])
        if any(event["id"] == row["id"] for event in events):
            if fault:
                return NOT_OURS, f"its decision, row {before[0]['id']}: {fault}"
            answer, why = self.judge(cursor, before)[before[0]["id"]]
            return answer, why and f"its decision, row {before[0]['id']}: {why}"
        return NOT_OURS, "an observed event that no decision sealed"

    def _leads_to(self, cursor: Any, cuts: List[Tuple[int, str]]) -> Tuple[array, bytes]:
        """(ids, hashes) of the rows that lead, link by link and each with the hash of its content, to the last row a
        key was cut at; empty when a cut row is not there. Read once: a row written again since has another hash."""
        ids, hashes, before, due, after = array("q"), bytearray(), None, dict(cuts), 0
        end = max(due)
        while True:
            page = whole_rows(cursor, "id > %s AND id <= %s", (after, end), "ORDER BY id LIMIT 500")
            for row in page:
                try:
                    own, now = recompute_current_hash(row), bytes.fromhex(row["current_hash"])
                except Exception:    # a row of any shape
                    own, now = None, b""
                if own != row["current_hash"] or row["previous_hash"] != before:
                    del ids[:], hashes[:]
                if own == row["current_hash"] and len(now) == 32:
                    ids.append(row["id"])
                    hashes += now
                before = row["current_hash"]
                if due.pop(row["id"], before) != before:
                    return array("q"), b""
            if len(page) < 500:
                return (array("q"), b"") if due or not ids or ids[-1] != end else (ids, bytes(hashes))
            after = page[-1]["id"]

    def _misplaced(self, cursor: Any, row: Dict[str, Any]) -> Optional[str]:
        """Why a row may not be believed on a chain where a key was revoked from some row on, or None. Up to that
        row a thief's signature looks like an honest one, so the row has to be in the chain that leads there."""
        cuts = [] if self.keys.signet is None else list(self.keys.signet.held_until.values())
        if row["id"] > max((at for at, _ in cuts), default=0):
            return None
        if self._stretch is None:
            self._stretch = self._leads_to(cursor, cuts)
        ids, hashes = self._stretch
        at = bisect_left(ids, row["id"])
        if at < len(ids) and ids[at] == row["id"] and hashes[32 * at:32 * at + 32].hex() == row.get("current_hash"):
            return None
        return "it is not a link of the chain a SIGNET key was revoked on"

    def judge(self, cursor: Any, rows: Iterable[Any]) -> Dict[int, Verdict]:
        """{row id: (answer, why)}. `rows` are whole rows, or the ids of rows.
        An answer given before is given again for the same content only: the
        owner of the database may have written the row anew since. One that was
        not believed needs no second look at its content."""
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
        known, policies = self._standing[1], None
        given = {row["id"] if isinstance(row, dict) else row: row for row in rows}

        def same(row_id, row):
            was, (answer, _) = known.get(row_id, (None, (None, None)))
            if answer in (NOT_OURS, UNKNOWN_KEY):
                return not isinstance(row, dict) or row.get("current_hash") == was
            if answer is None or not isinstance(row, dict):
                return False
            try:
                return row.get("current_hash") == was == recompute_current_hash(row)
            except Exception:    # a row of any shape
                return False
        new = [row for row_id, row in given.items() if not same(row_id, row)]
        unread = [row for row in new if not isinstance(row, dict)]
        pages = [[row for row in new if isinstance(row, dict)]]
        pages += [unread[start:start + 500] for start in range(0, len(unread), 500)]
        for page in pages:
            if page and not isinstance(page[0], dict):
                page = [row for row in whole_rows(cursor, "id = ANY(%s)", (page,)) if not same(row["id"], row)]
            for row in page:
                answer, why = _judge(cursor, row, began, check)
                if answer == RETIRED and row["id"] > (current_from or row["id"]):
                    answer, why = UNKNOWN_KEY, f"{why}; the current key has signed since row {current_from}"
                if row["record_kind"] == "governance_decision" and answer in (COUNTED, RETIRED, UNCHECKED):
                    policies = self._source_policies(cursor) if policies is None else policies
                    sourced = self._sourced(cursor, row, policies)
                    answer, why = (answer, why) if sourced[0] == COUNTED else sourced
                elif row["record_kind"] == "observed_event" and answer == COUNTED:
                    answer, why = self._event(cursor, row) or (answer, why)
                misplaced = self._misplaced(cursor, row) if answer in (COUNTED, RETIRED) else None
                verdict = (NOT_OURS, misplaced) if misplaced else (answer, why)
                known[row["id"]] = (row.get("current_hash"), verdict)
                self.told(row, *verdict)
        return {row_id: known[row_id][1] for row_id in given}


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
